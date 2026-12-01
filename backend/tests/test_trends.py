import re
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import respx
from sqlalchemy import select

from app import worker
from app.models.topic import TopicIdea, TrendItem, TrendWatch
from app.services.trends import (
    TrendRecord,
    fetch_trends,
    match_watches,
    parse_weibo,
    parse_zhihu,
    upsert_trends,
)

WEIBO = "https://weibo.com/ajax/side/hotSearch"
ZHIHU = "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50"
TOUTIAO = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"


@respx.mock
async def test_fetch_trends_parses_three_sources():
    respx.get(WEIBO).mock(
        return_value=httpx.Response(
            200, json={"data": {"realtime": [{"word": "AI 写作", "num": 12345}]}}
        )
    )
    respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "target": {"id": 42, "title": "如何评价 AI 写作？"},
                        "detail_text": "100 万热度",
                    }
                ]
            },
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"Title": "头条热榜", "Url": "https://toutiao.com/a/1", "HotValue": "9000"}]},
        )
    )

    records = await fetch_trends()

    assert {r.platform for r in records} == {"weibo", "zhihu", "toutiao"}
    assert all(r.title for r in records)
    weibo = next(r for r in records if r.platform == "weibo")
    assert weibo.external_id == "weibo:AI 写作"
    zhihu = next(r for r in records if r.platform == "zhihu")
    assert zhihu.url == "https://www.zhihu.com/question/42"


@respx.mock
async def test_fetch_trends_survives_one_broken_source():
    respx.get(WEIBO).mock(
        return_value=httpx.Response(
            200, json={"data": {"realtime": [{"word": "微博热榜", "num": 100}]}}
        )
    )
    respx.get(ZHIHU).mock(return_value=httpx.Response(500))
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200, json={"data": [{"Title": "头条热榜", "Url": "https://t/1", "HotValue": "9000"}]}
        )
    )

    records = await fetch_trends()

    assert [(r.platform, r.title) for r in records] == [
        ("weibo", "微博热榜"),
        ("toutiao", "头条热榜"),
    ]


def test_zhihu_external_id_truncated_to_column_length():
    title = "长" * 400
    records = parse_zhihu(
        {"data": [{"target": {"title": title}, "detail_text": "10 万热度"}]}
    )

    assert len(records) == 1
    assert records[0].external_id == f"zhihu:{title}"[:128]
    assert len(records[0].external_id) <= 128


def test_weibo_url_truncated_to_column_length():
    word = "超" * 300
    records = parse_weibo({"data": {"realtime": [{"word": word, "num": 100}]}})

    assert len(records) == 1
    assert records[0].url.startswith("https://s.weibo.com/weibo?q=%23")
    assert len(records[0].url) <= 500


def test_weibo_url_truncation_keeps_whole_percent_escapes():
    # emoji 每个占 12 个转义字符，40 个会超过列宽预算，必须整段截断
    word = "😀" * 40
    records = parse_weibo({"data": {"realtime": [{"word": word, "num": 100}]}})

    url = records[0].url
    body = url.removeprefix("https://s.weibo.com/weibo?q=%23").removesuffix("%23")
    assert len(url) <= 500
    assert url.endswith("%23")
    assert not re.search(r"%(?:[0-9A-Fa-f])?$", body)


async def test_upsert_accepts_long_weibo_word(db_session):
    # SQLite 不校验 varchar 长度，这里显式断言落库后的 url 不超过列宽
    now = datetime.now(UTC)
    records = parse_weibo({"data": {"realtime": [{"word": "超" * 300, "num": 100}]}})

    assert await upsert_trends(db_session, records, now) == 1
    row = (await db_session.execute(select(TrendItem))).scalars().one()
    assert len(row.url) <= 500


async def test_upsert_is_idempotent(db_session):
    now = datetime.now(UTC)
    records = [TrendRecord("weibo", "weibo:1", "标题", "https://x", 100.0, 1)]
    assert await upsert_trends(db_session, records, now) == 1
    assert await upsert_trends(db_session, records, now) == 0
    count = (await db_session.execute(select(TrendItem))).scalars().all()
    assert len(count) == 1


async def test_upsert_refreshes_existing_row(db_session):
    now = datetime.now(UTC)
    later = now + timedelta(minutes=5)
    assert (
        await upsert_trends(
            db_session,
            [TrendRecord("weibo", "weibo:r", "旧标题", "https://a", 10.0, 5)],
            now,
        )
        == 1
    )

    assert (
        await upsert_trends(
            db_session,
            [TrendRecord("weibo", "weibo:r", "新标题", "https://b", 99.0, 2)],
            later,
        )
        == 0
    )

    rows = (await db_session.execute(select(TrendItem))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert row.title == "新标题"
    assert row.url == "https://b"
    assert row.heat == 99.0
    assert row.rank == 2
    assert row.fetched_at == later


async def test_match_watches_creates_idea_once(db_session, tenant_factory):
    tenant = await tenant_factory()
    now = datetime.now(UTC)
    await upsert_trends(
        db_session,
        [TrendRecord("weibo", "weibo:ai", "AI 写作新工具", "", 500.0, 1)],
        now,
    )
    watch = TrendWatch(tenant_id=tenant.id, keyword="AI", platform="", min_heat=0)
    db_session.add(watch)
    await db_session.commit()

    assert await match_watches(db_session, now=now) == 1
    assert await match_watches(db_session, now=now) == 0
    ideas = (
        await db_session.execute(
            select(TopicIdea).where(TopicIdea.tenant_id == tenant.id)
        )
    ).scalars().all()
    assert [idea.title for idea in ideas] == ["AI 写作新工具"]
    assert ideas[0].status == "suggested"


async def test_match_watches_skips_stale_items(db_session, tenant_factory):
    tenant = await tenant_factory()
    now = datetime.now(UTC)
    await upsert_trends(
        db_session,
        [TrendRecord("weibo", "weibo:old", "AI 旧闻", "", 1.0, 1)],
        now - timedelta(hours=72),
    )
    db_session.add(TrendWatch(tenant_id=tenant.id, keyword="AI", platform="", min_heat=0))
    await db_session.commit()
    assert await match_watches(db_session, now=now) == 0


class _MissingRow:
    def first(self):
        return None


class _BlindPrecheck:
    """包装会话：把选题存在性预检伪装成未命中，模拟并发写入窗口。"""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def execute(self, statement, *args, **kwargs):
        if "topic_ideas.id" in str(statement):
            return _MissingRow()
        return await self._session.execute(statement, *args, **kwargs)


async def test_match_watches_skips_concurrent_duplicate(db_session, tenant_factory):
    tenant = await tenant_factory()
    now = datetime.now(UTC)
    await upsert_trends(
        db_session,
        [TrendRecord("weibo", "weibo:dup", "AI 并发选题", "", 500.0, 1)],
        now,
    )
    first = TrendWatch(tenant_id=tenant.id, keyword="AI", platform="", min_heat=0)
    second = TrendWatch(tenant_id=tenant.id, keyword="AI", platform="weibo", min_heat=0)
    db_session.add_all([first, second])
    await db_session.commit()
    item = (await db_session.execute(select(TrendItem))).scalars().one()
    # 模拟另一执行者已为 first 建好选题，而本次预检未看到
    db_session.add(
        TopicIdea(
            tenant_id=tenant.id,
            title=item.title,
            source_trend_id=item.id,
            watch_id=first.id,
        )
    )
    await db_session.commit()

    assert await match_watches(_BlindPrecheck(db_session), now=now) == 1

    ideas = (await db_session.execute(select(TopicIdea))).scalars().all()
    assert len(ideas) == 2
    assert {idea.watch_id for idea in ideas} == {first.id, second.id}


def test_trend_cron_registered():
    job_ids = {
        getattr(job, "job_id", None) for job in worker.WorkerSettings.cron_jobs
    }
    assert "trend-refresh" in job_ids


async def test_refresh_trends_job_swallows_errors(monkeypatch, db_session):
    async def boom(*_args, **_kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(worker, "sync_trends", boom)
    ctx = nullcontext(db_session)
    assert await worker.refresh_trends_job(session_factory=lambda: ctx) is None