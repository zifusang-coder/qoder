import re
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import respx
from sqlalchemy import select

from app import worker
from app.models.topic import TopicIdea, TrendItem, TrendSourceHealth, TrendWatch
from app.services import trends as trends_module
from app.services.trends import (
    TrendRecord,
    fetch_all_sources,
    fetch_trends,
    match_watches,
    parse_aggregator,
    parse_weibo,
    parse_zhihu,
    sync_trends,
    update_source_health,
    upsert_trends,
)

WEIBO = "https://weibo.com/ajax/side/hotSearch"
WEIBO_MOBILE = (
    "https://m.weibo.cn/api/container/getIndex"
    "?containerid=106003type%3D25%26t%3D3%26filter_hot%3D1"
)
ZHIHU = "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50"
ZHIHU_FALLBACK = "https://api.zhihu.com/topstory/hot-list?limit=50"
TOUTIAO = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"
AGGREGATOR = "https://agg.example.com/hot/items"

WEIBO_MOBILE_PAYLOAD = {
    "data": {"cards": [{"card_group": [{"desc": "热搜词", "scheme": "https://m.weibo.cn/1"}]}]}
}

NOW = datetime.now(UTC)


async def _no_sleep(_seconds: float) -> None:
    pass


def _fake_settings(**overrides) -> SimpleNamespace:
    base: dict[str, str] = {
        "trends_weibo_cookie": "",
        "trends_zhihu_cookie": "",
        "trends_aggregator_url": "",
        "trends_aggregator_token": "",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@respx.mock
async def test_fetch_all_sources_falls_back_to_second_candidate():
    # 主端点 403，备用移动端点成功：来源整体 ok，endpoint_index==1
    respx.get(WEIBO).mock(return_value=httpx.Response(403))
    respx.get(url__startswith="https://m.weibo.cn/").mock(
        return_value=httpx.Response(200, json=WEIBO_MOBILE_PAYLOAD)
    )
    respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200, json={"data": [{"target": {"id": 42, "title": "知乎热榜"}, "detail_text": "1"}]}
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200, json={"data": [{"Title": "头条热榜", "Url": "https://t/1", "HotValue": "9"}]},
        )
    )

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    weibo = next(o for o in outcomes if o.platform == "weibo")
    assert weibo.ok
    assert weibo.endpoint_index == 1
    assert weibo.records
    assert weibo.records[0].title == "热搜词"
    assert {o.platform for o in outcomes} == {"weibo", "zhihu", "toutiao"}


@respx.mock
async def test_fetch_all_sources_reports_failure_without_raising():
    # 全部端点 403：每来源 ok=False、error_code 含状态码，互不影响
    respx.get(url__regex=r"weibo|zhihu|toutiao|m\.weibo").mock(
        return_value=httpx.Response(403)
    )

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    assert all((not o.ok) for o in outcomes)
    assert all(not o.records for o in outcomes)
    assert "403" in outcomes[0].error_code
    for outcome in outcomes:
        assert "HTTPStatusError" in outcome.error_code


@respx.mock
async def test_weibo_cookie_sent_when_configured(monkeypatch):
    # 配置 trends_weibo_cookie 后微博请求带 Cookie；知乎未配置则不带
    monkeypatch.setattr(
        trends_module, "get_settings", lambda: _fake_settings(trends_weibo_cookie="SUB=weibo-session")
    )
    weibo_route = respx.get(WEIBO).mock(
        return_value=httpx.Response(
            200, json={"data": {"realtime": [{"word": "微博热榜", "num": 100}]}}
        )
    )
    zhihu_route = respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200, json={"data": [{"target": {"id": 42, "title": "知乎热榜"}, "detail_text": "1"}]}
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200, json={"data": [{"Title": "头条热榜", "Url": "https://t/1", "HotValue": "9"}]},
        )
    )

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    assert all(o.ok for o in outcomes)
    weibo_request = weibo_route.calls.last.request
    assert weibo_request.headers["Cookie"] == "SUB=weibo-session"
    assert weibo_request.headers["Referer"] == "https://weibo.com/"
    assert "Cookie" not in zhihu_route.calls.last.request.headers


@respx.mock
async def test_fetch_all_sources_survives_completely_unmocked_network():
    # 网络层异常（如连接失败）也不会抛出，error_code 只含异常类型名
    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    assert all((not o.ok) for o in outcomes)
    assert all(o.error_code for o in outcomes)


@respx.mock
async def test_fetch_trends_falls_back_to_mobile_endpoint():
    # fetch_trends 兼容层：主端点 403 时仍能拿到移动端解析出的记录
    respx.get(url__regex=r"weibo\.com/ajax").mock(return_value=httpx.Response(403))
    respx.get(url__startswith="https://m.weibo.cn/").mock(
        return_value=httpx.Response(200, json=WEIBO_MOBILE_PAYLOAD)
    )

    records = await fetch_trends(backoff=_no_sleep)

    assert [(r.platform, r.title) for r in records] == [("weibo", "热搜词")]


def test_parse_weibo_mobile_uses_desc_and_scheme():
    records = trends_module.parse_weibo_mobile(WEIBO_MOBILE_PAYLOAD)

    assert len(records) == 1
    record = records[0]
    assert record.platform == "weibo"
    assert record.title == "热搜词"
    assert record.url == "https://m.weibo.cn/1"
    assert record.heat is None
    assert record.rank == 1


def test_parse_weibo_mobile_empty_payload_returns_empty_list():
    assert trends_module.parse_weibo_mobile({"data": {"cards": []}}) == []
    assert trends_module.parse_weibo_mobile({}) == []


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

    records = await fetch_trends(backoff=_no_sleep)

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


async def _health_row(db_session, platform):
    return (
        await db_session.execute(
            select(TrendSourceHealth).where(TrendSourceHealth.platform == platform)
        )
    ).scalar_one()


async def test_update_source_health_success_resets_and_marks_recovery(db_session):
    # 先失败一次，再成功：consecutive_failures 清零、recovered_at 记录恢复时刻
    t0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    t1 = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    await update_source_health(
        db_session, "weibo", ok=False, error_code="HTTPStatusError:403", now=t0
    )
    await db_session.commit()

    await update_source_health(
        db_session, "weibo", ok=True, error_code="", now=t1
    )
    await db_session.commit()

    row = await _health_row(db_session, "weibo")
    assert row.consecutive_failures == 0
    assert row.last_status == "ok"
    assert row.last_success_at == t1
    assert row.recovered_at == t1


async def test_update_source_health_success_without_failures_skips_recovery(db_session):
    # 从未失败过的来源成功：不写 recovered_at
    now = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    await update_source_health(db_session, "zhihu", ok=True, error_code="", now=now)
    await db_session.commit()

    row = await _health_row(db_session, "zhihu")
    assert row.consecutive_failures == 0
    assert row.last_status == "ok"
    assert row.last_success_at == now
    assert row.recovered_at is None


async def test_update_source_health_failure_accumulates(db_session):
    # 连续失败累加并记录 error_code；跨成功清零后再失败重新从 1 计
    t0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=20)
    t2 = t1 + timedelta(minutes=20)
    await update_source_health(
        db_session, "toutiao", ok=False, error_code="HTTPStatusError:403", now=t0
    )
    await update_source_health(
        db_session, "toutiao", ok=False, error_code="ConnectError", now=t1
    )
    await db_session.commit()

    row = await _health_row(db_session, "toutiao")
    assert row.consecutive_failures == 2
    assert row.last_status == "failed"
    assert row.last_error_code == "ConnectError"
    assert row.last_success_at is None

    await update_source_health(
        db_session, "toutiao", ok=True, error_code="", now=t2
    )
    await update_source_health(
        db_session, "toutiao", ok=False, error_code="EmptyParse", now=t2
    )
    await db_session.commit()

    row = await _health_row(db_session, "toutiao")
    assert row.consecutive_failures == 1
    assert row.last_error_code == "EmptyParse"


@respx.mock
async def test_sync_trends_all_403_writes_failed_health(db_session):
    # respx 全 403：三来源各写一行 failed 健康度（failures=1、error_code 含 403）
    respx.get(url__regex=r"weibo|zhihu|toutiao|m\.weibo").mock(
        return_value=httpx.Response(403)
    )

    result = await sync_trends(db_session, now=NOW, backoff=_no_sleep)

    assert result["fetched"] == 0
    assert result["inserted"] == 0
    assert result["matched"] == 0
    assert result["sources"] == {"weibo": False, "zhihu": False, "toutiao": False}

    rows = (await db_session.execute(select(TrendSourceHealth))).scalars().all()
    assert len(rows) == 3
    assert {row.platform for row in rows} == {"weibo", "zhihu", "toutiao"}
    for row in rows:
        assert row.consecutive_failures == 1
        assert row.last_status == "failed"
        assert "403" in row.last_error_code


@respx.mock
async def test_sync_trends_normal_path_writes_ok_health(db_session):
    # 正常路径：三来源 ok 行、last_success_at 有值；返回 dict 保留旧键
    respx.get(WEIBO).mock(
        return_value=httpx.Response(
            200, json={"data": {"realtime": [{"word": "微博热榜", "num": 100}]}}
        )
    )
    respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200, json={"data": [{"target": {"id": 42, "title": "知乎热榜"}, "detail_text": "1"}]},
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200, json={"data": [{"Title": "头条热榜", "Url": "https://t/1", "HotValue": "9"}]},
        )
    )

    result = await sync_trends(db_session, now=NOW, backoff=_no_sleep)

    assert result["sources"] == {"weibo": True, "zhihu": True, "toutiao": True}
    assert set(result) == {"fetched", "inserted", "matched", "sources"}
    assert result["fetched"] == 3
    assert result["inserted"] == 3

    rows = (await db_session.execute(select(TrendSourceHealth))).scalars().all()
    assert len(rows) == 3
    for row in rows:
        assert row.consecutive_failures == 0
        assert row.last_status == "ok"
        assert row.last_success_at is not None


# ---------- 可选聚合源（Task 5） ----------


def test_parse_aggregator_accepts_top_level_list_and_items_wrapper():
    # 两种形态：顶层 list 与 {"items": [...]}，归一化结果一致
    items = [{"id": "a1", "title": "聚合标题", "url": "https://agg/1", "hot": 12}]
    for payload in (items, {"items": items}):
        records = parse_aggregator(payload)
        assert len(records) == 1
        assert records[0].platform == "agg:rsshub"
        assert records[0].external_id == "agg:rsshub:a1"
        assert records[0].title == "聚合标题"
        assert records[0].url == "https://agg/1"
        assert records[0].heat == 12.0


def test_parse_aggregator_uses_heat_when_hot_missing_and_title_as_id():
    # 无 hot 时取 heat；无 id 时退回 title 作 external_id 尾段
    records = parse_aggregator({"items": [{"title": "聚合兜底", "heat": 3}]})

    assert records[0].heat == 3.0
    assert records[0].external_id == "agg:rsshub:聚合兜底"


def test_parse_aggregator_drops_non_http_urls():
    # 聚合源为不可信第三方数据：仅保留 http(s) 链接，javascript:/data: 等清空
    records = parse_aggregator(
        {
            "items": [
                {"title": "脚本注入", "url": "javascript:alert(1)"},
                {"title": "数据注入", "url": "data:text/html,<script>alert(2)</script>"},
                {"title": "无前缀", "url": "example.com/a"},
                {"title": "正常链接", "url": "https://agg/ok"},
                {"title": "HTTP 也放行", "url": "http://agg/plain"},
            ]
        }
    )

    assert [r.url for r in records] == ["", "", "", "https://agg/ok", "http://agg/plain"]


def test_parse_aggregator_skips_items_without_title():
    records = parse_aggregator({"items": [{"id": "1"}, {"title": "  "}, {"title": "ok"}]})

    assert [r.title for r in records] == ["ok"]


def test_parse_aggregator_truncates_overlong_fields():
    source_name = "s" * 60
    records = parse_aggregator(
        {"items": [{"id": "i" * 200, "title": "t" * 400, "url": "https://" + "u" * 600}]},
        source_name,
    )

    assert len(records) == 1
    assert records[0].platform == f"agg:{source_name}"[:32]
    assert len(records[0].platform) <= 32
    assert len(records[0].external_id) <= 128
    assert records[0].external_id.startswith("agg:s")
    assert len(records[0].title) == 300
    assert len(records[0].url) == 500


@respx.mock
async def test_fetch_all_sources_without_aggregator_url_omits_source(monkeypatch):
    # 未配置 trends_aggregator_url：outcomes 不含 aggregator
    monkeypatch.setattr(trends_module, "get_settings", lambda: _fake_settings())
    respx.get(url__regex=r"weibo|zhihu|toutiao").mock(return_value=httpx.Response(403))

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    assert {o.platform for o in outcomes} == {"weibo", "zhihu", "toutiao"}


@respx.mock
async def test_fetch_all_sources_with_aggregator_fetches_with_token(monkeypatch):
    # 配置后追加 aggregator outcome；token 以 Bearer 头透传；记录平台为 agg:rsshub
    monkeypatch.setattr(
        trends_module,
        "get_settings",
        lambda: _fake_settings(
            trends_aggregator_url=AGGREGATOR, trends_aggregator_token="tok-1"
        ),
    )
    agg_route = respx.get(AGGREGATOR).mock(
        return_value=httpx.Response(200, json={"items": [{"id": "a9", "title": "聚合热", "hot": 5}]})
    )
    respx.get(url__regex=r"weibo|zhihu|toutiao").mock(return_value=httpx.Response(403))

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    agg = next(o for o in outcomes if o.platform == "aggregator")
    assert agg.ok
    assert agg.endpoint_index == 0
    assert [(r.platform, r.external_id) for r in agg.records] == [("agg:rsshub", "agg:rsshub:a9")]
    request = agg_route.calls.last.request
    assert request.headers["Authorization"] == "Bearer tok-1"


@respx.mock
async def test_fetch_all_sources_with_aggregator_403_fails_gracefully(monkeypatch):
    # 聚合端点 403：aggregator outcome ok=False，error_code 只含状态码
    monkeypatch.setattr(
        trends_module, "get_settings", lambda: _fake_settings(trends_aggregator_url=AGGREGATOR)
    )
    respx.get(url__regex=r"weibo|zhihu|toutiao|agg\.example").mock(
        return_value=httpx.Response(403)
    )

    outcomes = await fetch_all_sources(None, now=NOW, backoff=_no_sleep)

    agg = next(o for o in outcomes if o.platform == "aggregator")
    assert not agg.ok
    assert agg.records == []
    assert "403" in agg.error_code


@respx.mock
async def test_sync_trends_with_aggregator_persists_records_and_health(
    db_session, monkeypatch
):
    # 配置后 sync_trends 落库 agg:rsshub 记录，健康度按 platform=aggregator 写一行 ok
    monkeypatch.setattr(
        trends_module, "get_settings", lambda: _fake_settings(trends_aggregator_url=AGGREGATOR)
    )
    respx.get(WEIBO).mock(
        return_value=httpx.Response(200, json={"data": {"realtime": [{"word": "微博热榜", "num": 100}]}})
    )
    respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200, json={"data": [{"target": {"id": 42, "title": "知乎热榜"}, "detail_text": "1"}]}
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200, json={"data": [{"Title": "头条热榜", "Url": "https://t/1", "HotValue": "9"}]}
        )
    )
    respx.get(AGGREGATOR).mock(
        return_value=httpx.Response(200, json={"items": [{"id": "a9", "title": "聚合热", "hot": 5}]})
    )

    result = await sync_trends(db_session, now=NOW, backoff=_no_sleep)

    assert result["sources"] == {
        "weibo": True,
        "zhihu": True,
        "toutiao": True,
        "aggregator": True,
    }
    item = (
        await db_session.execute(select(TrendItem).where(TrendItem.platform == "agg:rsshub"))
    ).scalars().one()
    assert item.title == "聚合热"
    row = await _health_row(db_session, "aggregator")
    assert row.last_status == "ok"
    assert row.consecutive_failures == 0


@respx.mock
async def test_sync_trends_with_aggregator_403_writes_failed_health(db_session, monkeypatch):
    # 聚合端点 403：健康度行 platform=aggregator 记 failed
    monkeypatch.setattr(
        trends_module, "get_settings", lambda: _fake_settings(trends_aggregator_url=AGGREGATOR)
    )
    respx.get(url__regex=r"weibo|zhihu|toutiao|agg\.example").mock(
        return_value=httpx.Response(403)
    )

    await sync_trends(db_session, now=NOW, backoff=_no_sleep)

    row = await _health_row(db_session, "aggregator")
    assert row.consecutive_failures == 1
    assert row.last_status == "failed"
    assert "403" in row.last_error_code