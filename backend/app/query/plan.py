from datetime import date
from typing import Annotated, Literal

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict, Field, model_validator

TODAY = date(2026, 12, 16)  # 固定模拟时钟
MONTH_PATTERN = r"20[0-9]{2}-(0[1-9]|1[0-2])"
Month = Annotated[str, Field(pattern=f"^{MONTH_PATTERN}$")]
METRICS = {
    "sales": "支付销售额",
    "quantity": "销量",
    "orders": "支付订单数",
    "margin": "商品毛利率",
    "profit": "商品毛利",
    "average": "客单价",
}
DIMS = {
    "product": "商品",
    "region": "地区",
    "month": "月份",
    "day": "日期",
    "category": "品类",
    "total": "合计",
}


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Literal["sales", "orders", "quantity", "profit", "margin", "average"] = "sales"
    dimension: Literal["product", "region", "category", "day", "month", "total"] = "total"
    period: str = Field(
        default="last_month",
        pattern=f"^(last_month|this_month|six_months|year|{MONTH_PATTERN})$",
    )
    region: Literal["华东", "华南", "华北", "西南", "华中"] | None = None
    mode: Literal["normal", "top", "mom", "yoy", "decline", "share", "anomaly"] = "normal"
    comparison: Literal["mom", "yoy"] | None = None

    @model_validator(mode="after")
    def compatible(self):
        # decline 只决定筛选方向，不能覆盖同比或环比的基期。
        if self.mode == "decline":
            self.comparison = self.comparison or "mom"
        elif self.mode in ("mom", "yoy"):
            if self.comparison and self.comparison != self.mode:
                raise ValueError("比较周期相互矛盾")
            self.comparison = self.mode
        elif self.comparison:
            raise ValueError("当前统计模式不支持同期比较")
        if self.mode in ("top", "share") and self.dimension not in (
            "region",
            "category",
            "product",
        ):
            raise ValueError("需要分类维度")
        if self.mode == "decline" and self.dimension != "region":
            raise ValueError("仅支持地区下降分析")
        if self.mode == "share" and self.metric not in ("sales", "quantity"):
            raise ValueError("只支持销售额或销量构成")
        if self.mode == "anomaly" and (self.dimension != "day" or self.metric != "sales"):
            raise ValueError("只支持日销售额异常")
        if self.mode in ("mom", "yoy", "decline") and (
            self.dimension in ("day", "month") or self.period in ("year", "six_months")
        ):
            raise ValueError("比较需要单个月份与非时间维度")
        return self

    def dates(self) -> tuple[date, date]:
        month = TODAY.replace(day=1)
        if self.period in ("this_month", TODAY.strftime("%Y-%m")):
            return month, TODAY
        if self.period in ("last_month", "six_months", "year"):
            return month - relativedelta(
                months={"last_month": 1, "six_months": 6, "year": 12}[self.period]
            ), month
        start = date.fromisoformat(self.period + "-01")
        return start, start + relativedelta(months=1)
