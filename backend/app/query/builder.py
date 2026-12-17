from datetime import datetime, time, timedelta

from pymysql.constants import FIELD_TYPE
from sqlalchemy import column, distinct, func, literal_column, select, table

from app.query.plan import Plan

# 对应 database/schema.sql 的 v_sales_lines。单一登记表同时约束反射和构造器。
FIELD_TYPES = {
    "order_id": FIELD_TYPE.LONGLONG,
    "paid_at": FIELD_TYPE.DATETIME,
    "region": FIELD_TYPE.VAR_STRING,
    "product_id": FIELD_TYPE.LONG,
    "product": FIELD_TYPE.VAR_STRING,
    "category": FIELD_TYPE.VAR_STRING,
    "quantity": FIELD_TYPE.LONG,
    "sales": FIELD_TYPE.NEWDECIMAL,
    "profit": FIELD_TYPE.NEWDECIMAL,
}
FIELDS = list(FIELD_TYPES)
lines = table("v_sales_lines", *(column(name) for name in FIELDS))


def build(plan: Plan, dates=None):
    start, end = dates or plan.dates()
    c = lines.c
    sales = func.sum(c.sales)
    orders = func.count(distinct(c.order_id))
    metrics = {
        "sales": sales,
        "quantity": func.sum(c.quantity),
        "orders": orders,
        "profit": func.sum(c.profit),
        "margin": func.round(func.sum(c.profit) * 100 / func.nullif(sales, 0), 2),
        "average": func.round(sales / func.nullif(orders, 0), 2),
    }
    value = metrics[plan.metric].label(plan.metric)
    # UTC 列直接做范围过滤，展示分桶转成上海本地时间
    local = func.date_add(c.paid_at, literal_column("INTERVAL 8 HOUR"))
    groups = {
        "product": [c.product_id, c.product],
        "region": [c.region],
        "category": [c.category],
        "day": [func.date_format(local, "%Y-%m-%d").label("day")],
        "month": [func.date_format(local, "%Y-%m").label("month")],
        "total": [],
    }[plan.dimension]
    lo, hi = [datetime.combine(d, time.min) - timedelta(hours=8) for d in (start, end)]
    # 比率和分子分母取自同一行集合，避免用舍入后的比率倒推金额。
    evidence = (
        [metrics["profit"].label("profit"), sales.label("sales")] if plan.metric == "margin" else []
    )
    stmt = select(*groups, value, *evidence).where(c.paid_at >= lo, c.paid_at < hi)
    if plan.region:
        stmt = stmt.where(c.region == plan.region)
    if groups:
        stmt = stmt.group_by(*groups)
        stmt = (
            stmt.order_by(*groups)
            if plan.dimension in ("month", "day")
            else stmt.order_by(value.desc(), *groups)
        )
    return stmt.limit(literal_column("201"))
