import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant import Tenant
from app.models.topic import TopicIdea, TrendItem, TrendWatch

logger = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; newmedia-trend/0.1)"
TIMEOUT = httpx.Timeout(10.0)
SOURCES = {
    "weibo": "https://weibo.com/ajax/side/hotSearch",
    "zhihu": "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50",
    "toutiao": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
}


@dataclass(frozen=True)
class TrendRecord:
    platform: str
    external_id: str
    title: str
    url: str = ""
    heat: float | None = None
    rank: int | None = None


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


async def fetch_trends(client: httpx.AsyncClient | None = None) -> list[TrendRecord]:
    owns = client is None
    client = client or httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT
    )
    records: list[TrendRecord] = []
    try:
        for platform, url in SOURCES.items():
            try:
                response = await client.get(url)
                response.raise_for_status()
                records.extend(PARSERS[platform](response.json()))
            except Exception:  # 单源失败不阻断其他源
                logger.warning("趋势源抓取失败 platform=%s", platform, exc_info=True)
    finally:
        if owns:
            await client.aclose()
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


async def sync_trends(
    session: AsyncSession, *, now: datetime | None = None
) -> dict[str, int]:
    current = now or datetime.now(UTC)
    records = await fetch_trends()
    inserted = await upsert_trends(session, records, current)
    matched = await match_watches(session, now=current)
    return {"fetched": len(records), "inserted": inserted, "matched": matched}