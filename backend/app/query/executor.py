import json
import time
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

from pymysql.constants import FIELD_TYPE
from sqlalchemy import Connection
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import SQLAlchemyError

from app.db import business
from app.query.builder import FIELD_TYPES, FIELDS, build
from app.query.plan import DIMS, METRICS, Plan
from app.query.policy import Denied, check_sql

SCHEMA_VERSION = "sales-lines-v1"
METRIC_VERSION = "v2"
DEFINITIONS = {
    "sales": "按支付时间汇总明细实付金额（已分摊优惠，未扣退款）。",
    "quantity": "汇总已支付明细的商品件数。",
    "orders": "同一分组内按已支付订单号去重计数，跨分组不可直接相加。",
    "average": "支付销售额 ÷ 支付订单数，订单数为零时不可计算。",
    "profit": "汇总明细实付金额减去成交时单位成本乘以件数的差额。",
    "margin": "商品毛利合计 ÷ 支付销售额合计 × 100%，销售额为零时不可计算。",
}
EXAMPLES = {
    "sales": "近半年销售额趋势",
    "quantity": "本月各地区销量",
    "orders": "上月订单数",
    "average": "上月华东客单价",
    "profit": "上月各商品毛利",
    "margin": "上月各商品毛利率",
}


@contextmanager
def statement_budget(conn: Connection, deadline: float | None):
    """剩余预算不足五秒时缩短 MySQL 的单条查询上限，归还连接前恢复。"""
    remaining_ms = int((deadline - time.monotonic()) * 1000) if deadline is not None else 5000
    if remaining_ms < 1:
        raise TimeoutError("查询预算已用尽")
    if remaining_ms < 5000:
        conn.exec_driver_sql("SET SESSION max_execution_time=%s", (remaining_ms,))
    try:
        yield
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("查询超过任务期限")
    finally:
        if remaining_ms < 5000 and not conn.invalidated:
            try:
                conn.exec_driver_sql("SET SESSION max_execution_time=5000")
            except SQLAlchemyError:
                # 防止借出携带异常会话状态的连接。
                conn.invalidate()
                raise


def read_source(conn: Connection, deadline: float | None = None) -> dict:
    """使用视图查询返回的列描述，无需开放原表或 SHOW VIEW。"""
    with (
        statement_budget(conn, deadline),
        conn.exec_driver_sql("SELECT * FROM v_sales_lines LIMIT 0") as result,
    ):
        columns = result.cursor.description
        if {c[0]: c[1] for c in columns} != FIELD_TYPES or any(
            c[5] != 2 for c in columns if c[0] in {"sales", "profit"}
        ):
            raise Denied("销售视图的字段、类型或金额小数位发生变化")

    with (
        statement_budget(conn, deadline),
        conn.exec_driver_sql("SELECT * FROM v_coverage LIMIT 2") as result,
    ):
        expected = {
            "id": FIELD_TYPE.VAR_STRING,
            "start_date": FIELD_TYPE.DATE,
            "through_date": FIELD_TYPE.DATE,
            "missing": FIELD_TYPE.JSON,
        }
        if {c[0]: c[1] for c in result.cursor.description} != expected:
            raise Denied("批次视图结构发生变化")
        batches = result.mappings().all()

    # 明细没有批次外键。多行元数据无法与明细可靠配对，禁止任取一行。
    if len(batches) != 1:
        raise Denied("演示数据源必须且只能有一个批次")
    batch = dict(batches[0])
    start, end = batch["start_date"], batch["through_date"]
    if not batch["id"].strip() or not start or not end or end < start:
        raise Denied("批次信息无效")
    try:
        missing = json.loads(batch["missing"])
        if not isinstance(missing, list) or any(
            not start <= date.fromisoformat(d) <= end for d in missing
        ):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise Denied("批次缺失日期无效") from exc
    return batch


def complete(coverage: dict, dates: tuple[date, date]) -> bool:
    start, end = dates
    return coverage["start_date"] <= start < end <= coverage["through_date"] + timedelta(
        days=1
    ) and not any(start <= date.fromisoformat(d) < end for d in json.loads(coverage["missing"]))


def provenance(batch: dict) -> dict:
    return {
        "batch_id": batch["id"],
        "schema_version": SCHEMA_VERSION,
        "version": METRIC_VERSION,
        "start_date": batch["start_date"],
        "through_date": batch["through_date"],
    }


def schema(deadline: float | None = None) -> dict:
    with business.connect() as conn:
        batch = read_source(conn, deadline)
    return {
        "source": "commerce_demo",
        "fields": FIELDS,
        "metrics": METRICS,
        "definitions": DEFINITIONS,
        "examples": EXAMPLES,
        "dimensions": DIMS,
        "relations": ["地区 → 订单 → 订单明细", "商品 → 订单明细"],
        "version": batch["id"],
        "schema_version": SCHEMA_VERSION,
        "start_date": batch["start_date"],
        "through_date": batch["through_date"],
    }


def zero(metric: str) -> int | Decimal | None:
    if metric in ("average", "margin"):
        return None
    return Decimal("0.00") if metric in ("sales", "profit") else 0


def execute(
    plan: Plan,
    dates: tuple[date, date] | None = None,
    connection: Connection | None = None,
    *,
    batch: dict | None = None,
    deadline: float | None = None,
) -> dict:
    if connection is None:
        with business.connect() as conn:
            return execute(plan, dates, conn, deadline=deadline)
    batch = batch or read_source(connection, deadline)
    dates = dates or plan.dates()
    covered = complete(batch, dates)
    statement = build(plan, dates)
    template = statement.compile(dialect=mysql.dialect(paramstyle="qmark"))
    check_sql(str(template))
    with statement_budget(connection, deadline):
        rows = [dict(r) for r in connection.execute(statement).mappings()]
    metric = plan.metric
    for row in rows:
        if row.get("quantity") is not None:
            row["quantity"] = int(row["quantity"])

    # COUNT 对空集返回 0，SUM 返回 NULL。毛利率还需用分母区分零实付和空集。
    if plan.dimension == "total" and rows:
        value = rows[0][metric]
        no_data = rows[0].get("sales", value) is None or (metric == "orders" and value == 0)
        if no_data:
            rows = []
    empty = not rows
    undefined = any(r[metric] is None for r in rows)
    if empty and covered and plan.dimension == "total":
        row = {metric: zero(metric)}
        if metric == "margin":
            row.update(sales=zero("sales"), profit=zero("profit"))
        rows = [row]
    if plan.mode == "top" and rows:
        rows = [r for r in rows if r[metric] is not None and r[metric] == rows[0][metric]]

    status, note = "ok", ""
    if len(rows) > 200:
        status, note = "truncated", "结果截断，仅展示前 200 行，暂停衍生统计。"
    elif not covered:
        status, note = "incomplete", "数据覆盖不完整，仅展示已有记录，暂停衍生统计。"
    elif empty:
        status, note = "empty", "该范围数据已同步，没有支付记录。"
    elif undefined:
        status, note = "undefined", "销售额为零时毛利率不可计算，空值不参与排名。"
    return {
        "rows": rows[:200],
        "truncated": len(rows) > 200,
        "complete": covered and len(rows) <= 200,
        "status": status,
        "note": note,
        "formula": DEFINITIONS[metric],
        "sql": str(template),
        "params": [template.params[key] for key in template.positiontup],
        "dates": dates,
        "plan": plan.model_dump(),
        **provenance(batch),
    }
