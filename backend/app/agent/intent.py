"""从中文原文提取可核对的条件。规则与模型共用同一份业务边界。"""

import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.query.plan import Plan

SENSITIVE = re.compile(
    r"sk-[\w-]{8,}|(?:api[_ -]?key|password|密码|密钥|token)\s*[:=：]\s*\S+"
    r"|bearer\s+\S+|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|\b\d{17}[\dXx]\b|://[^/\s]+:[^/\s]+@",
    re.IGNORECASE,
)
METRIC_WORDS = {
    "margin": "毛利率|利润率",
    "profit": "毛利额|毛利",
    "average": "客单价|平均每单实付|每单平均实付",
    "quantity": r"销售数量|销售量|销量|件数|(?:卖出?|售出|销售)了?(?:多少|几)件(?:商品|产品)?",
    "orders": r"(?:支付)?订单总?数(?:量)?|(?:下了?|成交了?|完成了?)?(?:多少|几)(?:笔订单|个订单|单)",
    "sales": "支付销售额|销售金额|销售额|成交额|营收|实付金额",
}
PERIOD_WORDS = {
    "this_month": "本月|这个月|当月",
    "last_month": "上个月|上月|上一月",
    "six_months": "半年|六个月|6个月",
    "year": "一年|12个月|十二个月",
}
REGION = r"华东|华北|华南|西南|华中"
MONTH = r"(?<!\d)(20[0-9]{2})[年-](1[012]|0?[1-9])(?!\d)月?"
FOLLOW = "只看|改为|换成|再看|呢|改成|全部地区|取消地区筛选|那就|改看|换到|仅看"


@dataclass
class Intent:
    action: str
    plan: Plan | None = None
    message: str = ""
    partial: dict = field(default_factory=dict)


def extract(q: str, patterns: dict[str, str]) -> tuple[str, set[str]]:
    """消费已识别的词，避免毛利率被重复算成毛利。"""
    keys = set()
    for key, pattern in patterns.items():
        q, count = re.subn(pattern, "", q)
        if count:
            keys.add(key)
    return q, keys


def resolve(question: str, prior: dict | None = None) -> Intent:
    q = re.sub(r"[\s，,。！？?、]", "", question.lower())
    if SENSITIVE.search(question) or re.search(
        "删除|更新|清空|drop|delete|insert|update|密码|手机|净利|退款|忽略|执行|sql|客户|用户|修改|住址|写入|明细",
        q,
    ):
        return Intent(
            "unsupported",
            message="只支持授权范围内的模拟电商汇总，不支持写入、个人信息或退款净利。",
        )
    if re.search(
        r"\d+[日号]|月[初末底]|[0-9]-[0-9]{1,2}-|昨天|今日|今天|上周|季度|星期|上旬|下旬", q
    ):
        return Intent(
            "unsupported",
            message="仅支持按月选择时间范围，可按日分组，不支持指定单日或任意日期区间。",
        )
    ambiguous_top = "最好" in q
    if ambiguous_top:
        q = q.replace("卖得最好", "最高").replace("最好", "最高")
    months = re.findall(MONTH, q)
    q = re.sub(MONTH, "", q)
    if re.search(r"20\d\d[年-]", q):
        return Intent("clarify", message="请使用有效年月，例如 2026 年 11 月。")
    q, periods = extract(q, PERIOD_WORDS)
    periods.update(f"{y}-{int(m):02}" for y, m in months)
    if len(periods) > 1 or re.search(r"\d+月|[一二三四五六七八九十]+月", q):
        return Intent("clarify", message="一次只查一个周期，指定月份请同时写出年份。")
    if "报告" in q or "月报" in q:
        if periods == {"this_month"} and re.fullmatch(
            r"(请|帮我|生成|给我|一份|出|查看|的|经营|分析|数据|销售|报告|月报)+", q
        ):
            return Intent("report")
        return Intent(
            "unsupported", message="经营报告只支持本月全部地区的固定口径，不支持附加筛选。"
        )

    pending = (prior or {}).get("pending_plan")
    follow = bool(re.search(FOLLOW, q))
    regions = set(re.findall(REGION, q))
    clear = bool(re.search("全部地区|取消地区筛选", q))
    if len(regions) > 1 or (regions and clear):
        return Intent("unsupported", message="一次只支持筛选一个地区，或按全部地区分组。")
    q = re.sub("全部地区|取消地区筛选", "", q)
    q = re.sub(f"(?:{REGION})(?:地区|区域|区)?", "", q)
    q, metrics = extract(q, METRIC_WORDS)
    if "销售趋势" in q:
        q = q.replace("销售趋势", "趋势")
        metrics.add("sales")
    if len(metrics) > 1:
        return Intent("unsupported", message="一次仅支持一个指标，请拆开提问。")
    q, dimensions = extract(
        q,
        {
            "day": "每日|每天|按日|按天",
            "month": "每月|按月|逐月",
            "region": "地区|区域",
            "category": "品类|分类",
            "product": "商品|产品",
        },
    )
    if "趋势" in q and "day" not in dimensions:
        dimensions.add("month")
    if "异常" in q:
        dimensions.add("day")
    if re.search("合计|总计", q):
        # “商品毛利率合计”可以按总体汇总，明确的分组要求不能被“合计”覆盖。
        if len(dimensions) > 1 or re.search("各|每个|分组", q) or (dimensions and "按" in q):
            return Intent("clarify", message="请明确是合计还是按维度分组。")
        dimensions = {"total"}
    q, comparisons = extract(q, {"mom": "环比", "yoy": "同比"})
    if "增长率" in q and not comparisons:
        return Intent("clarify", message="计算增长率需要可比基期，请指定同比或环比。")
    q, modes = extract(
        q,
        {
            "decline": "下降|下滑",
            "top": "最高|最多|第一|冠军",
            "share": "占比|构成",
            "anomaly": "异常",
        },
    )
    if (
        len(dimensions) > 1
        or len(comparisons) > 1
        or len(modes) > 1
        or (comparisons and modes and modes != {"decline"})
    ):
        return Intent("unsupported", message="一次仅支持一个分组和一种分析，请拆分问题。")
    # 未识别的商品、城市、日期或筛选值不能被吞掉，尤其是沿用历史时。
    residue = re.sub(
        FOLLOW + "|请问|请|帮我|给我|能否|查询|查看|看看|查一下|查|看|统计|分析|一下|对比|比较|"
        "最近|过去|近|模拟|电商|支付|成功|的|分别|哪个|哪些|多少|如何|怎样|情况|为|是|有|了|"
        "元|件|每个|各个|各|按|分组|合计|总计|趋势|排名|排序|变化|增长率|和|与|在|再|吗|吧|"
        "表现|不同|哪一|做个|具体|数据|来个|对应|总共|一共|值|都|谁|高低|整体|总体|列出|展示|显示|汇总|其中",
        "",
        q,
    )
    if residue:
        return Intent(
            "unsupported",
            message="有未支持的条件。仅支持单指标、单地区、按月选期及字典中的分组，不支持指定商品或自定义筛选。",
        )

    # 完整新问题不携带旧筛选；澄清时只补缺失槽位。
    ctx = {}
    if pending and not (periods and metrics):
        ctx.update(pending)
    elif (
        prior
        and not pending
        and not ambiguous_top
        and not (metrics and periods)
        and (follow or not metrics or (comparisons or modes) and not periods)
    ):
        ctx.update(prior)
    if periods:
        ctx["period"] = next(iter(periods))
    if regions or clear:
        ctx["region"] = next(iter(regions), None)
    if metrics:
        ctx["metric"] = next(iter(metrics))
    if dimensions:
        ctx["dimension"] = next(iter(dimensions))
        if not pending:
            ctx.update(mode="normal", comparison=None)
    if modes or comparisons:
        comparison = next(iter(comparisons), None)
        mode = next(iter(modes), comparison)
        if mode == "decline" and not comparison:
            comparison = ctx.get("comparison")
        if not modes and ctx.get("mode") == "decline":
            mode = "decline"
        ctx.update(mode=mode, comparison=comparison)
    if not (periods or metrics or dimensions or regions or clear or comparisons or modes):
        return Intent("clarify", message="请说明要查询或更改的条件。")
    if not ctx:
        return Intent("unsupported", message="请使用指标字典中的业务问题。")
    if ambiguous_top and not metrics:
        ctx.pop("metric", None)
        return Intent(
            "clarify", message="请明确按销售额还是销量排名，并补充缺少的月份。", partial=ctx
        )
    if "metric" not in ctx or "period" not in ctx:
        missing = "统计月份" if "period" not in ctx else "统计指标"
        return Intent("clarify", message=f"请补充{missing}，例如“上月”或“销售额”。", partial=ctx)
    try:
        return Intent("query", plan=Plan.model_validate(ctx))
    except ValidationError:
        return Intent("clarify", message="该组合不支持。比较请用单月，排名请指定商品、品类或地区。")
