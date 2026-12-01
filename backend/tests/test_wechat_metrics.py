import json
import uuid
from datetime import UTC, date, datetime

import httpx
import pytest
import respx
from httpx import Response
from sqlalchemy import select

from app.models.analytics import AnalyticsSnapshot, AnalyticsUnmatchedArticle
from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, Project
from app.security import encrypt_secret
from app.services.wechat_metrics import (
    WECHAT_METRIC_MAP,
    fetch_article_summary,
    fetch_article_total,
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
            200, json={"list": [{"title": "不存在的文章", "int_page_read_user": 99}]}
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
    assert rows[0].metrics["totals"]["int_page_read_user"] == 99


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


async def test_refresh_skips_disabled_account(db_session):
    account = _account(db_session, meta={"metrics_capability": "unavailable"})
    await db_session.commit()
    result = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 26, tzinfo=UTC), days=1
    )
    assert result == {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}
