import uuid
from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db import get_session
from app.deps import get_current_user
from app.main import app
from app.models.audit import AuditLog
from app.models.base import DEFAULT_TENANT_ID
from app.models.settings import LLMProvider
from app.models.user import User
from app.security import decrypt_secret, encrypt_secret
from app.services.imagegen import load_imagegen_config

OTHER_TENANT_ID = "11111111-1111-1111-1111-111111111111"
SECRET_KEY = "sk-secret-key-123456"

PAYLOAD = {
    "base_url": "https://dashscope.aliyuncs.com",
    "api_key": SECRET_KEY,
    "model": "wanx2.1-t2i-plus",
}


@asynccontextmanager
async def _tenant_client(db_session, *, tenant_id=DEFAULT_TENANT_ID, role="owner"):
    fake = User(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        email=f"{role}-{tenant_id[:8]}@local",
        password_hash="x",
        display_name=role,
        role=role,
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    app.dependency_overrides[get_current_user] = lambda: fake
    app.dependency_overrides[get_session] = lambda: db_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_session, None)


async def test_imagegen_read_defaults_to_unconfigured(client):
    resp = await client.get("/api/settings/imagegen")
    assert resp.status_code == 200
    assert resp.json() == {"configured": False, "model": ""}


async def test_imagegen_member_can_read_but_not_write(db_session):
    async with _tenant_client(db_session, role="editor") as member:
        read = await member.get("/api/settings/imagegen")
        assert read.status_code == 200
        assert read.json() == {"configured": False, "model": ""}

        written = await member.put("/api/settings/imagegen", json=PAYLOAD)
        assert written.status_code == 403
        assert written.json()["code"] == "forbidden"


async def test_imagegen_roundtrip_masks_key(client, db_session):
    resp = await client.put("/api/settings/imagegen", json=PAYLOAD)
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "configured": True,
        "model": "wanx2.1-t2i-plus",
        "api_key_masked": "****3456",
    }
    assert SECRET_KEY not in resp.text

    # 只写不回显：成员再 GET 只能看到 configured/model，无任何密钥信息
    read = await client.get("/api/settings/imagegen")
    assert read.status_code == 200
    assert read.json() == {"configured": True, "model": "wanx2.1-t2i-plus"}

    # 密钥以密文落库，单行 kind="dashscope" 且不影响 LLM 默认网关
    row = (await db_session.execute(select(LLMProvider))).scalar_one()
    assert row.kind == "dashscope"
    assert row.name == "dashscope-image"
    assert row.is_default is False
    assert row.base_url == "https://dashscope.aliyuncs.com"
    assert row.api_key_enc != SECRET_KEY
    assert decrypt_secret(row.api_key_enc) == SECRET_KEY
    assert row.tiers == {"image": "wanx2.1-t2i-plus"}


async def test_imagegen_put_applies_defaults(client, db_session):
    resp = await client.put(
        "/api/settings/imagegen", json={"api_key": "sk-defaults-0001"}
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "configured": True,
        "model": "wanx2.1-t2i-turbo",
        "api_key_masked": "****0001",
    }

    config = await load_imagegen_config(db_session, DEFAULT_TENANT_ID)
    assert config is not None
    assert config.base_url == "https://dashscope.aliyuncs.com"
    assert config.model == "wanx2.1-t2i-turbo"
    assert config.api_key == "sk-defaults-0001"


async def test_imagegen_upsert_keeps_single_row(client, db_session):
    first = await client.put("/api/settings/imagegen", json=PAYLOAD)
    assert first.status_code == 200

    second = await client.put(
        "/api/settings/imagegen",
        json={"api_key": "sk-rotated-0002", "model": "wanx2.1-t2i-turbo"},
    )
    assert second.status_code == 200
    assert second.json()["model"] == "wanx2.1-t2i-turbo"

    rows = (await db_session.execute(select(LLMProvider))).scalars().all()
    assert len(rows) == 1
    assert rows[0].kind == "dashscope"
    assert rows[0].tiers == {"image": "wanx2.1-t2i-turbo"}
    assert decrypt_secret(rows[0].api_key_enc) == "sk-rotated-0002"


async def test_imagegen_put_rejects_bad_key(client):
    short = await client.put(
        "/api/settings/imagegen", json={**PAYLOAD, "api_key": "sk-9"}
    )
    assert short.status_code == 422
    assert SECRET_KEY not in short.text

    multibyte = await client.put(
        "/api/settings/imagegen", json={**PAYLOAD, "api_key": "密" * 16}
    )
    assert multibyte.status_code == 422
    assert "密" * 16 not in multibyte.text

    bad_url = await client.put(
        "/api/settings/imagegen", json={**PAYLOAD, "base_url": "dashscope.aliyuncs.com"}
    )
    assert bad_url.status_code == 422


async def test_imagegen_tenant_isolation(db_session):
    async with _tenant_client(db_session, tenant_id=DEFAULT_TENANT_ID) as owner_a:
        written = await owner_a.put("/api/settings/imagegen", json=PAYLOAD)
        assert written.status_code == 200

    async with _tenant_client(db_session, tenant_id=OTHER_TENANT_ID) as owner_b:
        read = await owner_b.get("/api/settings/imagegen")
        assert read.status_code == 200
        assert read.json() == {"configured": False, "model": ""}
        assert SECRET_KEY not in read.text

    rows = (await db_session.execute(select(LLMProvider))).scalars().all()
    assert [row.tenant_id for row in rows] == [DEFAULT_TENANT_ID]


async def test_imagegen_audit_detail_excludes_secret(client, db_session):
    resp = await client.put("/api/settings/imagegen", json=PAYLOAD)
    assert resp.status_code == 200

    events = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "settings.imagegen.update")
        )
    ).scalars().all()
    assert len(events) == 1
    detail = events[0].detail or {}
    assert set(detail) <= {"model", "base_url"}
    assert detail.get("model") == "wanx2.1-t2i-plus"
    assert detail.get("base_url") == "https://dashscope.aliyuncs.com"
    assert SECRET_KEY not in str(detail)
    assert SECRET_KEY not in (events[0].user_agent or "")

    row = (await db_session.execute(select(LLMProvider))).scalar_one()
    assert row.api_key_enc not in str(detail)


async def test_imagegen_corrupt_ciphertext_reports_unconfigured(client, db_session):
    corrupt = "not-a-valid-fernet-token"
    db_session.add(
        LLMProvider(
            tenant_id=DEFAULT_TENANT_ID,
            name="dashscope-image",
            kind="dashscope",
            base_url="https://dashscope.aliyuncs.com",
            api_key_enc=corrupt,
            tiers={"image": "wanx2.1-t2i-plus"},
            is_default=False,
        )
    )
    await db_session.commit()

    resp = await client.get("/api/settings/imagegen")
    assert resp.status_code == 200
    assert resp.json() == {"configured": False, "model": ""}
    assert corrupt not in resp.text


async def test_imagegen_row_hidden_from_providers_api(client, db_session):
    # kind="dashscope" 行是图像模型配置，不属于 LLM 提供商管理面
    resp = await client.put("/api/settings/imagegen", json=PAYLOAD)
    assert resp.status_code == 200

    row = (await db_session.execute(select(LLMProvider))).scalar_one()
    assert row.kind == "dashscope"

    listed = await client.get("/api/settings/providers")
    assert listed.status_code == 200
    assert listed.json() == []

    # 删除提供商接口不可触达该行：404 且配置仍在
    deleted = await client.delete(f"/api/settings/providers/{row.id}")
    assert deleted.status_code == 404
    assert (
        await db_session.execute(select(LLMProvider))
    ).scalar_one() is not None

    config = await load_imagegen_config(db_session, DEFAULT_TENANT_ID)
    assert config is not None
    assert config.api_key == SECRET_KEY


async def test_imagegen_put_survives_duplicate_rows(client, db_session):
    # 并发 PUT 双写遗留两行 dashscope 时，再次 PUT 不得 500（MultipleResultsFound）
    for i in range(2):
        db_session.add(
            LLMProvider(
                tenant_id=DEFAULT_TENANT_ID,
                name="dashscope-image",
                kind="dashscope",
                base_url="https://dashscope.aliyuncs.com",
                api_key_enc=encrypt_secret(f"sk-dup-{i:04d}"),
                tiers={"image": "wanx2.1-t2i-turbo"},
                is_default=False,
            )
        )
    await db_session.commit()

    resp = await client.put("/api/settings/imagegen", json=PAYLOAD)
    assert resp.status_code == 200
    assert resp.json()["model"] == "wanx2.1-t2i-plus"


async def test_load_imagegen_config_missing_returns_none(db_session):
    config = await load_imagegen_config(db_session, DEFAULT_TENANT_ID)
    assert config is None


async def test_load_imagegen_config_roundtrip(db_session):
    db_session.add(
        LLMProvider(
            tenant_id=DEFAULT_TENANT_ID,
            name="dashscope-image",
            kind="dashscope",
            base_url="",
            api_key_enc=encrypt_secret("sk-load-0003"),
            tiers={},
            is_default=False,
        )
    )
    await db_session.commit()

    config = await load_imagegen_config(db_session, DEFAULT_TENANT_ID)
    assert config is not None
    # base_url/tiers 缺省回落到默认常量
    assert config.base_url == "https://dashscope.aliyuncs.com"
    assert config.model == "wanx2.1-t2i-turbo"
    assert config.api_key == "sk-load-0003"
