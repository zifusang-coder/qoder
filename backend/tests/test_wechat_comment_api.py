"""公众号文章/留言 API 契约测试：租户隔离、角色、审计、降级与并发保护。"""

import asyncio
import json
import uuid

import pytest
import respx
from httpx import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api import wechat_comments as api_module
from app.config import DEFAULT_TENANT_ID
from app.deps import get_current_user
from app.errors import AppError
from app.main import app
from app.models.audit import AuditLog
from app.models.publish import PlatformAccount
from app.models.user import User
from app.models.wechat import WechatArticle, WechatComment
from app.security import encrypt_secret
from app.services import wechat_articles
from app.services.wechat_articles import account_sync_lock, sync_article_comments
from app.services.wechat_comments import (
    DELETE_URL,
    ELECT_URL,
    LIST_URL,
    OPEN_URL,
    REPLY_URL,
    comment_action,
)
from app.services.wechat_metrics import TOKEN_URL


async def _account(db_session, tenant=DEFAULT_TENANT_ID, name=None):
    row = PlatformAccount(
        tenant_id=tenant,
        platform="wechat",
        name=name or f"留言号-{tenant[:4]}",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta={},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _article(db_session, account, *, msg="msg-1", capability="available"):
    row = WechatArticle(
        tenant_id=account.tenant_id,
        account_id=account.id,
        title="文章",
        msg_data_id=msg,
        comment_capability=capability,
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _comment(db_session, article, comment_id="9"):
    row = WechatComment(
        tenant_id=article.tenant_id,
        article_id=article.id,
        platform_comment_id=comment_id,
        content="你好",
    )
    db_session.add(row)
    await db_session.commit()
    return row


def _mock_token():
    return respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )


async def _audit(db_session, action):
    logs = (await db_session.execute(select(AuditLog))).scalars().all()
    return next(item for item in logs if item.action == action)


async def test_article_list_and_comment_list(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    await _comment(db_session, article)
    listed = await client.get("/api/wechat/articles")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["comment_count"] == 1
    comments = await client.get(f"/api/wechat/articles/{article.id}/comments")
    assert comments.status_code == 200
    assert comments.json()[0]["nickname"] == "读者"


async def test_article_cross_tenant_404(client, db_session):
    account = await _account(db_session, tenant=str(uuid.uuid4()))
    article = await _article(db_session, account)
    resp = await client.get(f"/api/wechat/articles/{article.id}/comments")
    assert resp.status_code == 404


async def test_comment_action_cross_tenant_404(client, db_session):
    account = await _account(db_session, tenant=str(uuid.uuid4()))
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "x"}
    )
    assert resp.status_code == 404


async def test_sync_cross_tenant_article_404(client, db_session):
    account = await _account(db_session, tenant=str(uuid.uuid4()))
    article = await _article(db_session, account)
    resp = await client.post(
        "/api/wechat/articles/sync", json={"article_id": str(article.id)}
    )
    assert resp.status_code == 404


@respx.mock
async def test_reply_resyncs_and_audits(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    _mock_token()
    respx.post(REPLY_URL).mock(return_value=Response(200, json={"errcode": 0}))
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={
                "total": 1,
                "comment": [
                    {
                        "user_comment_id": 9,
                        "content": "你好",
                        "reply": {"content": "谢谢"},
                    }
                ],
            },
        )
    )
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "谢谢"}
    )
    assert resp.status_code == 200
    assert resp.json()["reply_content"] == "谢谢"
    log = await _audit(db_session, "wechat.comment.reply")
    assert log.detail == {
        "article_id": str(article.id),
        "comment_id": str(comment.id),
    }


async def test_reply_without_capability_409(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account, msg=None, capability="unavailable")
    comment = await _comment(db_session, article)
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "谢谢"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "wechat_comment_unsupported"


async def test_viewer_cannot_reply(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="v@local",
        password_hash="x",
        display_name="V",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add(viewer)
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.post(
            f"/api/wechat/comments/{comment.id}/reply", json={"content": "x"}
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403


@pytest.mark.parametrize("bad_id", ["abc", "0", "-3", ""])
async def test_invalid_comment_id_422(client, db_session, bad_id):
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article, comment_id=bad_id)
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "x"}
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "invalid_comment_id"


async def test_comment_action_rejects_invalid_user_comment_id():
    with pytest.raises(AppError) as caught:
        await comment_action(
            None, "T0", "reply", msg_data_id="m", user_comment_id="abc", content="x"
        )
    assert caught.value.status == 422
    assert caught.value.code == "invalid_comment_id"


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "data:text/html,xx", "ftp://mp/1", "https://"]
)
async def test_manual_sync_rejects_non_http_url(client, db_session, url):
    account = await _account(db_session)
    resp = await client.post(
        "/api/wechat/articles/sync",
        json={
            "account_id": str(account.id),
            "title": "手工文章",
            "article_url": url,
        },
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "invalid_article_url"
    rows = (await db_session.execute(select(WechatArticle))).scalars().all()
    assert rows == []


@respx.mock
async def test_manual_sync_links_and_syncs(client, db_session):
    account = await _account(db_session)
    _mock_token()
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={"total": 1, "comment": [{"user_comment_id": 3, "content": "hi"}]},
        )
    )
    resp = await client.post(
        "/api/wechat/articles/sync",
        json={
            "account_id": str(account.id),
            "title": "手工文章",
            "article_url": "https://mp.weixin.qq.com/s/abc",
            "msg_data_id": "MD1",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "articles": 1,
        "comments": 1,
        "denied": False,
        "unsupported": 0,
    }
    log = await _audit(db_session, "wechat.article.sync")
    assert log.detail["mode"] == "manual"


async def test_manual_sync_requires_account_and_title(client, db_session):
    resp = await client.post(
        "/api/wechat/articles/sync",
        json={"article_url": "https://mp.weixin.qq.com/s/abc"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_sync_by_job_without_article_409(client, db_session):
    resp = await client.post(
        "/api/wechat/articles/sync", json={"job_id": str(uuid.uuid4())}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "wechat_comment_unsupported"


async def test_sync_single_article_without_msg_data_id_is_unsupported(
    client, db_session
):
    account = await _account(db_session)
    article = await _article(db_session, account, msg=None, capability="unavailable")
    resp = await client.post(
        "/api/wechat/articles/sync", json={"article_id": str(article.id)}
    )
    assert resp.status_code == 200
    assert resp.json()["unsupported"] == 1
    assert resp.json()["comments"] == 0


async def test_sync_empty_body_runs_all_accounts(client, db_session, monkeypatch):
    account = await _account(db_session)
    calls = []

    async def fake_sync(session, target, **kwargs):
        calls.append(target.id)
        return {"articles": 2, "comments": 5, "denied": False, "unsupported": 0}

    monkeypatch.setattr(api_module, "sync_recent_articles", fake_sync)
    resp = await client.post("/api/wechat/articles/sync")
    assert resp.status_code == 200
    assert calls == [account.id]
    assert resp.json() == {
        "articles": 2,
        "comments": 5,
        "denied": False,
        "unsupported": 0,
    }
    log = await _audit(db_session, "wechat.article.sync")
    assert log.detail["mode"] == "all"


@respx.mock
async def test_elect_sets_and_audits(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    _mock_token()
    respx.post(ELECT_URL).mock(return_value=Response(200, json={"errcode": 0}))
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={
                "total": 1,
                "comment": [
                    {"user_comment_id": 9, "content": "你好", "comment_type": 1}
                ],
            },
        )
    )
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/elect", json={"elected": True}
    )
    assert resp.status_code == 200
    assert resp.json()["is_elected"] is True
    log = await _audit(db_session, "wechat.comment.elect")
    assert log.detail == {
        "article_id": str(article.id),
        "comment_id": str(comment.id),
    }


@respx.mock
async def test_delete_returns_204_and_audits(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    _mock_token()
    respx.post(DELETE_URL).mock(return_value=Response(200, json={"errcode": 0}))
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    resp = await client.post(f"/api/wechat/comments/{comment.id}/delete")
    assert resp.status_code == 204
    log = await _audit(db_session, "wechat.comment.delete")
    assert log.detail == {
        "article_id": str(article.id),
        "comment_id": str(comment.id),
    }


@respx.mock
async def test_comment_switch_closes_and_audits(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    _mock_token()
    respx.post(OPEN_URL).mock(return_value=Response(200, json={"errcode": 0}))
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    resp = await client.post(
        f"/api/wechat/articles/{article.id}/comment-switch", json={"open": True}
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == str(article.id)
    log = await _audit(db_session, "wechat.comment.toggle")
    assert log.detail == {"article_id": str(article.id), "open": True}


async def test_comment_switch_without_msg_data_id_409(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account, msg=None, capability="unavailable")
    resp = await client.post(
        f"/api/wechat/articles/{article.id}/comment-switch", json={"open": False}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "wechat_comment_unsupported"


@respx.mock
async def test_comment_test_probes_and_persists_capability(client, db_session):
    account = await _account(db_session)
    await _article(db_session, account)
    _mock_token()
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    resp = await client.post("/api/wechat/comment-test")
    assert resp.status_code == 200
    assert resp.json() == {"capability": "available", "ok": True}
    await db_session.refresh(account)
    assert account.meta["comment_capability"] == "available"
    log = await _audit(db_session, "account.comment_test")
    assert log.detail == {"capability": "available"}


@respx.mock
async def test_comment_test_denied_marks_unavailable(client, db_session):
    account = await _account(db_session)
    await _article(db_session, account)
    _mock_token()
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    resp = await client.post("/api/wechat/comment-test")
    assert resp.status_code == 200
    assert resp.json() == {"capability": "unavailable", "ok": False}
    await db_session.refresh(account)
    assert account.meta["comment_capability"] == "unavailable"


async def test_comment_test_without_article_409(client, db_session):
    resp = await client.post("/api/wechat/comment-test")
    assert resp.status_code == 409
    assert resp.json()["code"] == "wechat_comment_no_article"


async def test_viewer_cannot_sync_articles(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="v2@local",
        password_hash="x",
        display_name="V2",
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
        resp = await client.post("/api/wechat/articles/sync")
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403


# --- 互斥与唯一约束重试 ----------------------------------------------------


async def test_account_sync_lock_serializes_same_account(db_session):
    account = await _account(db_session)
    order = []

    async def worker(tag):
        async with account_sync_lock(db_session, account.id):
            order.append(f"{tag}-enter")
            await asyncio.sleep(0.02)
            order.append(f"{tag}-exit")

    await asyncio.gather(worker("a"), worker("b"))
    assert order in (
        ["a-enter", "a-exit", "b-enter", "b-exit"],
        ["b-enter", "b-exit", "a-enter", "a-exit"],
    )


async def test_account_sync_lock_allows_other_accounts(db_session):
    first = await _account(db_session, name="号一")
    second = await _account(db_session, name="号二")
    in_flight = {"now": 0, "peak": 0}

    async def worker(account):
        async with account_sync_lock(db_session, account.id):
            in_flight["now"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
            await asyncio.sleep(0.02)
            in_flight["now"] -= 1

    await asyncio.gather(worker(first), worker(second))
    assert in_flight["peak"] == 2


@respx.mock
async def test_sync_retries_once_on_integrity_error(db_session, monkeypatch):
    account = await _account(db_session)
    article = await _article(db_session, account)
    _mock_token()
    calls = {"count": 0}

    async def flaky(client, token, msg_data_id, *, index=0, limit=100):
        calls["count"] += 1
        if calls["count"] == 1:
            raise IntegrityError("INSERT", {}, Exception("uq_wechat_comments_platform"))
        return {
            "total": 1,
            "items": [{"user_comment_id": 5, "content": "重试后"}],
            "truncated": False,
        }

    monkeypatch.setattr(wechat_articles, "fetch_comments", flaky)
    result = await sync_article_comments(db_session, article, account)
    assert calls["count"] == 2
    assert result["fetched"] == 1
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert [row.platform_comment_id for row in rows] == ["5"]


@respx.mock
async def test_sync_retries_only_once(db_session, monkeypatch):
    account = await _account(db_session)
    article = await _article(db_session, account)
    _mock_token()
    calls = {"count": 0}

    async def always_conflict(client, token, msg_data_id, *, index=0, limit=100):
        calls["count"] += 1
        raise IntegrityError("INSERT", {}, Exception("uq_wechat_comments_platform"))

    monkeypatch.setattr(wechat_articles, "fetch_comments", always_conflict)
    with pytest.raises(IntegrityError):
        await sync_article_comments(db_session, article, account)
    assert calls["count"] == 2