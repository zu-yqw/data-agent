import logging
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.graph import events
from app.agent.model import Ask, Decision
from app.history import Conversation, Owner, Run, Turn, begin, engine, finish, history, lookup

router = APIRouter()
log = logging.getLogger("uvicorn.error")


class TurnInfo(BaseModel):
    # 保留不同版本已有的批次、用量及诊断字段，允许读取旧快照。
    model_config = ConfigDict(extra="allow")
    request_id: str
    conversation_id: str
    question: str
    created_at: str


class Pending(TurnInfo):
    event: Literal["pending"]


class Answer(TurnInfo):
    event: Literal["result"]
    action: Literal["query", "report", "clarify", "unsupported", "error"]
    message: str
    result: dict | None = None


def encode_packet(packet: dict) -> dict:
    """在写入 JSON 快照前保留小数精度，REST、SSE 与历史共用同一编码。"""
    return jsonable_encoder(packet, custom_encoder={Decimal: lambda v: format(v, "f")})


def _error(code: str, message: str) -> dict:
    return {
        "event": "result",
        "action": "error",
        "error_code": code,
        "message": message,
        "result": None,
    }


def dispatch(body: Ask, owner: str, fixed: Decision | None = None) -> Iterator[dict]:
    start = time.monotonic()
    deadline = start + 30
    key = str(body.request_id)
    previous, prior, replay = begin(body, owner)
    if previous:
        yield previous
        return
    terminal = _error("interrupted", "执行中断")
    try:
        if time.monotonic() >= deadline:
            terminal = _error("deadline", "请求已超过执行期限")
        else:
            for packet in events(
                body.question, prior, fixed=replay or fixed, request_id=key, deadline=deadline
            ):
                if packet["event"] == "result":
                    terminal = encode_packet(packet)
                    break
                yield {**packet, "request_id": key, "conversation_id": str(body.conversation_id)}
    except (
        SQLAlchemyError,
        ArithmeticError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        TimeoutError,
    ) as exc:
        # 边界兜底只记录异常类型，不将原问题、模型返回值或连接信息写入日志。
        log.error("request=%s stage=dispatch error=%s", key, type(exc).__name__)
        terminal = _error("execution_failed", "执行失败，请稍后重试")
    finally:
        # 客户端关闭流时生成器收到 GeneratorExit，仍要写回中断状态。
        terminal["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        terminal = finish(body, terminal)
        result = terminal.get("result") or {}
        sections = result.get("sections", [result])
        log.info(
            "request=%s action=%s error=%s ms=%s calls=%s external_calls=%s "
            "token_debit=%s repaired=%s rows=%d",
            key,
            terminal["action"],
            terminal.get("error_code"),
            terminal.get("elapsed_ms"),
            terminal.get("calls"),
            terminal.get("external_calls"),
            terminal.get("tokens"),
            terminal.get("repaired"),
            sum(len(item.get("rows", [])) for item in sections),
        )
    yield terminal


@router.get("/history", response_model=list[Answer | Pending])
def recent(owner: Owner):
    return history(owner)


@router.get("/conversations/{cid}/turns", response_model=list[Answer | Pending])
def turns(cid: UUID, owner: Owner):
    with Session(engine) as db:
        chat = db.get(Conversation, str(cid))
        if not chat or chat.owner != owner:
            raise HTTPException(404)
    return history(owner, str(cid))


@router.get("/requests/{key}", response_model=Answer | Pending)
def status(key: UUID, owner: Owner):
    return lookup(owner, str(key))


@router.get("/runs/{key}")
def snapshot(key: UUID, owner: Owner) -> dict:
    with Session(engine) as db:
        # 一次联合查询核验归属，避免持有当前连接再借第二条连接。
        data = db.scalar(
            select(Run.snapshot)
            .join(Turn)
            .join(Conversation)
            .where(Run.id == str(key), Conversation.owner == owner)
        )
        if data is None:
            raise HTTPException(404)
        return data


@router.post("/queries", response_model=Answer | Pending)
def ask(body: Ask, owner: Owner):
    return list(dispatch(body, owner))[-1]


@router.post("/queries/stream", response_class=EventSourceResponse)
def stream(body: Ask, owner: Owner) -> Iterator[ServerSentEvent]:
    ids = {"request_id": str(body.request_id), "conversation_id": str(body.conversation_id)}
    try:
        with closing(dispatch(body, owner)) as packets:
            for packet in packets:
                ids["conversation_id"] = packet["conversation_id"]
                yield ServerSentEvent(event=packet["event"], data=packet)
    except (HTTPException, SQLAlchemyError) as exc:
        # 响应头已发出，流内错误必须以关联原请求的终态和 done 结束。
        log.warning("request=%s stage=stream error=%s", body.request_id, type(exc).__name__)
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            error = _error("request_conflict", exc.detail)
        elif isinstance(exc, HTTPException) and exc.status_code == 404:
            error = _error("not_found", "找不到可用的会话或记录")
        else:
            error = _error("storage_error", "记录服务暂不可用，请稍后查询请求状态")
        error.update(ids, question=body.question, created_at=datetime.now(UTC).isoformat())
        yield ServerSentEvent(event="result", data=error)
    yield ServerSentEvent(event="done", data=ids)


@router.post("/reports", response_model=Answer)
def create_report(owner: Owner):
    # 固定入口已明确意图，只跳过模型，报告仍经过数据源、权限与预算检查。
    body = Ask(question="生成本月经营报告")
    return list(dispatch(body, owner, fixed=Decision(action="report")))[-1]


@router.get("/reports/{key}", response_model=Answer)
def get_report(key: UUID, owner: Owner):
    record = lookup(owner, str(key))
    if record.get("action") != "report":
        raise HTTPException(404)
    return record
