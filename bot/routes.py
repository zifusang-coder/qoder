"""受令牌保护的业务路由：占位结构，后续任务补齐会话与发布实现。"""

from fastapi import APIRouter, Depends

from bot.auth import BotHTTPError, require_token

router = APIRouter(dependencies=[Depends(require_token)])


@router.post("/sessions/{platform}/login")
async def login_session(platform: str) -> dict:
    """占位：登录会话建立将在后续任务实现。"""
    raise BotHTTPError(501, "not_implemented", f"平台 {platform} 的登录会话功能尚未实现")
