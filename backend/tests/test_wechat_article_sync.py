import json
from datetime import UTC, datetime, timedelta

import respx
from httpx import Response
from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.models.publish import PlatformAccount
from app.models.wechat import WechatArticle, WechatComment
from app.publish.base import PublishResult
from app.security import encrypt_secret
from app.services.wechat_articles import (
    extract_publish_info,
    link_manual_article,
    record_published_article,
    sync_article_comments,
    sync_recent_articles,
)
from app.services.wechat_comments import LIST_URL
from app.services.wechat_metrics import TOKEN_URL


async def _account(db_session, meta=None):
    row = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="同步号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta=meta or {},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _article(db_session, account, **kwargs):
    row = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID,
        account_id=account.id,
        title=kwargs.get("title", "文章"),
        msg_data_id=kwargs.get("msg_data_id", "msg-1"),
        **{k: v for k, v in kwargs.items() if k not in {"title", "msg_data_id"}},
    )
    db_session.add(row)
    await db_session.commit()
    return row


def _mock_token():
    return respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )


def test_extract_publish_info_tolerates_shapes():
    assert extract_publish_info(
        {
            "publish_id": "p1",
            "article_id": "a1",
            "article_detail": {"item": [{"article_url": "https://x/1"}]},
            "msg_data_id": "m1",
        }
    ) == {
        "publish_id": "p1",
        "article_id": "a1",
        "msg_data_id": "m1",
        "article_url": "https://x/1",
    }
    assert extract_publish_info({"article_detail": {"msg_data_id": "m2"}})[
        "msg_data_id"
    ] == "m2"
    assert extract_publish_info({})["msg_data_id"] == ""
    assert extract_publish_info(
        {"article_detail": {"item": [{"msg_data_id": "m3"}]}}
    )["msg_data_id"] == "m3"


async def test_record_published_article_marks_unavailable_without_msg_data_id(
    db_session,
):
    account = await _account(db_session)
    article = await record_published_article(
        db_session,
        job=None,
        account=account,
        title="标题",
        result=PublishResult(external_id="p1", url="", raw={"publish_id": "p1"}),
    )
    assert article.comment_capability == "unavailable"
    assert article.publish_id == "p1"
    assert article.msg_data_id is None


async def test_record_published_article_is_idempotent_by_publish_id(db_session):
    account = await _account(db_session)
    first = await record_published_article(
        db_session,
        job=None,
        account=account,
        title="标题",
        result=PublishResult(
            external_id="p9",
            url="https://mp/9",
            raw={"publish_id": "p9", "msg_data_id": "MD9", "article_id": "A9"},
        ),
    )
    again = await record_published_article(
        db_session,
        job=None,
        account=account,
        title="标题二",
        result=PublishResult(
            external_id="p9",
            url="https://mp/9",
            raw={"publish_id": "p9", "msg_data_id": "MD9", "article_id": "A9"},
        ),
    )
    rows = (await db_session.execute(select(WechatArticle))).scalars().all()
    assert len(rows) == 1
    assert first.id == again.id
    assert again.title == "标题二"
    assert again.article_url == "https://mp/9"
    assert again.msg_data_id == "MD9"
    assert again.comment_capability == "unknown"


@respx.mock
async def test_sync_article_comments_upserts_and_removes_stale(db_session):
    _mock_token()
    account = await _account(db_session)
    article = await _article(db_session, account)
    db_session.add(
        WechatComment(
            tenant_id=DEFAULT_TENANT_ID,
            article_id=article.id,
            platform_comment_id="1",
            content="旧",
        )
    )
    await db_session.commit()
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={
                "total": 1,
                "comment": [
                    {"user_comment_id": 1, "content": "新", "comment_type": 1},
                    {"user_comment_id": 2, "content": "新增"},
                ],
            },
        )
    )
    resp = await sync_article_comments(db_session, article, account)
    assert resp["fetched"] == 2
    assert resp["removed"] == 0
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert {row.platform_comment_id for row in rows} == {"1", "2"}
    one = next(row for row in rows if row.platform_comment_id == "1")
    assert one.content == "新" and one.is_elected is True
    await db_session.refresh(article)
    assert article.comment_capability == "available"
    assert article.synced_at is not None


@respx.mock
async def test_sync_removes_stale_only_when_listing_is_complete(db_session):
    _mock_token()
    account = await _account(db_session)
    article = await _article(db_session, account)
    db_session.add(
        WechatComment(
            tenant_id=DEFAULT_TENANT_ID,
            article_id=article.id,
            platform_comment_id="9",
            content="已删除",
        )
    )
    await db_session.commit()
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={"total": 1, "comment": [{"user_comment_id": 2, "content": "存活"}]},
        )
    )
    resp = await sync_article_comments(db_session, article, account)
    assert resp["fetched"] == 1
    assert resp["removed"] == 1
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert {row.platform_comment_id for row in rows} == {"2"}


@respx.mock
async def test_sync_skips_removal_when_total_exceeds_returned_items(db_session):
    _mock_token()
    account = await _account(db_session)
    article = await _article(db_session, account)
    db_session.add(
        WechatComment(
            tenant_id=DEFAULT_TENANT_ID,
            article_id=article.id,
            platform_comment_id="9",
            content="陈旧",
        )
    )
    await db_session.commit()
    # total 低报/分页异常：只返回 1 条但声称 total=5，不能据此删本地行
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={"total": 5, "comment": [{"user_comment_id": 2, "content": "新增"}]},
        )
    )
    resp = await sync_article_comments(db_session, article, account)
    assert resp["fetched"] == 1
    assert resp["removed"] == 0
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert {row.platform_comment_id for row in rows} == {"9", "2"}


@respx.mock
async def test_sync_skips_removal_when_truncated(db_session):
    _mock_token()
    account = await _account(db_session)
    article = await _article(db_session, account)
    db_session.add(
        WechatComment(
            tenant_id=DEFAULT_TENANT_ID,
            article_id=article.id,
            platform_comment_id="999",
            content="未出现在首百条",
        )
    )
    await db_session.commit()
    page = [
        {"user_comment_id": i, "content": f"c{i}"} for i in range(1, 51)
    ]
    respx.post(LIST_URL).mock(
        side_effect=[
            Response(200, json={"total": 120, "comment": page}),
            Response(
                200,
                json={
                    "total": 120,
                    "comment": [
                        {"user_comment_id": i, "content": f"c{i}"}
                        for i in range(51, 101)
                    ],
                },
            ),
        ]
    )
    resp = await sync_article_comments(db_session, article, account)
    assert resp["fetched"] == 100
    assert resp["removed"] == 0
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert "999" in {row.platform_comment_id for row in rows}


@respx.mock
async def test_sync_marks_denied_unavailable(db_session):
    _mock_token()
    account = await _account(db_session)
    article = await _article(db_session, account)
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    result = await sync_article_comments(db_session, article, account)
    assert result["denied"] is True
    await db_session.refresh(article)
    await db_session.refresh(account)
    assert article.comment_capability == "unavailable"
    assert account.meta["comment_capability"] == "unavailable"


async def test_sync_without_msg_data_id_is_unsupported(db_session):
    account = await _account(db_session)
    article = await _article(db_session, account, msg_data_id=None)
    result = await sync_article_comments(db_session, article, account)
    assert result["unsupported"] is True
    assert result["denied"] is False
    await db_session.refresh(article)
    assert article.comment_capability == "unavailable"


@respx.mock
async def test_sync_recent_articles_skips_unavailable(db_session):
    _mock_token()
    account = await _account(db_session)
    now = datetime.now(UTC)
    fresh = await _article(
        db_session,
        account,
        title="新文",
        msg_data_id="m-new",
        published_at=now,
        comment_capability="unknown",
    )
    await _article(
        db_session,
        account,
        title="无权限",
        msg_data_id="m-old",
        published_at=now,
        comment_capability="unavailable",
    )
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={"total": 1, "comment": [{"user_comment_id": 1, "content": "hi"}]},
        )
    )
    summary = await sync_recent_articles(db_session, account, now=now, days=30)
    assert summary == {"articles": 1, "comments": 1, "denied": False, "unsupported": 0}
    assert respx.post(LIST_URL).call_count == 1
    await db_session.refresh(fresh)
    assert fresh.comment_capability == "available"


@respx.mock
async def test_sync_recent_articles_includes_manual_articles(db_session):
    """手动关联文章 published_at 为空，仍应被每日同步选中。"""
    _mock_token()
    account = await _account(db_session)
    now = datetime.now(UTC)
    manual = await _article(
        db_session,
        account,
        title="手工关联",
        msg_data_id="m-manual",
        published_at=None,
        comment_capability="unknown",
    )
    old = await _article(
        db_session,
        account,
        title="过期文章",
        msg_data_id="m-old",
        published_at=now - timedelta(days=40),
        comment_capability="unknown",
    )
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    summary = await sync_recent_articles(db_session, account, now=now, days=30)
    assert summary == {"articles": 1, "comments": 0, "denied": False, "unsupported": 0}
    assert respx.post(LIST_URL).call_count == 1
    await db_session.refresh(manual)
    await db_session.refresh(old)
    assert manual.comment_capability == "available"
    assert old.comment_capability == "unknown"


async def test_link_manual_article_upserts_by_url(db_session):
    account = await _account(db_session)
    first = await link_manual_article(
        db_session,
        account=account,
        title="手工文章",
        article_url="https://mp/manual",
        msg_data_id=" m1 ",
    )
    assert first.msg_data_id == "m1"
    assert first.comment_capability == "unknown"
    again = await link_manual_article(
        db_session,
        account=account,
        title="手工文章改名",
        article_url="https://mp/manual",
        msg_data_id=None,
    )
    rows = (await db_session.execute(select(WechatArticle))).scalars().all()
    assert len(rows) == 1
    assert first.id == again.id
    assert again.title == "手工文章改名"
    assert again.msg_data_id is None
    assert again.comment_capability == "unavailable"

# --- execute_job hook -------------------------------------------------------


class _FakeWechatAdapter:
    platform = "wechat"
    capability = "auto"

    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def publish(self, *, account, content, storage):
        self.calls += 1
        return self.result


async def _seed_approved_job(db_session, account, *, title="发布标题"):
    from app.models.project import Content, ContentVersion, Project
    from app.models.publish import PublishJob

    project = Project(tenant_id=DEFAULT_TENANT_ID, title="P")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform="wechat",
        title=title,
        current_version=1,
    )
    db_session.add(content)
    await db_session.flush()
    db_session.add(
        ContentVersion(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            version=1,
            title=title,
            body="正文",
            meta={},
        )
    )
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        content_version=1,
        platform="wechat",
        account_id=account.id,
        status="approved",
        idempotency_key=f"{content.id}:1:wechat:{account.id}",
    )
    db_session.add(job)
    await db_session.commit()
    return job


async def test_execute_job_records_article_and_audit(db_session):
    from app.models.audit import AuditLog
    from app.services.publish import execute_job

    account = await _account(db_session, meta={"publish_mode": "freepublish"})
    job = await _seed_approved_job(db_session, account)
    adapter = _FakeWechatAdapter(
        PublishResult(
            external_id="P9",
            url="https://mp/9",
            raw={"publish_id": "P9", "msg_data_id": "MD9", "article_id": "A9"},
        )
    )
    done = await execute_job(
        db_session,
        job.id,
        adapter,
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=None,
    )
    assert adapter.calls == 1
    assert done.status == "published"
    articles = (await db_session.execute(select(WechatArticle))).scalars().all()
    assert len(articles) == 1
    article = articles[0]
    assert article.publish_id == "P9"
    assert article.msg_data_id == "MD9"
    assert article.job_id == job.id
    assert article.title == "发布标题"
    assert article.comment_capability == "unknown"
    logs = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "wechat.article.record")
        )
    ).scalars().all()
    assert len(logs) == 1
    assert logs[0].resource_id == str(article.id)
    assert logs[0].detail["publish_id"] == "P9"


async def test_execute_job_record_failure_keeps_publish_success(db_session, monkeypatch):
    from app.services import wechat_articles
    from app.services.publish import execute_job

    async def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(wechat_articles, "record_published_article", _boom)
    account = await _account(db_session, meta={"publish_mode": "freepublish"})
    job = await _seed_approved_job(db_session, account)
    adapter = _FakeWechatAdapter(
        PublishResult(external_id="P10", url="https://mp/10", raw={"publish_id": "P10"})
    )
    done = await execute_job(
        db_session,
        job.id,
        adapter,
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=None,
    )
    assert done.status == "published"
    assert done.external_id == "P10"
    assert (await db_session.execute(select(WechatArticle))).scalars().all() == []


async def test_execute_job_draft_mode_does_not_record_article(db_session):
    from app.services.publish import execute_job

    account = await _account(db_session)
    job = await _seed_approved_job(db_session, account)
    adapter = _FakeWechatAdapter(PublishResult(external_id="MEDIA-1"))
    done = await execute_job(
        db_session,
        job.id,
        adapter,
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=None,
    )
    assert done.status == "published"
    assert (await db_session.execute(select(WechatArticle))).scalars().all() == []
