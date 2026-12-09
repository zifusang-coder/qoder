import json
import uuid
from datetime import UTC, date, datetime

import httpx
import pytest
import respx
from httpx import Response
from sqlalchemy import select

from app.deps import get_current_user
from app.main import app
from app.models.analytics import AnalyticsSnapshot, AnalyticsUnmatchedArticle
from app.models.audit import AuditLog
from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, Project
from app.models.publish import PlatformAccount
from app.models.user import User
from app.security import encrypt_secret
from app.services.wechat_metrics import (
    WECHAT_METRIC_MAP,
    WechatMetricsError,
    fetch_article_summary,
    fetch_article_total,
    map_wechat_error,
    refresh_account_metrics,
    stable_access_token,
    upsert_wechat_metrics,
)

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
SUMMARY_URL = "https://api.weixin.qq.com/datacube/getarticlesummary"
TOTAL_URL = "https://api.weixin.qq.com/datacube/getarticletotal"


async def _seed_content_id(db_session) -> uuid.UUID:
    # 快照外键指向 contents.id，先落一条真实内容行
    project = Project(title="数据回收项目")
    db_session.add(project)
    await db_session.flush()
    content_id = uuid.uuid4()
    db_session.add(
        Content(id=content_id, project_id=project.id, platform="wechat")
    )
    await db_session.commit()
    return content_id


def test_metric_map_locked():
    assert WECHAT_METRIC_MAP == {
        "int_page_read_user": "views",
        "like_user": "likes",
        "share_user": "shares",
        "add_to_fav_user": "saves",
    }


@respx.mock
async def test_stable_token_and_summary_fetch():
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "msgid": "10000",
                        "title": "储能行业十五五",
                        "int_page_read_user": 8,
                        "like_user": 2,
                        "share_user": 1,
                        "add_to_fav_user": 3,
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient() as client:
        token = await stable_access_token(client, {"app_id": "a", "app_secret": "s"})
        assert token == "T0"
        rows = await fetch_article_summary(client, token, "2026-11-25", "2026-11-25")
    assert rows[0]["title"] == "储能行业十五五"
    assert rows[0]["int_page_read_user"] == 8


@respx.mock
async def test_fetch_total_denied_code_raised():
    respx.get(TOTAL_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api unauthorized"})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception) as exc_info:
            await fetch_article_total(client, "T0", "2026-11-25", "2026-11-25")
    assert "48001" in str(exc_info.value)
    assert "T0" not in str(exc_info.value)


async def test_upsert_merges_fields_and_preserves_comments(db_session):
    content_id = await _seed_content_id(db_session)
    db_session.add(
        AnalyticsSnapshot(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content_id,
            platform="wechat",
            captured_at=date(2026, 11, 25),
            views=1,
            likes=1,
            comments=7,
            shares=1,
            saves=1,
            followers_delta=9,
        )
    )
    await db_session.commit()

    upserted = await upsert_wechat_metrics(
        db_session,
        DEFAULT_TENANT_ID,
        [
            {
                "content_id": content_id,
                "captured_at": date(2026, 11, 25),
                "views": 10,
                "likes": 4,
                "shares": 2,
                "saves": 5,
                "raw": {"source": "wechat_api", "msgid": "10000"},
            }
        ],
    )
    assert upserted == 1
    row = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().first()
    assert (row.views, row.likes, row.shares, row.saves) == (10, 4, 2, 5)
    assert row.comments == 7  # 已存在行保留
    assert row.followers_delta == 9  # 已存在行保留
    assert row.raw == {"source": "wechat_api", "msgid": "10000"}


async def test_upsert_inserts_zero_for_missing_fields(db_session):
    content_id = await _seed_content_id(db_session)
    await upsert_wechat_metrics(
        db_session,
        DEFAULT_TENANT_ID,
        [
            {
                "content_id": content_id,
                "captured_at": date(2026, 11, 26),
                "views": 3,
                "likes": 0,
                "shares": 0,
                "saves": 0,
                "raw": {"source": "wechat_api"},
            }
        ],
    )
    row = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().first()
    assert row.comments == 0  # 新行写 0
    assert row.followers_delta == 0
    assert row.platform == "wechat"


async def _seed_content(db_session, title: str, platform: str = "wechat"):
    # 标题匹配依赖真实 contents 行（db_session 强制 sqlite 外键）
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="数据回收项目")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform=platform,
        title=title,
    )
    db_session.add(content)
    await db_session.commit()
    return content


def _account(db_session, *, meta=None):
    from app.models.publish import PlatformAccount

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="主号",
        credential_enc=encrypt_secret(
            json.dumps({"app_id": "a", "app_secret": "s"})
        ),
        status="active",
        meta=meta if meta is not None else {},
    )
    db_session.add(account)
    return account


@respx.mock
async def test_refresh_matches_unique_title(db_session):
    content = await _seed_content(db_session, "储能行业十五五")
    account = _account(db_session)
    await db_session.commit()

    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "msgid": "10000",
                        "title": " 储能行业十五五 ",
                        "int_page_read_user": 8,
                        "like_user": 2,
                        "share_user": 1,
                        "add_to_fav_user": 3,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))
    now = datetime(2026, 11, 26, tzinfo=UTC)
    result = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert result["matched"] == 1
    snapshot = (await db_session.execute(select(AnalyticsSnapshot))).scalars().one()
    assert snapshot.content_id == content.id
    assert snapshot.captured_at == date(2026, 11, 25)
    assert snapshot.views == 8


@respx.mock
async def test_refresh_unmatched_and_dedup(db_session):
    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "title": "不存在的文章",
                        "int_page_read_user": 5,
                        "like_user": 0,
                        "share_user": 0,
                        "add_to_fav_user": 0,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "msgid": "10000",
                        "title": "不存在的文章",
                        "details": [  # 真实 getarticletotal：累计值嵌套在 details[]
                            {
                                "stat_date": "2026-11-24",
                                "int_page_read_user": 11,
                                "like_user": 1,
                                "share_user": 1,
                                "add_to_fav_user": 1,
                            },
                            {
                                "stat_date": "2026-11-25",
                                "int_page_read_user": 99,
                                "like_user": 2,
                                "share_user": 3,
                                "add_to_fav_user": 4,
                            },
                        ],
                    }
                ]
            },
        )
    )
    now = datetime(2026, 11, 26, tzinfo=UTC)
    first = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert first["unmatched"] == 1
    second = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert second["unmatched"] == 1  # 唯一约束去重，不产生重复行
    rows = (await db_session.execute(select(AnalyticsUnmatchedArticle))).scalars().all()
    assert len(rows) == 1
    assert rows[0].metrics["daily"]["2026-11-25"]["views"] == 5
    # 取最晚 stat_date 的累计口径
    assert rows[0].metrics["totals"] == {
        "int_page_read_user": 99,
        "like_user": 2,
        "share_user": 3,
        "add_to_fav_user": 4,
    }


@respx.mock
async def test_refresh_totals_without_details_is_empty(db_session):
    # details 缺失的 getarticletotal 行：totals 留空，不算错误
    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "title": "无累计文章",
                        "int_page_read_user": 5,
                        "like_user": 0,
                        "share_user": 0,
                        "add_to_fav_user": 0,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(
        return_value=Response(
            200,
            json={"list": [{"ref_date": "2026-11-25", "title": "无累计文章"}]},
        )
    )
    await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 26, tzinfo=UTC), days=1
    )
    rows = (await db_session.execute(select(AnalyticsUnmatchedArticle))).scalars().all()
    assert len(rows) == 1
    assert rows[0].metrics["totals"] == {}


@respx.mock
async def test_refresh_unmatched_preserves_daily_history(db_session):
    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    calls = {"2026-11-26": 0}

    def summary(request):
        begin = request.url.params["begin_date"]
        if begin == "2026-11-26":
            calls[begin] += 1
            views = 7 if calls[begin] == 1 else 9  # 第二次运行同日取到新值
            return Response(
                200,
                json={
                    "list": [
                        {
                            "ref_date": begin,
                            "title": "不存在的文章",
                            "int_page_read_user": views,
                            "like_user": 0,
                            "share_user": 0,
                            "add_to_fav_user": 0,
                        }
                    ]
                },
            )
        if begin == "2026-11-25":
            return Response(
                200,
                json={
                    "list": [
                        {
                            "ref_date": begin,
                            "title": "不存在的文章",
                            "int_page_read_user": 5,
                            "like_user": 0,
                            "share_user": 0,
                            "add_to_fav_user": 0,
                        }
                    ]
                },
            )
        return Response(200, json={"list": []})  # 2026-11-27 无数据

    respx.get(SUMMARY_URL).mock(side_effect=summary)
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))

    first = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 27, tzinfo=UTC), days=2
    )
    assert first["unmatched"] == 1
    second = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 28, tzinfo=UTC), days=2
    )
    assert second["unmatched"] == 1
    rows = (await db_session.execute(select(AnalyticsUnmatchedArticle))).scalars().all()
    assert len(rows) == 1
    daily = rows[0].metrics["daily"]
    assert daily["2026-11-26"]["views"] == 9  # 同日条目被新值覆盖
    assert daily["2026-11-25"]["views"] == 5  # 早前累积的日期保留


@respx.mock
async def test_refresh_unmatched_merges_across_published_at_drift(db_session):
    # 已有行 published_at 早于本次出现日：按标题合并，不得每晚新开一行
    account = _account(db_session)
    await db_session.commit()
    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            title="漂移文章",
            published_at=date(2026, 11, 20),
            metrics={
                "daily": {
                    "2026-11-25": {"views": 3, "likes": 0, "shares": 0, "saves": 0}
                },
                "totals": {},
            },
            account_id=account.id,
        )
    )
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-26",
                        "title": "漂移文章",
                        "int_page_read_user": 6,
                        "like_user": 0,
                        "share_user": 0,
                        "add_to_fav_user": 0,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))
    result = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 27, tzinfo=UTC), days=1
    )
    assert result["unmatched"] == 1
    rows = (
        (await db_session.execute(select(AnalyticsUnmatchedArticle))).scalars().all()
    )
    assert len(rows) == 1  # 不因 published_at 漂移新开行
    assert rows[0].published_at == date(2026, 11, 20)  # 保留原 published_at
    assert rows[0].metrics["daily"]["2026-11-26"]["views"] == 6
    assert rows[0].metrics["daily"]["2026-11-25"]["views"] == 3


@respx.mock
async def test_refresh_unmatched_published_at_uses_earliest_day(db_session):
    # 同一轮回收到 11-26 与 11-25 两天数据（循环先新后旧）：新行取最早出现日
    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )

    def summary(request):
        begin = request.url.params["begin_date"]
        if begin not in ("2026-11-26", "2026-11-25"):
            return Response(200, json={"list": []})
        return Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": begin,
                        "title": "跨日文章",
                        "int_page_read_user": 4,
                        "like_user": 0,
                        "share_user": 0,
                        "add_to_fav_user": 0,
                    }
                ]
            },
        )

    respx.get(SUMMARY_URL).mock(side_effect=summary)
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))
    await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 27, tzinfo=UTC), days=2
    )
    rows = (
        (await db_session.execute(select(AnalyticsUnmatchedArticle))).scalars().all()
    )
    assert len(rows) == 1
    assert rows[0].published_at == date(2026, 11, 25)  # 最早出现日，不是首迭代日
    assert set(rows[0].metrics["daily"]) == {"2026-11-26", "2026-11-25"}


@respx.mock
async def test_refresh_denied_marks_capability(db_session):
    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api unauthorized"})
    )
    respx.get(TOTAL_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "x"})
    )
    now = datetime(2026, 11, 26, tzinfo=UTC)
    result = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert result["denied"] is True
    assert account.meta["metrics_capability"] == "unavailable"


@respx.mock
async def test_refresh_denied_marks_capability_across_sessions(db_session):
    # 复现 worker 路径：账号在会话 A 提交后关闭，跨会话传入的是游离实例
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models.publish import PlatformAccount

    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api unauthorized"})
    )
    factory = async_sessionmaker(db_session.bind)
    async with factory() as other:
        result = await refresh_account_metrics(
            other, account, now=datetime(2026, 11, 26, tzinfo=UTC), days=1
        )
    assert result["denied"] is True
    async with factory() as fresh:
        row = await fresh.get(PlatformAccount, account.id)
        assert row.meta["metrics_capability"] == "unavailable"


async def test_refresh_skips_disabled_account(db_session):
    account = _account(db_session, meta={"metrics_capability": "unavailable"})
    await db_session.commit()
    result = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 26, tzinfo=UTC), days=1
    )
    assert result == {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}


async def test_unmatched_list_and_assign(client, db_session):
    row = AnalyticsUnmatchedArticle(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        title="未匹配文章A",
        published_at=date(2026, 11, 25),
        metrics={
            "daily": {"2026-11-25": {"views": 12, "likes": 1, "shares": 0, "saves": 0}},
            "totals": {},
        },
    )
    db_session.add(row)
    await db_session.commit()

    listed = await client.get("/api/analytics/unmatched")
    assert listed.status_code == 200
    assert listed.json()[0]["title"] == "未匹配文章A"
    assert listed.json()[0]["resolved_at"] is None

    content = await _seed_content(db_session, "未匹配文章A")
    assigned = await client.post(
        f"/api/analytics/unmatched/{row.id}/assign",
        json={"content_id": str(content.id)},
    )
    assert assigned.status_code == 200
    body = assigned.json()
    assert body["resolved_at"] is not None
    assert body["resolved_content_id"] == str(content.id)
    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().one()
    assert snapshot.content_id == content.id
    assert snapshot.views == 12
    assert snapshot.likes == 1

    audit = (
        await db_session.execute(select(AuditLog))
    ).scalars().all()
    assert any(log.action == "analytics.metrics.assign" for log in audit)
    assign_log = next(log for log in audit if log.action == "analytics.metrics.assign")
    assert assign_log.detail == {"content_id": str(content.id)}


async def test_unmatched_assign_cross_tenant_404(client, db_session):
    other = str(uuid.uuid4())
    row = AnalyticsUnmatchedArticle(
        tenant_id=other,
        platform="wechat",
        title="他人数据",
        published_at=date(2026, 11, 25),
        metrics={"daily": {}, "totals": {}},
    )
    db_session.add(row)
    await db_session.commit()
    resp = await client.post(
        f"/api/analytics/unmatched/{row.id}/assign",
        json={"content_id": str(uuid.uuid4())},
    )
    assert resp.status_code == 404
    # 未匹配行不进当前租户列表
    listed = await client.get("/api/analytics/unmatched")
    assert listed.status_code == 200
    assert listed.json() == []
    assert (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().first() is None


async def _wechat_account(db_session, *, meta=None):
    from app.models.publish import PlatformAccount

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="探测号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta=meta if meta is not None else {},
    )
    db_session.add(account)
    await db_session.commit()
    return account


@respx.mock
async def test_metrics_test_marks_available(client, db_session):
    account = await _wechat_account(db_session, meta={"metrics_capability": "unavailable"})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(return_value=Response(200, json={"list": []}))
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 200
    assert resp.json() == {"capability": "available", "ok": True}
    await db_session.refresh(account)
    assert account.meta["metrics_capability"] == "available"


@respx.mock
async def test_metrics_test_denied(client, db_session):
    account = await _wechat_account(db_session)
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 61023, "errmsg": "x"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 200
    assert resp.json() == {"capability": "unavailable", "ok": False}
    await db_session.refresh(account)
    assert account.meta["metrics_capability"] == "unavailable"


def test_map_wechat_error_codes():
    assert map_wechat_error(WechatMetricsError("x", 48001)).code == "wechat_metrics_denied"
    assert map_wechat_error(WechatMetricsError("x", 61023)).code == "wechat_metrics_denied"
    assert map_wechat_error(WechatMetricsError("x", 40164)).code == "wechat_ip_not_allowed"
    assert map_wechat_error(WechatMetricsError("x", 45009)).code == "wechat_rate_limited"
    assert map_wechat_error(WechatMetricsError("x", 45047)).code == "wechat_rate_limited"
    fallback = map_wechat_error(WechatMetricsError("x", 0))
    assert (fallback.code, fallback.status) == ("wechat_metrics_failed", 502)


@respx.mock
async def test_metrics_test_ip_not_allowed(client, db_session):
    account = await _wechat_account(db_session, meta={})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 40164, "errmsg": "ip"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "wechat_ip_not_allowed"
    assert "白名单" in body["message"]
    await db_session.refresh(account)
    assert "metrics_capability" not in account.meta


@respx.mock
async def test_metrics_test_rate_limited(client, db_session):
    account = await _wechat_account(db_session, meta={})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 45009, "errmsg": "freq"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 429
    assert resp.json()["code"] == "wechat_rate_limited"


async def test_metrics_test_only_wechat(client, db_session):
    from app.models.publish import PlatformAccount

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="zhihu",
        name="知乎号",
        credential_enc=encrypt_secret("{}"),
        status="active",
        meta={},
    )
    db_session.add(account)
    await db_session.commit()
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 409


@respx.mock
async def test_analytics_refresh_reports_error_codes(client, db_session):
    account = await _wechat_account(db_session)
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 40164, "errmsg": "ip"})
    )
    all_resp = await client.post("/api/analytics/refresh", json={})
    assert all_resp.status_code == 200
    assert all_resp.json()[0]["ok"] is False
    assert all_resp.json()[0]["error_code"] == "wechat_ip_not_allowed"
    one = await client.post(
        "/api/analytics/refresh", json={"account_id": str(account.id)}
    )
    assert one.status_code == 409
    assert one.json()["code"] == "wechat_ip_not_allowed"


@pytest.mark.parametrize(
    ("errcode", "status", "code"),
    [
        (40164, 409, "wechat_ip_not_allowed"),
        (45009, 429, "wechat_rate_limited"),
        (99999, 502, "wechat_metrics_failed"),
    ],
)
@respx.mock
async def test_analytics_refresh_single_account_maps_errors(
    client, db_session, errcode, status, code
):
    account = await _wechat_account(db_session)
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": errcode, "errmsg": "x"})
    )
    resp = await client.post(
        "/api/analytics/refresh", json={"account_id": str(account.id)}
    )
    assert resp.status_code == status
    assert resp.json()["code"] == code


async def test_analytics_refresh_cross_tenant_account_404(client, db_session):
    other = PlatformAccount(
        tenant_id=str(uuid.uuid4()),
        platform="wechat",
        name="他人号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta={},
    )
    db_session.add(other)
    await db_session.commit()
    resp = await client.post(
        "/api/analytics/refresh", json={"account_id": str(other.id)}
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "account_not_found"


async def test_refresh_requires_admin(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="v-refresh@local",
        password_hash="x",
        display_name="V",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add(viewer)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.post("/api/analytics/refresh", json={})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403


async def test_unmatched_permissions(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer-unmatched@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add(viewer)
    await db_session.commit()

    app.dependency_overrides[get_current_user] = lambda: viewer
    listed = await client.get("/api/analytics/unmatched")
    assert listed.status_code == 200
    forbidden = await client.post(
        f"/api/analytics/unmatched/{uuid.uuid4()}/assign",
        json={"content_id": str(uuid.uuid4())},
    )
    assert forbidden.status_code == 403
