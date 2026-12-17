import sqlglot
from sqlglot import exp

from app.query.builder import FIELDS
from app.query.plan import DIMS, METRICS


class Denied(ValueError):
    pass


def check_sql(sql: str):
    # 仅接收内部查询构造器产生的模板。拒绝未知表达式和多语句。
    if any(x in sql for x in (";", "--", "/*", "#", "@")):
        raise Denied("不允许额外指令")
    try:
        (tree,) = sqlglot.parse(sql, read="mysql")
    except (sqlglot.errors.SqlglotError, ValueError) as exc:
        raise Denied("语句无法验证") from exc
    if (
        not isinstance(tree, exp.Select)
        or not tree.args.get("where")
        or not tree.args.get("limit")
        or tree.args["limit"].expression.sql() != "201"
    ):
        raise Denied("缺少查询边界")
    for bound in (exp.GTE, exp.LT):
        if not any(
            isinstance(term.this, exp.Column)
            and term.this.name == "paid_at"
            and isinstance(term.expression, exp.Placeholder)
            for term in tree.args["where"].find_all(bound)
        ):
            raise Denied("时间范围缺失")
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or tables[0].sql() != "v_sales_lines":
        raise Denied("数据源未授权")
    allowed = {
        "select",
        "from",
        "table",
        "identifier",
        "alias",
        "column",
        "where",
        "and",
        "gte",
        "lt",
        "eq",
        "placeholder",
        "group",
        "order",
        "ordered",
        "limit",
        "literal",
        "sum",
        "count",
        "distinct",
        "round",
        "div",
        "mul",
        "nullif",
        "paren",
        "dateadd",
        "interval",
        "var",
        "timetostr",
        "tsordstotimestamp",
        "cast",
        "datatype",
    }
    for node in tree.walk():
        if node.key not in allowed:
            raise Denied(f"不支持表达式 {node.key}")
        if isinstance(node, exp.Column):
            if (
                node.table
                and node.table != "v_sales_lines"
                or node.name not in set(FIELDS) | METRICS.keys() | DIMS.keys()
            ):
                raise Denied("列未授权")
            if node.name == "order_id" and not (
                isinstance(node.parent, exp.Distinct) and isinstance(node.parent.parent, exp.Count)
            ):
                raise Denied("订单号仅供去重")
    if len(list(tree.find_all(exp.Select))) != 1 or not tree.find(exp.AggFunc):
        raise Denied("仅允许聚合查询")
    return tree
