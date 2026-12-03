"""Bearer 令牌鉴权：BOT_TOKEN 未配置时非 /health 接口 503，令牌不符 401。"""

import secrets
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from bot.settings import get_settings

_bearer = HTTPBearer(auto_error=False)


class BotHTTPError(Exception):
    """publisher-bot 统一错误：渲染为 {"code": ..., "message": ...}。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def require_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """FastAPI 依赖：校验 Authorization: Bearer <token>。

    - settings.bot_token 为空 → 503 bot_disabled
    - 缺失/非 Bearer/令牌不符 → 401 bot_unauthorized
    """
    settings = get_settings()
    if not settings.bot_token:
        raise BotHTTPError(503, "bot_disabled", "publisher-bot 未配置 BOT_TOKEN，服务未启用")
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise BotHTTPError(401, "bot_unauthorized", "缺少 Bearer 令牌")
    # 常量时间比较，避免按字节比较泄露令牌前缀
    if not secrets.compare_digest(
        credentials.credentials.encode("utf-8"), settings.bot_token.encode("utf-8")
    ):
        raise BotHTTPError(401, "bot_unauthorized", "令牌无效")
