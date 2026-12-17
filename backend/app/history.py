"""应用库与业务只读库隔离。会话归属只信任服务端认证结果。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pwdlib import PasswordHash
from sqlalchemy import JSON, ForeignKey, String, create_engine, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.agent.model import Ask, Decision
from app.config import settings
from app.query.executor import METRIC_VERSION, SCHEMA_VERSION
from app.query.plan import Plan

engine = create_engine(
    settings.url(False),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=2,
    pool_timeout=3,
    hide_parameters=True,
    connect_args={
        "connect_timeout": 3,
        "read_timeout": 7,
        "write_timeout": 7,
        "init_command": "SET SESSION innodb_lock_wait_timeout=3",
    },
)
hasher = PasswordHash.recommended()
# 比图的 30 秒预算宽松，给异常收尾和数据库写回留出时间。
PENDING_TTL = timedelta(seconds=60)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    name: Mapped[str] = mapped_column(String(48), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(255))


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("users.name"), index=True)


class Turn(Base):
    __tablename__ = "turns"
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    question: Mapped[str] = mapped_column(String(500))
    created: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), default=lambda: datetime.now(UTC).replace(tzinfo=None), index=True
    )
    packet: Mapped[dict] = mapped_column(JSON)


class Run(Base):
    __tablename__ = "query_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("turns.request_id"))
    snapshot: Mapped[dict] = mapped_column(JSON)


def identity(
    credentials: Annotated[HTTPBasicCredentials | None, Depends(HTTPBasic(auto_error=False))],
) -> str:
    if credentials:
        with Session(engine) as db:
            user = db.get(User, credentials.username)
        # Argon2 验证不占用数据库连接。
        if user and hasher.verify(credentials.password, user.password_hash):
            return user.name
    raise HTTPException(401, "需要有效账号")


Owner = Annotated[str, Depends(identity)]


def _status(db: Session, turn: Turn) -> dict:
    """读取时清理异常退出留下的 pending；和 finish 使用同一行锁。"""
    if turn.packet["event"] != "pending":
        return turn.packet
    meta = {
        "request_id": turn.request_id,
        "conversation_id": turn.conversation_id,
        "question": turn.question,
        "created_at": turn.created.replace(tzinfo=UTC).isoformat(),
    }
    if datetime.now(UTC).replace(tzinfo=None) - turn.created < PENDING_TTL:
        return {**meta, **turn.packet}
    # 初读到过期和取得锁之间，原任务可能已成功。重新读取防止误判。
    db.refresh(turn, with_for_update=True)
    if turn.packet["event"] == "pending":
        turn.packet = {
            **turn.packet,
            **meta,
            "event": "result",
            "action": "error",
            "result": None,
            "error_code": "request_expired",
            "message": "任务已超时或服务曾中断，请重新提问。",
        }
    return turn.packet


def history(owner: str, conversation: str | None = None) -> list[dict]:
    query = select(Turn).join(Conversation).where(Conversation.owner == owner)
    if conversation:
        query = query.where(Conversation.id == conversation)
    with Session(engine) as db, db.begin():
        turns = db.scalars(query.order_by(Turn.created.desc()).limit(30))
        return [_status(db, turn) for turn in turns]


def _owned_turn(db: Session, owner: str, key: str) -> Turn:
    turn = db.scalar(
        select(Turn).join(Conversation).where(Turn.request_id == key, Conversation.owner == owner)
    )
    if not turn:
        raise HTTPException(404, "记录不存在")
    return turn


def lookup(owner: str, key: str) -> dict:
    with Session(engine) as db, db.begin():
        return _status(db, _owned_turn(db, owner, key))


def _replay(original: Turn, question: str) -> Decision:
    """只用服务端已确认的快照，不接受客户端计划或再次解释原追问。"""
    if original.question != question:
        raise HTTPException(409, "重跑问题与原记录不一致")
    snapshot = original.packet.get("result") or {}
    if (
        snapshot.get("schema_version") != SCHEMA_VERSION
        or snapshot.get("version") != METRIC_VERSION
    ):
        raise HTTPException(409, "原记录没有兼容的口径或结构版本，请用完整问题重新提问")
    if original.packet.get("action") == "report" and snapshot.get("sections"):
        dates = [d.isoformat() for d in Plan(period="this_month").dates()]
        if all(section.get("dates") == dates for section in snapshot["sections"]):
            return Decision(action="report")
    if original.packet.get("action") == "query" and snapshot.get("plan"):
        try:
            plan = Plan.model_validate(snapshot["plan"])
        except ValueError:
            raise HTTPException(409, "原计划已不适用，请重新提问") from None
        expected_dates = [d.isoformat() for d in plan.dates()]
        if snapshot["plan"] == plan.model_dump() and snapshot.get("dates") == expected_dates:
            return Decision(action="query", plan=plan)
    raise HTTPException(409, "原记录不完整或统计区间已变化，请重新提问")


def begin(body: Ask, owner: str) -> tuple[dict | None, dict | None, Decision | None]:
    """三种互斥输入分别是幂等重放包、上轮条件、按快照重新执行的计划。"""
    cid, key = str(body.conversation_id), str(body.request_id)
    replay_id = str(body.replay_of) if body.replay_of else None
    try:
        with Session(engine) as db, db.begin():
            old = db.get(Turn, key)
            if old:
                if db.get(Conversation, old.conversation_id).owner != owner:
                    raise HTTPException(404)
                if (
                    old.question != body.question
                    or old.packet.get("replay_of") != replay_id
                    or ("conversation_id" in body.model_fields_set and old.conversation_id != cid)
                ):
                    raise HTTPException(409, "请求编号已用于其他问题或会话")
                return _status(db, old), None, None
            fixed = None
            if replay_id:
                fixed = _replay(_owned_turn(db, owner, replay_id), body.question)
            chat = db.get(Conversation, cid, with_for_update=True)
            if chat and chat.owner != owner:
                raise HTTPException(404)
            prior = None
            if chat:
                if replay_id:
                    raise HTTPException(409, "重跑需要使用新会话")
                previous = db.scalar(
                    select(Turn)
                    .where(Turn.conversation_id == cid)
                    .order_by(Turn.created.desc())
                    .limit(1)
                    .with_for_update()
                )
                if previous:
                    packet = _status(db, previous)
                    if packet["event"] == "pending":
                        raise HTTPException(409, "上一轮仍在执行")
                    if packet.get("action") == "clarify" and packet.get("partial_plan"):
                        prior = {"pending_plan": packet["partial_plan"]}
                    elif packet.get("action") == "query":
                        prior = packet["result"]["plan"]
            else:
                db.add(Conversation(id=cid, owner=owner))
                db.flush()
            db.add(
                Turn(
                    request_id=key,
                    conversation_id=cid,
                    question=body.question,
                    packet={"event": "pending", "replay_of": replay_id},
                )
            )
            return None, prior, fixed
    except IntegrityError as exc:
        raise HTTPException(409, "重复请求") from exc
    except OperationalError as exc:
        # 并发创建会话时 MySQL 也可能报告锁等待超时或死锁；不自动重放模型请求。
        if exc.orig.args and exc.orig.args[0] in (1205, 1213):
            raise HTTPException(409, "会话写入冲突，请查询原请求状态") from exc
        raise


def finish(body: Ask, packet: dict) -> dict:
    key = str(body.request_id)
    with Session(engine) as db, db.begin():
        turn = db.get(Turn, key, with_for_update=True)
        if not turn or turn.conversation_id != str(body.conversation_id):
            raise HTTPException(404, "记录不存在")
        current = _status(db, turn)
        if current["event"] != "pending":
            return current
        # 终态不可再次覆盖。确认仍可写入后，再为本轮分配查询编号。
        packet = {**current, **packet}
        packet["created_at"] = datetime.now(UTC).isoformat()
        result = packet.get("result")
        if result:
            for item in result.get("sections", [result]):
                if "baseline" in item:
                    base = item["baseline"]
                    base["run_id"] = str(uuid4())
                    db.add(Run(id=base["run_id"], request_id=key, snapshot=base))
                item["run_id"] = str(uuid4())
                db.add(Run(id=item["run_id"], request_id=key, snapshot=item))
        turn.packet = packet
    return packet
