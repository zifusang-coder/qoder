"""公众号 datacube 数据回收：抓取、字段映射与按字段合并 upsert。"""

import httpx
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models.analytics import AnalyticsSnapshot

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
SUMMARY_URL = "https://api.weixin.qq.com/datacube/getarticlesummary"
TOTAL_URL = "https://api.weixin.qq.com/datacube/getarticletotal"
TIMEOUT = 15.0

WECHAT_METRIC_MAP = {
    "int_page_read_user": "views",
    "like_user": "likes",
    "share_user": "shares",
    "add_to_fav_user": "saves",
}
METRIC_DENIED_CODES = (48001, 61023)

_INSERT_BY_DIALECT = {
    "postgresql": postgresql_insert,
    "sqlite": sqlite_insert,
}


class WechatMetricsError(RuntimeError):
    """错误消息只含 errcode/errmsg 摘要，绝不回显 token 或 URL。"""

    def __init__(self, message: str, errcode: int = 0):
        super().__init__(message)
        self.errcode = errcode


async def _request_json(client: httpx.AsyncClient, url: str, **kwargs) -> dict:
    try:
        response = await client.request("GET", url, timeout=TIMEOUT, **kwargs)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatMetricsError(f"公众号数据接口请求失败（{type(exc).__name__}）") from None
    except ValueError:
        raise WechatMetricsError("公众号数据接口响应格式异常") from None
    if not isinstance(data, dict):
        raise WechatMetricsError("公众号数据接口响应格式异常")
    return data


async def stable_access_token(client: httpx.AsyncClient, creds: dict) -> str:
    try:
        response = await client.post(
            TOKEN_URL,
            timeout=TIMEOUT,
            json={
                "grant_type": "client_credential",
                "appid": creds["app_id"],
                "secret": creds["app_secret"],
                "force_refresh": False,
            },
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatMetricsError(f"公众号 access_token 获取失败（{type(exc).__name__}）") from None
    token = data.get("access_token")
    if data.get("errcode") or not isinstance(token, str) or not token:
        raise WechatMetricsError(
            f"公众号 access_token 获取失败：{data.get('errcode')} {data.get('errmsg', '')}",
            errcode=int(data.get("errcode") or 0),
        )
    return token


def _rows(data: dict) -> list[dict]:
    errcode = data.get("errcode")
    if errcode:
        raise WechatMetricsError(
            f"公众号数据接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}",
            errcode=int(errcode),
        )
    rows = data.get("list")
    return rows if isinstance(rows, list) else []


async def fetch_article_summary(
    client: httpx.AsyncClient, token: str, begin: str, end: str
) -> list[dict]:
    data = await _request_json(
        client, SUMMARY_URL, params={"access_token": token, "begin_date": begin, "end_date": end}
    )
    return _rows(data)


async def fetch_article_total(
    client: httpx.AsyncClient, token: str, begin: str, end: str
) -> list[dict]:
    data = await _request_json(
        client, TOTAL_URL, params={"access_token": token, "begin_date": begin, "end_date": end}
    )
    return _rows(data)


async def upsert_wechat_metrics(
    session: AsyncSession, tenant_id: str, rows: list[dict]
) -> int:
    """按字段合并：只覆盖 views/likes/shares/saves 与 raw。

    已存在行的 comments/followers_delta 保留原值；新插入行这两项写 0。
    不复用 CSV 导入的全字段 upsert（那里会清零这两个口径）。
    """
    if not rows:
        return 0
    insert = _INSERT_BY_DIALECT.get(session.get_bind().dialect.name)
    if insert is None:
        raise AppError("unsupported_database", "当前数据库不支持数据回收", 500)
    values = [
        {
            "tenant_id": tenant_id,
            "content_id": row["content_id"],
            "platform": "wechat",
            "captured_at": row["captured_at"],
            "views": int(row["views"]),
            "likes": int(row["likes"]),
            "shares": int(row["shares"]),
            "saves": int(row["saves"]),
            "comments": 0,
            "followers_delta": 0,
            "raw": row.get("raw") or {},
        }
        for row in rows
    ]
    statement = insert(AnalyticsSnapshot).values(values)
    excluded = statement.excluded
    statement = statement.on_conflict_do_update(
        index_elements=["tenant_id", "content_id", "platform", "captured_at"],
        set_={
            "views": excluded.views,
            "likes": excluded.likes,
            "shares": excluded.shares,
            "saves": excluded.saves,
            "raw": excluded.raw,
        },
    )
    await session.execute(statement)
    await session.commit()
    return len(values)
