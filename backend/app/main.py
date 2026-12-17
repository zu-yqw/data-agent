import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.history import Owner, engine
from app.query.executor import execute, schema
from app.query.plan import TODAY, Month, Plan
from app.query.policy import Denied
from app.stream import encode_packet, router

app = FastAPI(title="DataAgent 经营分析")


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI 默认错误详情包含用户输入，敏感内容不得随报错原样返回。
    sensitive = any("敏感信息" in err["msg"] for err in exc.errors())
    message = "请移除密钥、手机号等敏感信息。" if sensitive else "请检查问题长度、编号或年月格式。"
    return JSONResponse({"detail": message}, status_code=422)


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(Denied)
async def source_error(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("uvicorn.error").warning("source_error=%s", type(exc).__name__)
    return JSONResponse(
        {"detail": "数据源或记录服务暂不可用，请核查连接与视图版本。"}, status_code=503
    )


@app.get("/api/v1/health")
def health():
    return {"status": "ok"}


@app.get("/api/v1/ready")
def ready() -> dict[str, str]:
    # 就绪检查验证真实依赖，存活检查不查库，也不发起计费请求。
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT name FROM users LIMIT 0")
    schema()
    return {"status": "ready"}


@app.get("/api/v1/sales/top-products")
def champions(owner: Owner, month: Month) -> dict:
    return encode_packet(execute(Plan(period=month, dimension="product", mode="top")))


@app.get("/api/v1/sources")
def sources(owner: Owner):
    return [{"id": "demo", "name": "电商经营 · 模拟数据"}]


@app.get("/api/v1/sources/demo/schema")
def catalog(owner: Owner):
    return schema()


@app.post("/api/v1/sources/demo/test")
def test_source(owner: Owner):
    return {"status": "ok", "version": schema()["version"]}


app.include_router(router, prefix="/api/v1")


@app.get("/api/v1/config")
def config():
    return {
        "mode": settings.model_mode,
        "today": TODAY.isoformat(),
        "source": "电商经营 · 模拟数据",
    }
