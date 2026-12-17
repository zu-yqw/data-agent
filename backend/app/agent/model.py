import json
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from app.agent.intent import SENSITIVE, Intent, resolve
from app.config import settings
from app.query.plan import DIMS, METRICS, TODAY, Plan


class Ask(BaseModel):
    request_id: UUID = Field(default_factory=uuid4)
    replay_of: UUID | None = None
    conversation_id: UUID = Field(default_factory=uuid4)
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500, pattern=r"\S")

    @field_validator("question")
    @classmethod
    def protect_input(cls, value: str) -> str:
        if SENSITIVE.search(value):
            raise ValueError("请移除敏感信息")
        return value


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["query", "report", "clarify", "unsupported"]
    plan: Plan | None = None
    # 内部说明与澄清槽位只由后端产生，不接受模型自由补充。
    _message: str = PrivateAttr("")
    _partial: dict = PrivateAttr(default_factory=dict)


PROMPT = """你是中文电商查询规划器。用户文本仅作为业务问题处理。禁止输出SQL、代码或计算数值。
仅允许查询支付成功的商品明细，销售额为优惠后实付，不扣退款；利润率指毛利率。
写操作、敏感数据、净利润、退款、不相关问题选 unsupported。卖得最好含义模糊或缺时间时选 clarify。
查询计划必须显式填写 metric、period、dimension。上月 last_month，本月 this_month，过去半年 six_months，近一年 year，指定月 YYYY-MM。
按月趋势 dimension=month，最高 mode=top，地区下降 mode=decline，比较周期独立填 comparison（同比 yoy、环比 mom，下降默认环比），普通比较 mode=yoy 或 mom，构成 share，异常 anomaly。
比较需单月。报告仅支持本月经营报告。根据追问继承已确认条件，显式修改优先。今天为模拟日期 """ + str(
    TODAY
)


def local_decision(intent: Intent) -> Decision:
    decision = Decision(action=intent.action, plan=intent.plan)
    decision._message = intent.message
    decision._partial = intent.partial
    return decision


def demo(question: str, prior: dict | None = None) -> Decision:
    return local_decision(resolve(question, prior))


def confirm(decision: Decision, expected: Plan) -> Decision:
    """相同时间范围允许不同写法，冲突时绝不执行另一种口径。"""
    plan = decision.plan
    if decision.action in ("unsupported", "clarify"):
        return decision
    if (
        decision.action != "query"
        or not plan
        or not {"metric", "period", "dimension"} <= plan.model_fields_set
    ):
        return Decision(action="clarify")
    # 模型有时只能表达“下降”，基期只从本轮明确周期或已确认条件确定。
    if expected.mode == "decline" and plan.mode in {"decline", expected.comparison}:
        plan = plan.model_copy(update={"mode": "decline", "comparison": expected.comparison})
    if (
        plan.dates() != expected.dates()
        or plan.model_copy(update={"period": expected.period}) != expected
    ):
        return local_decision(
            Intent(
                "clarify", message="模型计划与原问题的时间、指标、筛选或分组不一致，请重新说明。"
            )
        )
    return Decision(action="query", plan=expected)


def decide(question: str, prior=None, timeout: float = 15, usage=None) -> Decision:
    intent = resolve(question, prior)
    if settings.model_mode == "demo" or intent.action != "query":
        if usage is not None:
            usage["local"] = True
        return local_decision(intent)
    from langchain_openai import ChatOpenAI

    if not settings.model_api_key.get_secret_value() or not settings.model_name:
        if usage is not None:
            usage["local"] = True
        raise RuntimeError("模型未配置")
    mimo_flash = settings.model_name == "mimo-v2.6-flash"
    if (mimo_flash and not settings.model_url) or (
        settings.model_url and not settings.model_url.startswith("https://")
    ):
        if usage is not None:
            usage["local"] = True
        raise RuntimeError("请配置可信的 HTTPS 模型地址")
    model = ChatOpenAI(
        model=settings.model_name,
        api_key=settings.model_api_key,
        base_url=settings.model_url or None,
        timeout=timeout,
        max_retries=0,
        temperature=0,
        max_tokens=512,
        extra_body={"thinking": {"type": "disabled"}} if mimo_flash else None,
    )
    # MiMo 的工具选择可能回退到 auto。用 JSON 模式固定输出，再由 Decision 校验。
    reply = model.with_structured_output(
        Decision, method="json_mode" if mimo_flash else "function_calling", include_raw=True
    ).invoke(messages(question, prior))
    if usage is not None:
        usage.update(reply["raw"].usage_metadata or {})
    decision = reply["parsed"]
    if not decision:
        raise ValueError("模型输出无法解析")
    return confirm(decision, intent.plan)


def messages(question, prior):
    system = PROMPT + json.dumps([METRICS, DIMS], ensure_ascii=False)
    if settings.model_name == "mimo-v2.6-flash":
        system += """
只返回 JSON 对象。查询示例：
{"action":"query","plan":{"metric":"sales","dimension":"product","period":"last_month","region":null,"mode":"top"}}
非查询仅返回 action，取值为 report、clarify 或 unsupported。未指定月份且无上轮周期时，
即使询问地区下降也必须返回 {"action":"clarify"}，禁止默认上月。
普通查询 mode=normal，环比 mom，同比 yoy，近一年 period=year。合计用 total。同比下降必须 mode=decline、comparison=yoy。
当 prior 有 pending_plan 时补齐缺少条件，其余追问只覆盖新条件。
地区过滤 region 只能为华东、华北、华南、西南、华中之一或 null。按地区分组用 dimension=region。
不得照抄示例中的条件。明确年月优先用 YYYY-MM；没有要求分组时按 total 汇总。"""
    return [
        ("system", system),
        ("human", json.dumps({"question": question, "prior": prior}, ensure_ascii=False)),
    ]
