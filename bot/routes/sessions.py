"""扫码登录与会话检查路由：登录发起、轮询与登录态校验。"""

from datetime import UTC, datetime

from fastapi import APIRouter
from pydantic import BaseModel

from bot import sessions as session_service
from bot.auth import BotHTTPError
from bot.pages import BROWSER_PLATFORMS

router = APIRouter()


class LoginRequest(BaseModel):
    account_id: str


def _require_platform(platform: str) -> None:
    if platform not in BROWSER_PLATFORMS:
        raise BotHTTPError(404, "platform_not_supported", f"不支持的平台 {platform}")


@router.post("/sessions/{platform}/login")
async def login_session(platform: str, body: LoginRequest) -> dict:
    _require_platform(platform)
    session, qr_png = await session_service.start_login(platform, body.account_id)
    return {"session_id": session.session_id, "qr_png_base64": qr_png}


@router.get("/sessions/{platform}/login/{session_id}")
async def poll_login(platform: str, session_id: str) -> dict:
    _require_platform(platform)
    # 校验会话归属平台：跨平台轮询（如小红书会话走快手路径）一律 404
    session = await session_service.poll(session_id, platform)
    if session is None:
        raise BotHTTPError(404, "session_not_found", f"登录会话 {session_id} 不存在")
    return {"state": session.state, "account_id": session.account_id}


@router.get("/sessions/{platform}/{account_id}")
async def check_session(platform: str, account_id: str) -> dict:
    _require_platform(platform)
    valid = await session_service.check_session(platform, account_id)
    return {"valid": valid, "checked_at": datetime.now(UTC).isoformat()}
