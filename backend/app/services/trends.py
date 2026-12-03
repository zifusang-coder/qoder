import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.tenant import Tenant
from app.models.topic import TopicIdea, TrendItem, TrendSourceHealth, TrendWatch

logger = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TIMEOUT = httpx.Timeout(10.0)

ParserFunc = Callable[[dict], list["TrendRecord"]]


@dataclass(frozen=True)
class TrendRecord:
    platform: str
    external_id: str
    title: str
    url: str = ""
    heat: float | None = None
    rank: int | None = None


@dataclass(frozen=True)
class TrendSourceOutcome:
    """单来源一次抓取的结果（含失败，便于健康度统计）。"""

    platform: str
    records: list[TrendRecord]
    ok: bool
    error_code: str
    endpoint_index: int


def _heat(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _external_id(platform: str, raw: str) -> str:
    return f"{platform}:{raw}"[:128]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


WEIBO_URL_PREFIX = "https://s.weibo.com/weibo?q=%23"
WEIBO_URL_SUFFIX = "%23"
WEIBO_URL_MAX = 500  # TrendItem.url 列宽 String(500)


def _weibo_url(word: str) -> str:
    quoted = quote(word[:40])
    budget = WEIBO_URL_MAX - len(WEIBO_URL_PREFIX) - len(WEIBO_URL_SUFFIX)
    if len(quoted) > budget:
        quoted = quoted[:budget]
        # 截断可能落在 %XX 中间，回退到完整转义边界
        while quoted and "%" in quoted[-2:]:
            quoted = quoted[:-1]
    return f"{WEIBO_URL_PREFIX}{quoted}{WEIBO_URL_SUFFIX}"


def parse_weibo(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate((payload.get("data") or {}).get("realtime") or [], 1):
        word = str(item.get("word") or item.get("note") or "").strip()
        if not word:
            continue
        records.append(
            TrendRecord(
                platform="weibo",
                external_id=_external_id("weibo", word),
                title=word[:300],
                url=_weibo_url(word),
                heat=_heat(item.get("num")),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


def parse_weibo_mobile(payload: dict) -> list[TrendRecord]:
    """微博移动端容器接口：cards -> card_group，desc 即热搜词，scheme 即跳转链接。

    解析不到任何条目时返回空列表，用于触发候选端点回退。
    """
    records: list[TrendRecord] = []
    rank = 0
    for card in (payload.get("data") or {}).get("cards") or []:
        for item in card.get("card_group") or []:
            desc = str(item.get("desc") or "").strip()
            if not desc:
                continue
            rank += 1
            records.append(
                TrendRecord(
                    platform="weibo",
                    external_id=_external_id("weibo", desc),
                    title=desc[:300],
                    url=str(item.get("scheme") or card.get("scheme") or "")[:500],
                    heat=None,
                    rank=rank,
                )
            )
            if len(records) >= 100:
                return records
    return records


def parse_zhihu(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate(payload.get("data") or [], 1):
        target = item.get("target") or {}
        title = str(target.get("title") or "").strip()
        if not title:
            continue
        question_id = target.get("id")
        heat_text = str(item.get("detail_text") or "").split(" ")[0]
        records.append(
            TrendRecord(
                platform="zhihu",
                external_id=_external_id("zhihu", question_id or title),
                title=title[:300],
                url=(
                    f"https://www.zhihu.com/question/{question_id}"
                    if question_id
                    else ""
                ),
                heat=_heat(heat_text),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


def parse_toutiao(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate(payload.get("data") or [], 1):
        title = str(item.get("Title") or "").strip()
        if not title:
            continue
        records.append(
            TrendRecord(
                platform="toutiao",
                external_id=_external_id("toutiao", title),
                title=title[:300],
                url=str(item.get("Url") or "")[:500],
                heat=_heat(item.get("HotValue")),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


PARSERS = {"weibo": parse_weibo, "zhihu": parse_zhihu, "toutiao": parse_toutiao}


def parse_aggregator(payload: dict | list, source_name: str = "rsshub") -> list[TrendRecord]:
    """聚合源（如 RSSHub）条目归一化：顶层 list 或 {"items": [...]} 两种形态。

    每项 title 必填非空（缺失跳过）；id/url/hot/heat 可选。
    platform 记为 ``agg:{source_name}`` 以与官方三源的 external_id 前缀隔离。
    """
    items = payload if isinstance(payload, list) else payload.get("items") or []
    platform = f"agg:{source_name}"[:32]
    records: list[TrendRecord] = []
    for index, item in enumerate(items, 1):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        raw_id = item.get("id") or title
        raw_heat = item.get("hot")
        if raw_heat is None:
            raw_heat = item.get("heat")
        url = str(item.get("url") or "")[:500]
        if not url.startswith(("http://", "https://")):
            # 聚合源为不可信第三方数据，仅保留 http(s) 链接，防 javascript:/data: 注入
            url = ""
        records.append(
            TrendRecord(
                platform=platform,
                external_id=f"agg:{source_name}:{raw_id}"[:128],
                title=title[:300],
                url=url,
                heat=_heat(raw_heat),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records

# 每来源多端点候选：(url, parser)。候选顺序尝试；HTTP 200 且解析出非空记录才算该候选成功。
SOURCE_CANDIDATES: dict[str, list[tuple[str, ParserFunc]]] = {
    "weibo": [
        ("https://weibo.com/ajax/side/hotSearch", parse_weibo),
        (
            "https://m.weibo.cn/api/container/getIndex?containerid=106003type%3D25%26t%3D3%26filter_hot%3D1",
            parse_weibo_mobile,
        ),
    ],
    "zhihu": [
        ("https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50", parse_zhihu),
        ("https://api.zhihu.com/topstory/hot-list?limit=50", parse_zhihu),
    ],
    "toutiao": [
        ("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc", parse_toutiao)
    ],
}

SOURCE_HEADERS = {
    "weibo": {
        "User-Agent": USER_AGENT,
        "Referer": "https://weibo.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
    "zhihu": {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.zhihu.com/hot",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
    "toutiao": {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.toutiao.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
}

_SOURCE_COOKIES = {"weibo": "trends_weibo_cookie", "zhihu": "trends_zhihu_cookie"}


def _source_headers(platform: str) -> dict[str, str]:
    headers = dict(SOURCE_HEADERS[platform])
    cookie_field = _SOURCE_COOKIES.get(platform)
    if cookie_field:
        cookie = getattr(get_settings(), cookie_field, "").strip()
        if cookie:
            headers["Cookie"] = cookie
    return headers


def _error_code(exc: Exception) -> str:
    """只含异常类型名与 HTTP 状态码，绝不携带请求头/Cookie 内容。"""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPStatusError:{exc.response.status_code}"
    return type(exc).__name__


async def _fetch_one_source(
    client: httpx.AsyncClient,
    platform: str,
    *,
    now: datetime | None = None,
    retries: int = 2,
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> TrendSourceOutcome:
    """顺序尝试候选端点；每个候选最多重试 2 次（指数退避 0.5s、1s）。

    HTTP 200 且解析出非空记录即该来源成功；全部候选失败返回 ok=False 的 outcome。
    """
    del now  # 接口预留：健康度任务将按抓取时刻统计
    candidates = SOURCE_CANDIDATES[platform]
    headers = _source_headers(platform)
    error_code = "NoCandidates"
    endpoint_index = -1
    for endpoint_index, (url, parser) in enumerate(candidates):
        for attempt in range(retries + 1):
            try:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                records = parser(response.json())
            except Exception as exc:  # noqa: BLE001 - 任意网络/解析异常都归一化为 error_code，绝不外抛
                error_code = _error_code(exc)
                if attempt < retries:
                    await backoff(0.5 * (2**attempt))
                    continue
                break  # 重试耗尽，换下一个候选端点
            if records:
                return TrendSourceOutcome(platform, records, True, "", endpoint_index)
            error_code = "EmptyParse"
            break  # 200 但解析为空，换下一个候选端点
    logger.warning(
        "趋势源抓取失败 platform=%s endpoint_index=%d error_code=%s",
        platform,
        endpoint_index,
        error_code,
    )
    return TrendSourceOutcome(platform, [], False, error_code, endpoint_index)


async def _fetch_aggregator(
    client: httpx.AsyncClient,
    *,
    url: str,
    token: str = "",
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> TrendSourceOutcome:
    """抓取聚合源（单端点，无候选回退）：失败重试 ≤2 次，退避同官方源。"""
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    error_code = "EmptyParse"
    for attempt in range(3):
        try:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            records = parse_aggregator(response.json())
        except Exception as exc:  # noqa: BLE001 - 与官方源一致的异常归一化，绝不外抛
            error_code = _error_code(exc)
            if attempt < 2:
                await backoff(0.5 * (2**attempt))
                continue
            break  # 重试耗尽
        if records:
            return TrendSourceOutcome("aggregator", records, True, "", 0)
        error_code = "EmptyParse"
        break  # 200 但解析为空：单端点无回退
    logger.warning(
        "趋势源抓取失败 platform=aggregator endpoint_index=0 error_code=%s",
        error_code,
    )
    return TrendSourceOutcome("aggregator", [], False, error_code, 0)


async def fetch_all_sources(
    client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[TrendSourceOutcome]:
    """抓取全部来源，返回每来源一个 outcome（含失败来源，records=[]）。

    配置 ``trends_aggregator_url`` 后追加聚合源 "aggregator"（单端点、可选 Bearer token）。
    """
    owns = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT)
    try:
        outcomes = [
            await _fetch_one_source(client, platform, now=now, backoff=backoff)
            for platform in SOURCE_CANDIDATES
        ]
        settings = get_settings()
        if settings.trends_aggregator_url.strip():
            outcomes.append(
                await _fetch_aggregator(
                    client,
                    url=settings.trends_aggregator_url.strip(),
                    token=settings.trends_aggregator_token.strip(),
                    backoff=backoff,
                )
            )
        return outcomes
    finally:
        if owns:
            await client.aclose()


async def fetch_trends(
    client: httpx.AsyncClient | None = None,
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[TrendRecord]:
    """兼容层：拼接所有 ok 来源的记录；失败来源在 outcome 层可见，这里仅静默跳过。"""
    outcomes = await fetch_all_sources(client, backoff=backoff)
    records: list[TrendRecord] = []
    for outcome in outcomes:
        if outcome.ok:
            records.extend(outcome.records)
    return records


async def upsert_trends(
    session: AsyncSession, records: list[TrendRecord], now: datetime
) -> int:
    inserted = 0
    for record in records:
        existing = (
            await session.execute(
                select(TrendItem).where(
                    TrendItem.platform == record.platform,
                    TrendItem.external_id == record.external_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.title = record.title
            existing.url = record.url
            existing.heat = record.heat
            existing.rank = record.rank
            existing.fetched_at = now
            continue
        try:
            async with session.begin_nested():
                session.add(
                    TrendItem(
                        platform=record.platform,
                        external_id=record.external_id,
                        title=record.title,
                        url=record.url,
                        heat=record.heat,
                        rank=record.rank,
                        fetched_at=now,
                    )
                )
                await session.flush()
            inserted += 1
        except IntegrityError:
            # 并发刷新时另一执行者已插入同一热榜条目
            continue
    await session.commit()
    return inserted


async def match_watches(
    session: AsyncSession,
    *,
    now: datetime,
    window: timedelta = timedelta(hours=48),
    per_watch: int = 3,
) -> int:
    watches = (
        await session.execute(
            select(TrendWatch)
            .join(Tenant, Tenant.id == TrendWatch.tenant_id)
            .where(TrendWatch.enabled.is_(True), Tenant.status == "active")
        )
    ).scalars().all()
    created = 0
    for watch in watches:
        keyword = _escape_like(watch.keyword)
        statement = select(TrendItem).where(
            TrendItem.fetched_at >= now - window,
            TrendItem.title.ilike(f"%{keyword}%", escape="\\"),
        )
        if watch.platform:
            statement = statement.where(TrendItem.platform == watch.platform)
        if watch.min_heat:
            statement = statement.where(TrendItem.heat >= watch.min_heat)
        items = (
            await session.execute(
                statement.order_by(
                    TrendItem.fetched_at.desc(),
                    TrendItem.rank.asc(),
                    TrendItem.id.asc(),
                ).limit(100)
            )
        ).scalars().all()
        matched = 0
        for item in items:
            if matched >= per_watch:
                break
            exists = (
                await session.execute(
                    select(TopicIdea.id)
                    .where(
                        TopicIdea.tenant_id == watch.tenant_id,
                        TopicIdea.source_trend_id == item.id,
                        TopicIdea.watch_id == watch.id,
                    )
                    .limit(1)
                )
            ).first()
            if exists is not None:
                continue
            try:
                async with session.begin_nested():
                    session.add(
                        TopicIdea(
                            tenant_id=watch.tenant_id,
                            title=item.title,
                            status="suggested",
                            source_trend_id=item.id,
                            watch_id=watch.id,
                        )
                    )
                    await session.flush()
                created += 1
                matched += 1
            except IntegrityError:
                # 并发匹配时另一执行者已插入同一条选题
                continue
    await session.commit()
    return created


async def update_source_health(
    session: AsyncSession,
    platform: str,
    *,
    ok: bool,
    error_code: str,
    now: datetime,
) -> None:
    """按 platform upsert 一行来源健康度。

    成功：``consecutive_failures`` 清零、``last_status="ok"``、
    ``last_success_at=now``；若此前有过失败则同时记 ``recovered_at=now``。
    失败：失败计数 +1、``last_status="failed"``、记录 ``error_code``。
    调用方负责提交事务（``sync_trends`` 在抓取后统一 commit）。
    """
    row = (
        await session.execute(
            select(TrendSourceHealth).where(TrendSourceHealth.platform == platform)
        )
    ).scalar_one_or_none()
    if row is None:
        row = TrendSourceHealth(
            platform=platform,
            consecutive_failures=0,
            last_status="ok",
            last_error_code="",
        )
        session.add(row)
    if ok:
        had_failures = row.consecutive_failures > 0
        row.consecutive_failures = 0
        row.last_status = "ok"
        row.last_success_at = now
        row.last_error_code = ""
        if had_failures:
            row.recovered_at = now
    else:
        row.consecutive_failures += 1
        row.last_status = "failed"
        row.last_error_code = error_code[:64]


async def sync_trends(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict:
    current = now or datetime.now(UTC)
    outcomes = await fetch_all_sources(now=current, backoff=backoff)
    records: list[TrendRecord] = []
    sources: dict[str, bool] = {}
    for outcome in outcomes:
        sources[outcome.platform] = outcome.ok
        if outcome.ok:
            records.extend(outcome.records)
        await update_source_health(
            session,
            outcome.platform,
            ok=outcome.ok,
            error_code=outcome.error_code,
            now=current,
        )
    # 健康度写入与后续落库共用这一条事务链路，先提交保证观测数据不丢
    await session.commit()
    inserted = await upsert_trends(session, records, current)
    matched = await match_watches(session, now=current)
    return {
        "fetched": len(records),
        "inserted": inserted,
        "matched": matched,
        "sources": sources,
    }