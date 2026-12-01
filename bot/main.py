"""publisher-bot 服务入口：/health 公开，其余路由一律挂 Bearer 令牌鉴权。"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from bot.auth import BotHTTPError
from bot.routes import router

app = FastAPI(title="publisher-bot")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.exception_handler(BotHTTPError)
async def bot_http_error_handler(_request: Request, exc: BotHTTPError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


app.include_router(router)
