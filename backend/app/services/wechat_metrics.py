"""公众号 datacube 数据回收：抓取、字段映射、按字段合并 upsert 与回收编排。"""

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models.analytics import AnalyticsSnapshot, AnalyticsUnmatchedArticle
from app.models.project import Content
from app.publish.credentials import load_credential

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
IP_NOT_ALLOWED_CODES = (40164,)
RATE_LIMIT_CODES = (45009, 45047)

_INSERT_BY_DIALECT = {
    "postgresql": postgresql_insert,
    "sqlite": sqlite_insert,
}


class WechatMetricsError(RuntimeError):
    """错误消息只含 errcode/errmsg 摘要，绝不回显 token 或 URL。"""

    def __init__(self, message: str, errcode: int = 0):
        super().__init__(message)
        self.errcode = errcode


def map_wechat_error(exc: WechatMetricsError) -> AppError:
    """把公众号接口错误映射为可操作错误码（消息不含 URL/token/secret）。"""
    if exc.errcode in METRIC_DENIED_CODES:
        return AppError(
            "wechat_metrics_denied",
            "公众号接口权限不足，请在公众号后台确认「数据统计」接口权限",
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
    return AppError("wechat_metrics_failed", "公众号接口调用失败，请稍后重试", 502)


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


def _denied(exc: WechatMetricsError) -> bool:
    return exc.errcode in METRIC_DENIED_CODES


def _to_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _mark_unavailable(session: AsyncSession, account) -> None:
    # 先拷贝再改键：在加载出的 dict 上原位改键，committed_state 持同一对象，
    # flush 的相等比较会判定“未变更”而不发 UPDATE，停用标记就落不了库
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    meta["metrics_capability"] = "unavailable"
    account.meta = meta


async def _match_content(session: AsyncSession, tenant_id: str, title: str):
    hits = (
        await session.execute(
            select(Content.id).where(
                Content.tenant_id == tenant_id,
                func.trim(Content.title) == title,
            )
        )
    ).scalars().all()
    return hits[0] if len(hits) == 1 else None


async def refresh_account_metrics(
    session: AsyncSession,
    account,
    *,
    now: datetime,
    days: int = 7,
) -> dict:
    """按日回收公众号文章数据：唯一标题命中落快照，未匹配落库，权限拒绝则停用能力。

    每日快照以 getarticlesummary 为准；getarticletotal 是累计口径，
    只并入未匹配行的 metrics["totals"]，不进快照（避免双写重复计数）。
    """
    # worker 跨会话传入游离实例：先并入当前会话，meta 变更才能落库
    account = await session.merge(account)
    result = {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}
    meta = account.meta if isinstance(account.meta, dict) else {}
    if meta.get("metrics_capability") == "unavailable":
        return result

    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    snapshot_rows: list[dict] = []
    unmatched: dict[str, dict] = {}  # title -> 行数据（聚合每日数据与累计口径）
    async with httpx.AsyncClient() as client:
        token = await stable_access_token(client, creds)
        for offset in range(1, days + 1):
            day = (now - timedelta(days=offset)).date()
            iso = day.isoformat()
            try:
                rows = await fetch_article_summary(client, token, iso, iso)
            except WechatMetricsError as exc:
                if _denied(exc):
                    _mark_unavailable(session, account)
                    result["denied"] = True
                    await session.commit()
                    return result
                raise
            for row in rows:
                result["fetched"] += 1
                title = str(row.get("title") or "").strip()
                if not title:
                    continue
                target = await _match_content(session, account.tenant_id, title)
                metrics = {
                    WECHAT_METRIC_MAP[key]: _to_int(row.get(key))
                    for key in WECHAT_METRIC_MAP
                }
                if target is not None:
                    snapshot_rows.append(
                        {
                            "content_id": target,
                            "captured_at": day,
                            **metrics,
                            "raw": {
                                "source": "wechat_api",
                                "msgid": row.get("msgid", ""),
                            },
                        }
                    )
                    result["matched"] += 1
                else:
                    bucket = unmatched.setdefault(
                        title,
                        {
                            "platform": "wechat",
                            "title": title,
                            "published_at": day,
                            "metrics": {"daily": {}, "totals": {}},
                            "account_id": account.id,
                        },
                    )
                    # 循环先新后旧：新行取标题最早出现日作为 published_at
                    bucket["published_at"] = min(bucket["published_at"], day)
                    bucket["metrics"]["daily"][iso] = metrics
        yesterday = (now - timedelta(days=1)).date().isoformat()
        try:
            totals = await fetch_article_total(client, token, yesterday, yesterday)
        except WechatMetricsError as exc:
            if _denied(exc):
                _mark_unavailable(session, account)
                result["denied"] = True
                await session.commit()
                return result
            totals = []
        for row in totals:
            title = str(row.get("title") or "").strip()
            if title not in unmatched:
                continue
            # 真实 getarticletotal：累计值嵌套在每个 list 项的 details[]，
            # 取 stat_date 最晚一条（累计至当日）
            details = row.get("details")
            if not isinstance(details, list) or not details:
                continue  # 无 details → totals 维持空
            latest = max(
                (item for item in details if isinstance(item, dict)),
                key=lambda item: str(item.get("stat_date") or ""),
                default=None,
            )
            if latest is not None:
                unmatched[title]["metrics"]["totals"] = {
                    key: _to_int(latest.get(key)) for key in WECHAT_METRIC_MAP
                }

    await upsert_wechat_metrics(session, account.tenant_id, snapshot_rows)
    for row in unmatched.values():
        # 只按 (tenant_id, platform, title) 查找：published_at 每晚前移漂移，
        # 不再作为匹配键，避免每晚新开一行
        existing = (
            await session.execute(
                select(AnalyticsUnmatchedArticle)
                .where(
                    AnalyticsUnmatchedArticle.tenant_id == account.tenant_id,
                    AnalyticsUnmatchedArticle.platform == "wechat",
                    AnalyticsUnmatchedArticle.title == row["title"],
                )
                .order_by(
                    AnalyticsUnmatchedArticle.published_at.asc(),
                    AnalyticsUnmatchedArticle.id.asc(),
                )
            )
        ).scalars().first()
        if existing is None:
            session.add(AnalyticsUnmatchedArticle(tenant_id=account.tenant_id, **row))
        else:
            # 按日合并：同日覆盖、历史日期保留（totals 是累计快照，整体覆盖）
            # published_at 保留已有行的原值
            existing_daily = dict(existing.metrics.get("daily") or {})
            existing_daily.update(row["metrics"]["daily"])
            existing.metrics = {**row["metrics"], "daily": existing_daily}
            existing.account_id = account.id
    result["unmatched"] = len(unmatched)
    await session.commit()
    return result


async def assign_unmatched(
    session: AsyncSession,
    *,
    tenant_id: str,
    unmatched_id: uuid.UUID,
    content_id: uuid.UUID,
    resolved_by: str,
) -> AnalyticsUnmatchedArticle:
    """把未匹配文章指派到内容：metrics["daily"] 逐日回写快照，并置 resolved_*。

    跨租户的未匹配行/内容一律按不存在处理（404），不泄露存在性。
    """
    row = (
        await session.execute(
            select(AnalyticsUnmatchedArticle).where(
                AnalyticsUnmatchedArticle.id == unmatched_id,
                AnalyticsUnmatchedArticle.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("not_found", "未匹配文章不存在", 404)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == content_id, Content.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)
    rows = []
    for iso, metrics in (row.metrics or {}).get("daily", {}).items():
        rows.append(
            {
                "content_id": content.id,
                "captured_at": date.fromisoformat(iso),
                "views": int(metrics.get("views", 0)),
                "likes": int(metrics.get("likes", 0)),
                "shares": int(metrics.get("shares", 0)),
                "saves": int(metrics.get("saves", 0)),
                "raw": {"source": "wechat_api", "assigned": True},
            }
        )
    await upsert_wechat_metrics(session, tenant_id, rows)
    row.resolved_content_id = content.id
    row.resolved_at = datetime.now(UTC)
    row.resolved_by = resolved_by
    await session.commit()
    return row
