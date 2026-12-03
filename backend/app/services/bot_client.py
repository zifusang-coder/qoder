"""publisher-bot HTTP 客户端：Bearer 令牌调用 bot 的发布与扫码登录接口。"""

import httpx

from app.config import get_settings
from app.errors import AppError

TIMEOUT = 120.0
# bot 确认提交前有 30–120s 随机延迟，confirm 单独放宽超时
CONFIRM_TIMEOUT = 300.0


def _require_token(settings) -> str:
    token = settings.bot_token
    if not token:
        raise AppError("bot_not_configured", "publisher-bot 未配置", 503)
    return token


async def _request_json(method: str, path: str, *, timeout: float, **kwargs) -> dict:
    settings = get_settings()
    token = _require_token(settings)
    try:
        async with httpx.AsyncClient(
            base_url=settings.bot_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        ) as client:
            response = await client.request(method, path, **kwargs)
            data = response.json()
    except httpx.HTTPError:
        # 只暴露固定文案，绝不回显 URL、token 或请求体
        raise AppError("bot_unreachable", "publisher-bot 无法访问", 502) from None
    except ValueError:
        raise AppError("bot_response_invalid", "publisher-bot 响应格式异常", 502) from None

    if response.is_success:
        return data if isinstance(data, dict) else dict(data)

    code = data.get("code") if isinstance(data, dict) else None
    message = data.get("message") if isinstance(data, dict) else ""
    if not isinstance(code, str) or not code:
        raise AppError("bot_response_invalid", "publisher-bot 响应格式异常", 502)
    # bot 错误透传：code/message 原样映射为 AppError，HTTP 状态码保持不变
    raise AppError(
        code,
        message if isinstance(message, str) else code,
        response.status_code,
    )


async def bot_publish(
    platform: str,
    account_id: str,
    *,
    mode: str,
    title: str,
    body_html: str | None = None,
    body_text: str | None = None,
    media_paths: list[str] | None = None,
    cover: str | None = None,
    tags: list[str] | None = None,
    category: str | None = None,
) -> dict:
    content: dict = {
        "title": title,
        "media": list(media_paths or []),
        "cover": cover,
        "tags": list(tags or []),
        "category": category,
    }
    if body_html:
        content["body_html"] = body_html
    if body_text:
        content["body_text"] = body_text
    payload = {
        "platform": platform,
        "account_id": account_id,
        "mode": mode,
        "content": content,
    }
    return await _request_json("POST", "/publish", timeout=TIMEOUT, json=payload)


async def bot_confirm(task_id: str) -> dict:
    return await _request_json(
        "POST", f"/publish/{task_id}/confirm", timeout=CONFIRM_TIMEOUT
    )


async def bot_task_status(task_id: str) -> dict:
    return await _request_json("GET", f"/publish/{task_id}", timeout=TIMEOUT)


async def bot_login(platform: str, account_id: str) -> dict:
    return await _request_json(
        "POST",
        f"/sessions/{platform}/login",
        timeout=TIMEOUT,
        json={"account_id": account_id},
    )


async def bot_login_status(platform: str, session_id: str) -> dict:
    return await _request_json(
        "GET", f"/sessions/{platform}/login/{session_id}", timeout=TIMEOUT
    )


async def bot_check_session(platform: str, account_id: str) -> dict:
    return await _request_json(
        "GET", f"/sessions/{platform}/{account_id}", timeout=TIMEOUT
    )
