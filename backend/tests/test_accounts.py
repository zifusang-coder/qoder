import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.errors import AppError
from app.models.audit import AuditLog
from app.models.publish import PlatformAccount
from app.security import decrypt_secret

WECHAT = {"app_id": "wx-1", "app_secret": "wx-secret-1"}
DOUYIN = {
    "client_key": "ck-1",
    "client_secret": "cs-secret-1",
    "open_id": "open-1",
    "refresh_token": "rt-secret-1",
}


def _payload(platform="wechat", name=None, credential=None, meta=None):
    return {
        "platform": platform,
        "name": name or f"账号-{uuid.uuid4().hex[:6]}",
        "credential": credential if credential is not None else {},
        "meta": meta or {},
    }


async def _create(client, **overrides):
    return await client.post("/api/accounts", json=_payload(**overrides))


async def test_same_platform_allows_multiple_accounts(client, db_session):
    first = await _create(
        client,
        name="主号",
        credential=WECHAT,
        meta={"thumb_media_id": "thumb-1"},
    )
    second = await _create(
        client,
        name="副号",
        credential=WECHAT,
        meta={"thumb_media_id": "thumb-2"},
    )

    assert first.status_code == 201
    assert second.status_code == 201

    # SQLite 时间戳只有秒级精度，显式错开创建时间才能验证倒序
    older = await db_session.get(
        PlatformAccount, uuid.UUID(first.json()["id"])
    )
    older.created_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    items = (await client.get("/api/accounts")).json()
    names = [item["name"] for item in items if item["platform"] == "wechat"]
    assert names == ["副号", "主号"]


async def test_same_name_same_platform_conflicts(client):
    assert (
        await _create(
            client,
            name="重名",
            credential=WECHAT,
            meta={"thumb_media_id": "t1"},
        )
    ).status_code == 201
    duplicate = await _create(
        client,
        name="重名",
        credential=WECHAT,
        meta={"thumb_media_id": "t2"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "account_exists"


async def test_same_name_across_platforms_is_allowed(client):
    assert (
        await _create(
            client,
            platform="wechat",
            name="同名",
            credential=WECHAT,
            meta={"thumb_media_id": "t1"},
        )
    ).status_code == 201
    assert (
        await _create(
            client,
            platform="douyin",
            name="同名",
            credential=DOUYIN,
        )
    ).status_code == 201


async def test_platform_filter_and_order(client):
    await _create(
        client,
        platform="douyin",
        credential=DOUYIN,
    )
    await _create(
        client,
        platform="wechat",
        credential=WECHAT,
        meta={"thumb_media_id": "t1"},
    )

    response = await client.get("/api/accounts")
    assert [item["platform"] for item in response.json()] == [
        "wechat",
        "douyin",
    ]

    filtered = await client.get("/api/accounts", params={"platform": "douyin"})
    assert [item["platform"] for item in filtered.json()] == ["douyin"]

    missing = await client.get("/api/accounts", params={"platform": "unknown"})
    assert missing.status_code == 404


async def test_dynamic_credential_validation(client):
    missing = await _create(client, platform="douyin", credential={})
    assert missing.status_code == 422

    unsupported = await _create(
        client,
        platform="douyin",
        credential={**DOUYIN, "app_secret": "nope"},
    )
    assert unsupported.status_code == 422

    ok = await _create(client, platform="douyin", credential=DOUYIN)
    assert ok.status_code == 201


async def test_update_rejects_platform_and_invalid_credential(client):
    created = await _create(client, platform="douyin", credential=DOUYIN)
    assert created.status_code == 201
    account_id = created.json()["id"]

    platform_change = await client.patch(
        f"/api/accounts/{account_id}", json={"platform": "wechat"}
    )
    assert platform_change.status_code == 422

    bad_credential = await client.patch(
        f"/api/accounts/{account_id}",
        json={"credential": {"app_id": "wx-1", "app_secret": "x"}},
    )
    assert bad_credential.status_code == 422


async def test_manual_platform_accepts_only_empty_credential(client):
    ok = await _create(
        client, platform="xiaohongshu", credential={}, meta={}
    )
    assert ok.status_code == 201
    assert ok.json()["capability"] == "auto_publish"

    rejected = await _create(
        client,
        platform="xiaohongshu",
        credential={"token": "x"},
    )
    assert rejected.status_code == 422


async def test_meta_is_validated_per_platform(client):
    toutiao = await _create(
        client,
        platform="toutiao",
        credential=DOUYIN,
        meta={"author": "作者"},
    )
    assert toutiao.status_code == 201
    assert toutiao.json()["meta"] == {"author": "作者"}

    bad_meta = await _create(
        client,
        platform="toutiao",
        credential=DOUYIN,
        meta={"thumb_media_id": "t1"},
    )
    assert bad_meta.status_code == 422
    assert bad_meta.json()["code"] == "validation_error"


async def test_account_meta_accepts_publish_mode_and_comment_capability(client):
    created = await _create(
        client,
        credential=WECHAT,
        meta={"thumb_media_id": "t"},
    )
    assert created.status_code == 201
    account_id = created.json()["id"]

    resp = await client.patch(
        f"/api/accounts/{account_id}",
        json={"meta": {"publish_mode": "freepublish"}},
    )
    assert resp.status_code == 200
    assert resp.json()["meta"]["publish_mode"] == "freepublish"
    assert resp.json()["meta"]["thumb_media_id"] == "t"  # PATCH 合并保留旧键

    resp = await client.patch(
        f"/api/accounts/{account_id}",
        json={"meta": {"comment_capability": "available"}},
    )
    assert resp.status_code == 200
    assert resp.json()["meta"]["comment_capability"] == "available"
    assert resp.json()["meta"]["publish_mode"] == "freepublish"


async def test_account_meta_rejects_unknown_publish_mode(client):
    created = await _create(client, credential=WECHAT, meta={"thumb_media_id": "t"})
    assert created.status_code == 201
    resp = await client.patch(
        f"/api/accounts/{created.json()['id']}",
        json={"meta": {"publish_mode": "auto"}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_account_meta_rejects_unknown_comment_capability(client):
    created = await _create(client, credential=WECHAT, meta={"thumb_media_id": "t"})
    assert created.status_code == 201
    resp = await client.patch(
        f"/api/accounts/{created.json()['id']}",
        json={"meta": {"comment_capability": "enabled"}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_platforms_endpoint_exposes_matrix_without_secrets(client):
    response = await client.get("/api/accounts/platforms")
    assert response.status_code == 200
    specs = response.json()
    assert [item["key"] for item in specs] == [
        "wechat",
        "douyin",
        "toutiao",
        "xiaohongshu",
        "zhihu",
        "kuaishou",
        "channels",
        "baijiahao",
        "bilibili",
    ]
    by_key = {item["key"]: item for item in specs}
    assert by_key["wechat"]["capability"] == "auto_publish"
    assert by_key["xiaohongshu"]["capability"] == "auto_publish"
    assert by_key["zhihu"]["capability"] == "manual_export"
    assert by_key["baijiahao"]["capability"] == "pending"
    assert by_key["xiaohongshu"]["credential_fields"] == [
        {
            "key": "bot_session",
            "label": "bot 会话",
            "secret": False,
            "required": False,
            "placeholder": "扫码后自动生成",
        }
    ]
    assert by_key["xiaohongshu"]["meta_fields"] == [
        "browser_enabled",
        "session_expires_at",
    ]
    secret_fields = {
        field["key"]
        for field in by_key["douyin"]["credential_fields"]
        if field["secret"]
    }
    assert secret_fields == {"client_secret", "refresh_token"}
    for spec in specs:
        assert set(spec) == {
            "key",
            "label",
            "capability",
            "content_capabilities",
            "credential_fields",
            "meta_fields",
            "note",
        }
    for field in by_key["douyin"]["credential_fields"]:
        assert set(field) == {
            "key",
            "label",
            "secret",
            "required",
            "placeholder",
        }


async def test_credentials_are_masked_and_encrypted(client, db_session):
    response = await _create(client, platform="douyin", credential=DOUYIN)
    assert response.status_code == 201
    body = response.json()
    masked = json.loads(body["credential_masked"])
    assert masked == {
        "client_key": "****",
        "client_secret": "****",
        "open_id": "****",
        "refresh_token": "****",
    }
    for marker in ("cs-secret-1", "rt-secret-1"):
        assert marker not in response.text

    account = await db_session.get(PlatformAccount, uuid.UUID(body["id"]))
    assert "cs-secret-1" not in account.credential_enc
    assert json.loads(decrypt_secret(account.credential_enc)) == DOUYIN


async def test_account_permanent_delete_requires_revoked(client, db_session):
    created = await _create(client, name="待删账号", credential=WECHAT)
    account_id = created.json()["id"]

    early = await client.delete(f"/api/accounts/{account_id}/permanent")
    assert early.status_code == 409
    assert early.json()["code"] == "account_not_revoked"

    revoked = await client.delete(f"/api/accounts/{account_id}")
    assert revoked.status_code == 204
    purged = await client.delete(f"/api/accounts/{account_id}/permanent")
    assert purged.status_code == 204

    row = (
        await db_session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == uuid.UUID(account_id)
            )
        )
    ).scalar_one_or_none()
    assert row is None
    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "account.delete")
        )
    ).scalars().all()
    assert [audit.resource_id for audit in audits] == [account_id]

    missing = await client.delete(f"/api/accounts/{account_id}/permanent")
    assert missing.status_code == 404


async def test_account_permanent_delete_blocked_by_publish_jobs(client):
    project = await client.post("/api/projects", json={"title": "账号历史项目"})
    project_id = project.json()["id"]
    content = await client.post(
        f"/api/projects/{project_id}/contents",
        json={"platform": "wechat", "title": "历史内容", "body": "正文"},
    )
    created = await _create(client, name="有历史账号", credential=WECHAT)
    account_id = created.json()["id"]
    job = await client.post(
        "/api/publish/jobs",
        json={
            "content_id": content.json()["id"],
            "platform": "wechat",
            "account_id": account_id,
        },
    )
    assert job.status_code == 201

    assert (await client.delete(f"/api/accounts/{account_id}")).status_code == 204
    blocked = await client.delete(f"/api/accounts/{account_id}/permanent")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "account_has_publish_history"


async def test_browser_meta_validation(client):
    ok = await _create(
        client,
        platform="xiaohongshu",
        meta={"browser_enabled": True, "session_expires_at": "2026-12-31"},
    )
    assert ok.status_code == 201
    assert ok.json()["meta"] == {
        "browser_enabled": True,
        "session_expires_at": "2026-12-31",
    }

    bad_bool = await _create(
        client, platform="xiaohongshu", meta={"browser_enabled": "yes"}
    )
    assert bad_bool.status_code == 422

    bad_type = await _create(
        client, platform="xiaohongshu", meta={"session_expires_at": 12}
    )
    assert bad_type.status_code == 422

    too_long = await _create(
        client,
        platform="xiaohongshu",
        meta={"session_expires_at": "x" * 33},
    )
    assert too_long.status_code == 422


async def _browser_account(client):
    created = await _create(client, platform="xiaohongshu")
    assert created.status_code == 201
    return created.json()["id"]


async def test_bot_login_proxies_bot_and_writes_audit(client, db_session, monkeypatch):
    account_id = await _browser_account(client)

    async def fake_login(platform, account_id_value):
        assert platform == "xiaohongshu"
        assert account_id_value == account_id
        return {"session_id": "sess-1", "qr_png_base64": "qr-data"}

    monkeypatch.setattr("app.api.accounts.bot_login", fake_login)

    response = await client.post(f"/api/accounts/{account_id}/bot-login")
    assert response.status_code == 200
    assert response.json() == {"session_id": "sess-1", "qr_png_base64": "qr-data"}

    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "account.bot_login")
        )
    ).scalars().all()
    assert [audit.resource_id for audit in audits] == [account_id]


async def test_bot_login_rejects_non_browser_platform(client, monkeypatch):
    created = await _create(client, credential=WECHAT)
    account_id = created.json()["id"]

    async def fail_login(platform, account_id_value):
        raise AssertionError("不应调用 bot 登录")

    monkeypatch.setattr("app.api.accounts.bot_login", fail_login)

    response = await client.post(f"/api/accounts/{account_id}/bot-login")
    assert response.status_code == 409
    assert response.json()["code"] == "bot_platform_unsupported"


async def test_bot_login_poll_confirmed_updates_account(client, db_session, monkeypatch):
    account_id = await _browser_account(client)

    async def fake_status(platform, session_id):
        assert platform == "xiaohongshu"
        return {"state": "confirmed", "account_id": account_id}

    monkeypatch.setattr("app.api.accounts.bot_login_status", fake_status)

    response = await client.get(f"/api/accounts/{account_id}/bot-login/sess-1")
    assert response.status_code == 200
    assert response.json() == {"state": "confirmed", "account_id": account_id}

    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    assert account.meta["browser_enabled"] is True
    creds = json.loads(decrypt_secret(account.credential_enc))
    assert creds == {"bot_session": "sess-1"}

    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "account.bot_login")
        )
    ).scalars().all()
    assert [audit.detail.get("state") for audit in audits] == ["confirmed"]


async def test_bot_login_poll_pending_keeps_account_untouched(
    client, db_session, monkeypatch
):
    account_id = await _browser_account(client)

    async def fake_status(platform, session_id):
        return {"state": "pending", "account_id": account_id}

    monkeypatch.setattr("app.api.accounts.bot_login_status", fake_status)

    response = await client.get(f"/api/accounts/{account_id}/bot-login/sess-1")
    assert response.status_code == 200
    assert response.json()["state"] == "pending"

    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    assert account.meta == {}
    creds = json.loads(decrypt_secret(account.credential_enc))
    assert creds == {}


async def test_bot_login_poll_propagates_bot_error(client, monkeypatch):
    account_id = await _browser_account(client)

    async def fake_status(platform, session_id):
        raise AppError("bot_not_configured", "publisher-bot 未配置", 503)

    monkeypatch.setattr("app.api.accounts.bot_login_status", fake_status)

    response = await client.get(f"/api/accounts/{account_id}/bot-login/sess-1")
    assert response.status_code == 503
    assert response.json()["code"] == "bot_not_configured"


async def test_bot_session_check_returns_validity_and_syncs_meta(
    client, db_session, monkeypatch
):
    account_id = await _browser_account(client)

    async def fake_check(platform, account_id_value):
        assert platform == "xiaohongshu"
        return {"valid": True, "checked_at": "2026-12-01T00:00:00+00:00"}

    monkeypatch.setattr("app.api.accounts.bot_check_session", fake_check)

    response = await client.get(f"/api/accounts/{account_id}/bot-session")
    assert response.status_code == 200
    assert response.json() == {"valid": True, "checked_at": "2026-12-01T00:00:00+00:00"}

    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    assert account.meta["browser_enabled"] is True


async def test_bot_session_invalid_updates_meta_false(client, db_session, monkeypatch):
    account_id = await _browser_account(client)

    async def fake_check(platform, account_id_value):
        return {"valid": False, "checked_at": "2026-12-01T00:00:00+00:00"}

    monkeypatch.setattr("app.api.accounts.bot_check_session", fake_check)

    response = await client.get(f"/api/accounts/{account_id}/bot-session")
    assert response.status_code == 200
    assert response.json()["valid"] is False

    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    assert account.meta["browser_enabled"] is False


async def test_bot_login_unknown_account_returns_404(client, monkeypatch):
    async def fail_login(platform, account_id_value):
        raise AssertionError("不应调用 bot 登录")

    monkeypatch.setattr("app.api.accounts.bot_login", fail_login)

    response = await client.post(f"/api/accounts/{uuid.uuid4()}/bot-login")
    assert response.status_code == 404
