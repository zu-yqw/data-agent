"""只对完整的聚合查询结果做统计，保留原始结果用于复核。"""

import time
from datetime import date, timedelta
from decimal import Decimal
from statistics import quantiles

import pandas as pd
from dateutil.relativedelta import relativedelta
from sqlalchemy import Connection

from app.db import business
from app.query.executor import complete, execute, provenance, read_source, zero
from app.query.plan import TODAY, Plan


def compare(current: list, previous: list, plan: Plan) -> list[dict]:
    """两期做外连接，保留消失地区。仅对可加指标缺行补零。"""
    key = "product_id" if plan.dimension == "product" else plan.dimension
    now = {r.get(key): r for r in current}
    old = {r.get(key): r for r in previous}
    metric = plan.metric
    default = zero(metric)
    rows = []
    for k in dict.fromkeys([*now, *old]):
        a = now.get(k, {}).get(metric, default)
        b = old.get(k, {}).get(metric, default)
        diff = a - b if a is not None and b is not None else None
        if plan.mode == "decline" and (diff is None or diff >= 0):
            continue
        row = {**(now[k] if k in now else old[k]), metric: a, "previous": b, "change": diff}
        if metric == "margin":
            # 本期没有该组时，仅沿用维度名称，不能把基期分子和分母复制为本期数据。
            if k not in now:
                row.update(sales=zero("sales"), profit=zero("profit"))
        else:
            row["growth"] = (
                round(Decimal(diff) * 100 / Decimal(b), 2)
                if diff is not None and b and b > 0
                else None
            )
        rows.append(row)
    return rows


def mark_anomalies(rows: list[dict]) -> None:
    # 每个星期几独立保留近期样本，四分位数使用 Decimal 线性插值。
    by_weekday: dict[int, list[Decimal]] = {}
    for r in rows:
        weekday = date.fromisoformat(r["day"]).weekday()
        peers = by_weekday.setdefault(weekday, [])
        value = Decimal(r["sales"])
        r["anomaly"] = "样本不足"
        if len(peers) >= 4:
            lo, _, hi = quantiles(peers, n=4, method="inclusive")
            if hi > lo:
                span = Decimal("1.5") * (hi - lo)
                r["anomaly"] = "正常" if lo - span <= value <= hi + span else "偏离历史"
        peers.append(value)
        if len(peers) > 8:
            peers.pop(0)


def analyze(plan: Plan, conn: Connection, deadline: float, batch: dict | None = None) -> dict:
    batch = batch or read_source(conn, deadline)
    start, end = plan.dates()
    result = execute(plan, (start, end), conn, batch=batch, deadline=deadline)
    rows = result["rows"]
    result.update(
        chart="line" if plan.dimension in ("month", "day") else "bar",
        raw_rows=[dict(r) for r in rows],
    )
    if not result["complete"]:
        return result

    if plan.mode in ("mom", "yoy", "decline"):
        # 比较周期与筛选条件相互独立，下降只用于过滤比较后的行。
        comparison = plan.comparison or plan.mode
        shift = relativedelta(months=12 if comparison == "yoy" else 1)
        prior = (start - shift, end - shift)
        if not complete(batch, prior):
            result.update(status="incomplete", complete=False, note="基期数据不完整，无法比较。")
            return result
        base = execute(plan, prior, conn, batch=batch, deadline=deadline)
        if base["truncated"]:
            raise ValueError("基期不完整")
        result["baseline"] = base
        result["rows"] = compare(rows, base["rows"], plan)
        period = "同比" if comparison == "yoy" else "环比"
        note = "毛利率变化量为百分点" if plan.metric == "margin" else "基期非正时不计算增长率"
        result["note"] += f"{period}基期为 {prior[0]} 至 {prior[1]}（不含），{note}。"
    elif plan.mode == "share":
        total = sum(r[plan.metric] for r in rows)
        if total > 0:
            if len(rows) <= 8:
                result["chart"] = "pie"
            for r in rows:
                r["share"] = round(Decimal(r[plan.metric]) * 100 / Decimal(total), 2)
        else:
            result["note"] += "合计为零，无法计算占比。"
    elif plan.dimension in ("month", "day") and plan.metric not in ("average", "margin"):
        dim = plan.dimension
        by_date = {r[dim]: r for r in rows}
        dates = pd.date_range(start, end, inclusive="left", freq="MS" if dim == "month" else "D")
        keys = dates.strftime("%Y-%m" if dim == "month" else "%Y-%m-%d")
        if len(keys) > 200:
            result.update(
                truncated=True,
                complete=False,
                status="truncated",
                note="日历补齐后超过 200 行，仅展示已有记录，请缩小范围。",
            )
            return result
        result["rows"] = [by_date.get(k, {dim: k, plan.metric: zero(plan.metric)}) for k in keys]
        if plan.mode == "anomaly":
            mark_anomalies(result["rows"])
            result["note"] += "依据最多 8 个历史同星期样本的四分位距进行提示，不能据此判断原因。"
    if time.monotonic() >= deadline:
        raise TimeoutError("统计超过任务期限")
    return result


def analyze_query(plan: Plan, deadline: float) -> dict:
    with business.begin() as conn:
        return analyze(plan, conn, deadline)


def monthly_report(deadline: float) -> dict:
    # 所有区块共享同一事务和实际批次。发生异常时停止，不混用其他批次的结果。
    with business.begin() as conn:
        batch = read_source(conn, deadline)
        plans = [
            Plan(period="this_month", mode="mom"),
            Plan(period="this_month", metric="margin"),
            Plan(period="this_month", dimension="day"),
            Plan(period="this_month", dimension="region", mode="mom"),
        ]
        sections = [analyze(p, conn, deadline, batch) for p in plans]
    total, margin = sections[:2]
    cutoff = min(TODAY - timedelta(days=1), batch["through_date"])
    summary = f"本月经营报告 · 截至 {cutoff}（模拟数据）"
    if all(s["complete"] for s in sections) and "baseline" in total:
        first = total["rows"][0]
        ratio = margin["rows"][0]["margin"]
        display = f"{ratio}%" if ratio is not None else "不可计算（销售额为零）"
        summary += (
            f"。支付销售额 {first['sales']:,.2f} 元，较上月同期变化 {first['change']:+,.2f} 元，"
            f"商品毛利率 {display}。"
        )
    else:
        summary += "。数据不完整，暂不生成汇总结论。"
    return {
        "sections": sections,
        "summary": summary,
        "template": "monthly-v2",
        "sources": {
            "sales": "sections[0].rows[0].sales",
            "change": "sections[0].rows[0].sales - sections[0].baseline.rows[0].sales",
            "margin": "sections[1].rows[0].profit / sections[1].rows[0].sales × 100%",
        },
        **provenance(batch),
    }
