"""公众号留言接口：列表分页、回复/精选/删除/开关、能力探测与错误映射。

错误只保留异常类名与 errcode/errmsg 摘要，不记录 URL、token 或 openid。
留言列表只返回 openid 不返回昵称：解析时不读取 openid，展示层统一输出「读者」。
"""

from datetime import UTC, datetime

import httpx

from app.errors import AppError
from app.services.wechat_metrics import (
    IP_NOT_ALLOWED_CODES,
    METRIC_DENIED_CODES,
    RATE_LIMIT_CODES,
    WechatMetricsError,
    stable_access_token,
)

BASE_URL = "https://api.weixin.qq.com/cgi-bin/comment"
LIST_URL = f"{BASE_URL}/list"
REPLY_URL = f"{BASE_URL}/reply/add"
ELECT_URL = f"{BASE_URL}/markelect"
UNELECT_URL = f"{BASE_URL}/unmarkelect"
DELETE_URL = f"{BASE_URL}/delete"
OPEN_URL = f"{BASE_URL}/open"
CLOSE_URL = f"{BASE_URL}/close"
TIMEOUT = 15.0
PAGE_SIZE = 50
MAX_COMMENTS = 100

ACTION_URLS = {
    "reply": REPLY_URL,
    "elect": ELECT_URL,
    "unelect": UNELECT_URL,
    "delete": DELETE_URL,
    "open": OPEN_URL,
    "close": CLOSE_URL,
}

MAX_USER_COMMENT_ID = 2**63 - 1


def parse_user_comment_id(value: int | str | None) -> int:
    """把留言标识收敛为合法正整数；非法值统一 422，绝不抛 ValueError 变成 500。"""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise AppError("invalid_comment_id", "留言标识不合法", 422)
    text = str(value).strip()
    if not text.isdigit():
        raise AppError("invalid_comment_id", "留言标识不合法", 422)
    number = int(text)
    if number <= 0 or number > MAX_USER_COMMENT_ID:
        raise AppError("invalid_comment_id", "留言标识不合法", 422)
    return number


class WechatCommentError(RuntimeError):
    """错误消息只含 errcode/errmsg 摘要，绝不回显 token、URL 或 openid。"""

    def __init__(self, message: str, errcode: int = 0):
        super().__init__(message)
        self.errcode = errcode


async def comment_token(client: httpx.AsyncClient, creds: dict) -> str:
    try:
        return await stable_access_token(client, creds)
    except WechatMetricsError as exc:
        raise WechatCommentError(str(exc), errcode=exc.errcode) from None


async def _post(
    client: httpx.AsyncClient, url: str, token: str, payload: dict
) -> dict:
    try:
        response = await client.post(
            url, params={"access_token": token}, json=payload, timeout=TIMEOUT
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatCommentError(
            f"公众号留言接口请求失败（{type(exc).__name__}）"
        ) from None
    except ValueError:
        raise WechatCommentError("公众号留言接口响应格式异常") from None
    if not isinstance(data, dict):
        raise WechatCommentError("公众号留言接口响应格式异常")
    return data


def _check(data: dict) -> None:
    errcode = data.get("errcode")
    if errcode:
        raise WechatCommentError(
            f"公众号留言接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}",
            errcode=int(errcode),
        )


async def fetch_comments(
    client: httpx.AsyncClient,
    token: str,
    msg_data_id: str,
    *,
    index: int = 0,
    limit: int = MAX_COMMENTS,
) -> dict:
    """分页拉取留言，单篇最多 limit 条（默认 100），超限由 truncated 标记。"""
    items: list[dict] = []
    total = 0
    begin = 0
    while begin < limit:
        data = await _post(
            client,
            LIST_URL,
            token,
            {
                "msg_data_id": msg_data_id,
                "index": index,
                "begin": begin,
                "count": min(PAGE_SIZE, limit - begin),
                "type": 0,
            },
        )
        _check(data)
        total = int(data.get("total") or 0)
        page = data.get("comment") if isinstance(data.get("comment"), list) else []
        items.extend(item for item in page if isinstance(item, dict))
        if len(page) < PAGE_SIZE or len(items) >= min(total, limit):
            break
        begin += PAGE_SIZE
    return {
        "total": total,
        "items": items[:limit],
        "truncated": total > limit,
    }


async def comment_action(
    client: httpx.AsyncClient,
    token: str,
    action: str,
    *,
    msg_data_id: str,
    user_comment_id: int | str | None = None,
    content: str | None = None,
    index: int = 0,
) -> None:
    """执行回复/精选/取消精选/删除/开关留言。"""
    url = ACTION_URLS.get(action)
    if url is None:
        raise ValueError(f"unknown comment action: {action}")
    payload: dict = {"msg_data_id": msg_data_id, "index": index}
    if user_comment_id is not None:
        payload["user_comment_id"] = parse_user_comment_id(user_comment_id)
    if action == "reply":
        text = (content or "").strip()
        if not text:
            raise AppError("comment_reply_empty", "回复内容不能为空", 422)
        payload["content"] = text[:600]
    data = await _post(client, url, token, payload)
    _check(data)


async def probe_comment_capability(
    client: httpx.AsyncClient, token: str, msg_data_id: str
) -> str:
    """探测留言能力：权限拒绝返回 unavailable，其余错误照常抛出。"""
    data = await _post(
        client,
        LIST_URL,
        token,
        {"msg_data_id": msg_data_id, "index": 0, "begin": 0, "count": 1, "type": 0},
    )
    errcode = int(data.get("errcode") or 0)
    if errcode in METRIC_DENIED_CODES:
        return "unavailable"
    if errcode:
        raise WechatCommentError(
            f"公众号留言接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}",
            errcode=errcode,
        )
    return "available"


def _timestamp(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC) if value else None
    except (TypeError, ValueError, OSError):
        return None


def parse_comment(item: dict) -> dict:
    """解析单条留言，只保留业务字段；openid 与昵称一律不保存。"""
    reply = item.get("reply") if isinstance(item.get("reply"), dict) else {}
    return {
        "platform_comment_id": str(item.get("user_comment_id") or ""),
        "content": str(item.get("content") or "")[:1000],
        "platform_created_at": _timestamp(item.get("create_time")),
        "is_elected": int(item.get("comment_type") or 0) == 1,
        "reply_content": str(reply.get("content") or "")[:1000],
        "reply_at": _timestamp(reply.get("create_time")),
    }


def map_comment_error(exc: WechatCommentError) -> AppError:
    """把留言接口错误映射为可操作错误码（消息不含 URL/token/openid）。"""
    if exc.errcode in METRIC_DENIED_CODES:
        return AppError(
            "wechat_comment_unsupported",
            "账号无留言权限或文章缺少定位信息，请在公众号后台确认留言功能已开通",
            409,
        )
    if exc.errcode in IP_NOT_ALLOWED_CODES:
        return AppError(
            "wechat_ip_not_allowed",
            "公众号 IP 白名单未放行，请将服务器出口 IP 加入公众号后台白名单",
            409,
        )
    if exc.errcode in RATE_LIMIT_CODES:
        return AppError(
            "wechat_rate_limited", "公众号接口调用频率受限，请稍后重试", 429
        )
    return AppError("wechat_comment_failed", "公众号留言接口调用失败，请稍后重试", 502)