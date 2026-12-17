import json
import logging
import time
from typing import TypedDict

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from openai import APIConnectionError, APIError, RateLimitError
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.agent.model import Decision, decide, messages
from app.analysis import analyze_query as execute
from app.analysis import monthly_report
from app.config import settings
from app.query.executor import schema

log = logging.getLogger("uvicorn.error")


class State(TypedDict, total=False):
    question: str
    prior: dict | None
    decision: Decision
    deadline: float
    calls: int
    tokens: int
    repaired: bool
    action: str
    result: dict
    message: str
    fixed: Decision | None
    partial_plan: dict
    error_code: str | None
    actual_tokens: int
    estimated_tokens: int
    external_calls: int
    source: tuple[str, str]


def failure(message: str, code: str = "query_failed") -> dict:
    return {"action": "error", "message": message, "error_code": code}


def understand(s: State) -> dict:
    """一个出口汇总用量。解析失败时也必须核销供应商已经报告的 Token。"""
    actual = s.get("actual_tokens", 0)
    estimated = s.get("estimated_tokens", s.get("tokens", 0) - actual)
    calls = s.get("calls", 0)
    external = s.get("external_calls", 0)

    def finish(**fields) -> dict:
        return dict(
            fields,
            calls=calls,
            external_calls=external,
            tokens=actual + estimated,
            actual_tokens=actual,
            estimated_tokens=estimated,
        )

    if s.get("fixed"):
        decision = s["fixed"]
        return finish(decision=decision, action=decision.action, message="")

    reserve = (
        len(json.dumps(messages(s["question"], s.get("prior")), ensure_ascii=False).encode())
        + len(json.dumps(Decision.model_json_schema(), ensure_ascii=False).encode())
        + 768
    )
    for attempt in range(2):
        left = s["deadline"] - time.monotonic()
        if left <= 0 or calls >= 3 or actual + estimated + reserve > 12000:
            return finish(**failure("请求预算已用尽", "budget"))
        calls += 1
        usage = {}
        try:
            timeout = 15 if settings.model_name == "mimo-v2.6-flash" else 8
            try:
                decision = decide(s["question"], s.get("prior"), min(left, timeout), usage)
            finally:
                if settings.model_mode == "live" and not usage.get("local"):
                    external += 1
                    if isinstance(usage.get("total_tokens"), int):
                        actual += usage["total_tokens"]
                    else:
                        estimated += reserve
            if not decision or (decision.action == "query" and not decision.plan):
                raise ValueError("缺少计划")
            if time.monotonic() > s["deadline"] or actual + estimated > 12000:
                return finish(**failure("请求预算已用尽", "budget"))
            # 同一问题只允许等价重试。第二次规划不能更换指标、时间或报告类型。
            if s.get("repaired") and decision.model_dump() != s["decision"].model_dump():
                return finish(**failure("重试计划与原条件不一致，已停止执行。", "plan_drift"))
            messages_by_action = {
                "clarify": "请补充时间和指标，例如“上月各商品销售额”。",
                "unsupported": "仅支持授权的电商统计，无法执行此请求。",
            }
            return finish(
                decision=decision,
                action=decision.action,
                partial_plan=decision._partial,
                message=decision._message or messages_by_action.get(decision.action, ""),
            )
        except (APIConnectionError, RateLimitError, ConnectionError) as exc:
            log.warning("model_error=%s attempt=%s", type(exc).__name__, attempt + 1)
            if not attempt and s["deadline"] - time.monotonic() > 0.2:
                time.sleep(0.2)
                continue
            break
        except (ValidationError, ValueError):
            return finish(**failure("模型响应格式不符合要求，请稍后重试。", "invalid_output"))
        except (APIError, RuntimeError, TimeoutError) as exc:
            log.warning("model_error=%s", type(exc).__name__)
            break
    return finish(**failure("模型暂不可用，请检查配置或稍后重试", "model_unavailable"))


def locate(s: State) -> dict:
    meta = schema(deadline=s["deadline"])
    signature = (meta.get("version"), meta.get("schema_version"))
    if s.get("source") and s["source"] != signature:
        raise ValueError("数据源版本已变更")
    return {"action": s["action"], "source": signature}


def query(s: State):
    if time.monotonic() >= s["deadline"] or s.get("tokens", 0) > 12000:
        return failure("超过任务期限或预算")
    try:
        report = s["action"] == "report"
        result = (
            monthly_report(s["deadline"]) if report else execute(s["decision"].plan, s["deadline"])
        )
        # 预检与正式查询使用不同连接，切换批次时不能把新批次的数据当作旧批次的回答。
        if (result.get("batch_id"), result.get("schema_version")) != s["source"]:
            return failure("查询期间数据源版本已变化，请重新提问。", "source_changed")
        if report:
            return {"action": "report", "result": result, "message": result["summary"]}
        return {"action": "query", "result": result}
    except DBAPIError as exc:
        # 只允许未知字段错误重做一次。越权、超时或其他错误直接结束。
        code = exc.orig.args[0] if exc.orig.args else None
        log.warning(
            "database_error=%s repaired=%s",
            code if isinstance(code, int) else "unknown",
            bool(s.get("repaired")),
        )
        if code == 1054 and not s.get("repaired"):
            return {"action": "repair", "repaired": True}
        return failure("数据库执行失败或超时", "database_error")


def summarize(s: State):
    rows = s["result"]["rows"]
    plan = s["result"].get("plan", {})
    if not rows and s["result"].get("status") == "incomplete":
        return {"message": "数据覆盖不完整，无法确定该区间的结果。"}
    if rows and plan.get("mode") == "top":
        key = plan["dimension"]
        names = "、".join(str(row[key]) for row in rows[:5])
        suffix = " 等" if len(rows) > 5 else ""
        return {"message": f"最高值为 {rows[0][plan['metric']]:,}，对应{names}{suffix}。"}
    if plan.get("mode") == "decline" and "baseline" in s["result"]:
        label = "同比" if plan["comparison"] == "yoy" else "环比"
        return {"message": f"有 {len(rows)} 个地区{label}下降。"}
    return {"message": f"已获得 {len(rows)} 行聚合结果" if rows else "该时间范围无可用数据"}


def compile_graph():
    g = StateGraph(State)
    for fn in (understand, locate, query, summarize):
        g.add_node(fn.__name__, fn)
    g.add_node("refresh", locate)
    g.add_edge(START, "understand")
    g.add_conditional_edges(
        "understand", lambda s: "locate" if s["action"] in ("query", "report") else END
    )
    g.add_edge("locate", "query")
    g.add_conditional_edges(
        "query", lambda s: {"repair": "refresh", "query": "summarize"}.get(s["action"], END)
    )
    g.add_edge("refresh", "understand")
    g.add_edge("summarize", END)
    return g.compile()


graph = compile_graph()


def events(
    question: str,
    prior: dict | None = None,
    fixed: Decision | None = None,
    request_id: str | None = None,
    deadline: float | None = None,
):
    state: State = {
        "question": question,
        "prior": prior,
        "fixed": fixed,
        "deadline": time.monotonic() + 30 if deadline is None else deadline,
    }
    labels = {
        "understand": "理解问题",
        "locate": "核对授权字段",
        "query": "校验并执行 SQL",
        "summarize": "整理结果",
        "refresh": "刷新结构并重试",
    }
    try:
        for update in graph.stream(state, stream_mode="updates", config={"recursion_limit": 12}):
            for name, values in update.items():
                state.update(values)
                log.info("request=%s node=%s action=%s", request_id, name, state["action"])
                yield {"event": "progress", "label": labels[name]}
    except (SQLAlchemyError, ValueError, RuntimeError, GraphRecursionError, TimeoutError) as exc:
        log.warning("request=%s graph_error=%s", request_id, type(exc).__name__)
        state.update(failure("查询未通过校验或服务暂不可用"))
    result = state.get("result") or {}
    yield {
        "event": "result",
        "model": "fixed" if fixed else settings.model_mode,
        "batch_id": result.get("batch_id"),
        "schema_version": result.get("schema_version"),
        **{
            k: state.get(k)
            for k in [
                "action",
                "message",
                "calls",
                "tokens",
                "repaired",
                "result",
                "partial_plan",
                "error_code",
                "external_calls",
                "actual_tokens",
                "estimated_tokens",
            ]
        },
    }


def run(question: str, prior=None):
    return list(events(question, prior))[-1]
