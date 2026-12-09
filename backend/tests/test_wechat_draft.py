import json
import uuid

import respx
from httpx import Response
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishJob
from app.models.wechat import WechatTheme
from app.security import encrypt_secret
from app.services.wechat_render import render_wechat_html

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"
MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
FREEPUBLISH_SUBMIT = "https://api.weixin.qq.com/cgi-bin/freepublish/submit"
FREEPUBLISH_GET = "https://api.weixin.qq.com/cgi-bin/freepublish/get"


class _NoopStorage:
    """公众号发布适配器当前不读存储；占位实现满足类型即可。"""

    def read_media(self, *args, **kwargs):
        return b""

    def read_bytes(self, *args, **kwargs):
        return b""

MARKDOWN = "# 标题\n\n正文段落"
COVER_PATH = "images/cover.png"
CREDENTIAL = {"app_id": "wx123", "app_secret": "secret"}


async def _seed_job(
    db_session,
    *,
    account_id=None,
    platform="wechat",
    body=MARKDOWN,
    meta=None,
):
    # sqlite 会话开了外键：必须先落真实的 Project/Content/ContentVersion 行
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="P")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform=platform,
        title="标题",
    )
    db_session.add(content)
    await db_session.flush()
    version = ContentVersion(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        version=1,
        title="标题",
        body=body,
        meta=meta if meta is not None else {"cover": COVER_PATH},
    )
    db_session.add(version)
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        content_version=1,
        platform=platform,
        account_id=account_id,
        status="draft",
        idempotency_key=f"{content.id}:1:{platform}:{account_id or '-'}",
    )
    db_session.add(job)
    await db_session.commit()
    return job


async def _seed_account(db_session, *, meta=None):
    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name=f"草稿号-{respx.__version__}",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta=meta if meta is not None else {"author": "作者甲"},
    )
    db_session.add(account)
    await db_session.commit()
    return account


def _draft_requests():
    # 遍历 respx.calls 找到 draft/add 请求（get_call(函数) 过滤不直观，弃用）
    return [
        call
        for call in respx.calls
        if str(call.request.url).startswith(DRAFT_URL)
    ]


def _mock_wechat_ok():
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    material_route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "THUMB", "url": "https://x/1.png"})
    )
    draft_route = respx.post(DRAFT_URL).mock(
        return_value=Response(200, json={"media_id": "DRAFT1"})
    )
    return material_route, draft_route


# --- render -----------------------------------------------------------------


def test_render_wechat_html_default_tokens():
    html = render_wechat_html(MARKDOWN, {})
    assert "<h1" in html
    assert "font-size:15px" in html
    assert "color:#111827" in html  # heading
    assert html.startswith("<section")
    assert (
        'style="margin:32px 0 16px;font-size:24px;font-weight:700;'
        'line-height:1.4;color:#111827;"' in html
    )


def test_render_wechat_html_custom_tokens():
    html = render_wechat_html(
        MARKDOWN,
        {"fontSize": "17px", "lineHeight": "2", "color": "#0f172a", "headingColor": "#0f766e"},
    )
    assert "font-size:17px" in html
    assert "color:#0f766e" in html


# --- endpoint ---------------------------------------------------------------


@respx.mock
async def test_wechat_draft_endpoint(client, db_session, tmp_path):
    from app.main import app
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id)
    content = (
        await db_session.execute(
            select(Content).where(Content.id == job.content_id)
        )
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, draft_route = _mock_wechat_ok()

        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert resp.json()["external_id"] == "DRAFT1"

        # 取 draft/add 请求体断言
        requests = _draft_requests()
        assert len(requests) == 1
        assert draft_route.call_count == 1
        assert material_route.call_count == 1  # 封面上传
        article = json.loads(requests[0].request.content)["articles"][0]
        assert article["title"] == "标题"
        assert article["thumb_media_id"] == "THUMB"
        assert "font-size:15px" in article["content"]
        assert article["content"].startswith("<section")
        assert article["author"] == "作者甲"

        job_id = job.id
        db_session.expire_all()
        stored = (
            await db_session.execute(
                select(PublishJob).where(PublishJob.id == job_id)
            )
        ).scalar_one()
        assert stored.external_id == "DRAFT1"
        assert stored.status == "draft"  # 一键草稿不改任务状态
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_token_failure_returns_502(client, db_session):
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id)
    respx.post(TOKEN_URL).mock(
        return_value=Response(
            200,
            json={"errcode": 40164, "errmsg": "invalid ip 1.2.3.4, not in whitelist"},
        )
    )

    resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
    assert resp.status_code == 502
    assert resp.json()["code"] == "publish_failed"
    assert "1.2.3.4" not in resp.json()["message"]
    assert _draft_requests() == []


@respx.mock
async def test_wechat_draft_with_theme_tokens(client, db_session, tmp_path):
    from app.main import app
    from app.storage import LocalStorage, get_storage

    theme = WechatTheme(
        tenant_id=DEFAULT_TENANT_ID,
        name="青绿主题",
        tokens={"fontSize": "17px", "headingColor": "#0f766e"},
    )
    db_session.add(theme)
    await db_session.commit()

    storage = LocalStorage(tmp_path)
    account = await _seed_account(db_session, meta={"author": "作者甲", "thumb_media_id": "T0"})
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        _, draft_route = _mock_wechat_ok()

        resp = await client.post(
            f"/api/publish/jobs/{job.id}/wechat-draft", json={"theme_id": str(theme.id)}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["external_id"] == "DRAFT1"
        assert draft_route.call_count == 1

        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "font-size:17px" in article["content"]
        assert "color:#0f766e" in article["content"]
        assert "font-size:15px" not in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_unknown_theme_returns_404(client, db_session):
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id)

    resp = await client.post(
        f"/api/publish/jobs/{job.id}/wechat-draft",
        json={"theme_id": "00000000-0000-0000-0000-0000000000ff"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    assert _draft_requests() == []


@respx.mock
async def test_wechat_draft_non_wechat_platform_returns_409(client, db_session):
    job = await _seed_job(db_session, platform="xiaohongshu")

    resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
    assert resp.status_code == 409
    assert resp.json()["code"] == "platform_mismatch"


@respx.mock
async def test_wechat_draft_without_account_returns_409(client, db_session):
    job = await _seed_job(db_session, account_id=None)

    resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
    assert resp.status_code == 409
    assert resp.json()["code"] == "account_missing"


@respx.mock
async def test_wechat_draft_neither_cover_nor_thumb_returns_409(client, db_session, tmp_path):
    from app.main import app
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    account = await _seed_account(db_session, meta={})
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        draft_route = respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )

        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 409
        body = resp.json()
        assert body["code"] == "account_misconfigured"
        assert "封面" in body["message"]
        assert draft_route.call_count == 0
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_errcode_returns_502(client, db_session, tmp_path):
    from app.main import app
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    account = await _seed_account(
        db_session, meta={"author": "作者甲", "thumb_media_id": "T0"}
    )
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"errcode": 45009, "errmsg": "reach limit"})
        )

        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 502
        body = resp.json()
        assert body["code"] == "publish_failed"
        assert "45009" in body["message"]
        assert "T0" not in resp.text
        assert "secret" not in resp.text

        job_id = job.id
        db_session.expire_all()
        stored = (
            await db_session.execute(
                select(PublishJob).where(PublishJob.id == job_id)
            )
        ).scalar_one()
        assert stored.external_id == ""
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_swaps_library_asset_images(client, db_session, tmp_path):
    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="素材图",
        filename="asset1.png",
        mime="image/png",
        size=len(png),
        checksum="d" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "asset1.png", png),
    )
    db_session.add(asset)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{asset.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        # 正文素材先上传，封面上传在后
        material_route = respx.post(MATERIAL_URL).mock(
            side_effect=[
                Response(
                    200, json={"media_id": "M1", "url": "https://x/asset.png"}
                ),
                Response(
                    200, json={"media_id": "THUMB", "url": "https://x/cover.png"}
                ),
            ]
        )
        respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 2  # 正文素材 + 封面各一次
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "https://x/asset.png" in article["content"]
        assert "https://x/cover.png" not in article["content"]
        assert "nm-asset:" not in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_skips_deleted_asset_images(client, db_session, tmp_path):
    from datetime import UTC, datetime

    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="已删素材",
        filename="gone.png",
        mime="image/png",
        size=len(png),
        checksum="e" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "gone.png", png),
        deleted_at=datetime.now(UTC),
    )
    db_session.add(asset)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{asset.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, _draft_route = _mock_wechat_ok()
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 1  # 仅封面，软删素材未上传
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "nm-asset:" in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_ignores_foreign_tenant_asset(client, db_session, tmp_path):
    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    class _LooseStorage(LocalStorage):
        # 绕过 assets/<tenant>/ 前缀校验：没有租户过滤时这里会读出字节
        def read_asset(self, tenant_id: str, storage_key: str) -> bytes:
            return b"\x89PNGfake"

    storage = _LooseStorage(tmp_path)
    png = b"\x89PNGfake"
    foreign = Asset(
        tenant_id="tenant-b",
        kind="image",
        title="外租户素材",
        filename="foreign.png",
        mime="image/png",
        size=len(png),
        checksum="f" * 64,
        storage_key="assets/tenant-b/foreign.png",
    )
    db_session.add(foreign)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{foreign.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, _draft_route = _mock_wechat_ok()
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 1  # 仅封面，外租户素材未上传
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "nm-asset:" in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_audit_records_unreplaced_count(client, db_session, tmp_path):
    from app.main import app
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    account = await _seed_account(db_session)
    missing = f"nm-asset:{uuid.uuid4()}"
    job = await _seed_job(
        db_session, account_id=account.id, body=f"# 标题\n\n![图]({missing})"
    )
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        _mock_wechat_ok()
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        db_session.expire_all()
        log = (
            await db_session.execute(
                select(AuditLog).where(AuditLog.action == "publish.wechat.draft")
            )
        ).scalar_one()
        assert log.detail["unreplaced"] == 1
    finally:
        app.dependency_overrides.pop(get_storage, None)


# --- freepublish ------------------------------------------------------------


def _freepublish_mocks():
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    submit_route = respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"publish_id": 1001})
    )
    get_route = respx.post(FREEPUBLISH_GET).mock(
        return_value=Response(
            200,
            json={
                "publish_id": "1001",
                "publish_status": 0,
                "article_id": "A1",
                "article_detail": {
                    "count": 1,
                    "item": [{"idx": 1, "article_url": "https://mp/1"}],
                },
                "msg_data_id": "MD1",
            },
        )
    )
    return submit_route, get_route


def _content():
    from app.publish.base import PublishContent

    return PublishContent(
        project_id=str(uuid.uuid4()), title="标题", body="# 正文", kind="article"
    )


@respx.mock
async def test_publish_freepublish_returns_publish_info():
    from app.models.publish import PlatformAccount
    from app.publish.wechat import WeChatMPAdapter

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="发布号",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    submit_route, get_route = _freepublish_mocks()
    result = await WeChatMPAdapter().publish(
        account=account, content=_content(), storage=_NoopStorage()
    )
    assert result.external_id == "1001"
    assert result.url == "https://mp/1"
    assert result.raw["msg_data_id"] == "MD1"
    assert result.raw["media_id"] == "M1"
    assert submit_route.call_count == 1
    assert get_route.call_count == 1
    assert b'"media_id":"M1"' in submit_route.calls[0].request.content.replace(b" ", b"")

    # 默认 draft 模式不调用发布接口
    account.meta = {"thumb_media_id": "t"}
    result = await WeChatMPAdapter().publish(
        account=account, content=_content(), storage=_NoopStorage()
    )
    assert result.external_id == "M1"
    assert result.url == ""
    assert submit_route.call_count == 1


@respx.mock
async def test_publish_freepublish_polls_until_success(monkeypatch):
    from app.models.publish import PlatformAccount
    from app.publish.wechat import WeChatMPAdapter

    sleeps: list[float] = []

    async def _sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("app.publish.wechat.asyncio.sleep", _sleep)
    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="发布号",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"publish_id": "1002"})
    )
    get_route = respx.post(FREEPUBLISH_GET).mock(
        side_effect=[
            Response(200, json={"publish_id": "1002", "publish_status": 1}),
            Response(200, json={"publish_id": "1002", "publish_status": 2}),
            Response(
                200,
                json={
                    "publish_id": "1002",
                    "publish_status": 0,
                    "article_detail": {"item": [{"article_url": "https://mp/2"}]},
                },
            ),
        ]
    )
    result = await WeChatMPAdapter().publish(
        account=account, content=_content(), storage=_NoopStorage()
    )
    assert result.external_id == "1002"
    assert result.url == "https://mp/2"
    assert get_route.call_count == 3
    assert sleeps == [2.0, 2.0]


@respx.mock
async def test_publish_freepublish_poll_timeout_raises_sanitized(monkeypatch):
    import pytest

    from app.models.publish import PlatformAccount
    from app.publish.base import PublishError
    from app.publish.wechat import WeChatMPAdapter

    async def _sleep(_seconds):
        return None

    monkeypatch.setattr("app.publish.wechat.asyncio.sleep", _sleep)
    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="发布号",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"publish_id": "1003"})
    )
    get_route = respx.post(FREEPUBLISH_GET).mock(
        return_value=Response(200, json={"publish_id": "1003", "publish_status": 1})
    )
    with pytest.raises(PublishError) as exc:
        await WeChatMPAdapter().publish(
            account=account, content=_content(), storage=_NoopStorage()
        )
    assert "超时" in str(exc.value)
    assert "T0" not in str(exc.value)
    assert "weixin" not in str(exc.value)
    assert get_route.call_count == 5


@respx.mock
async def test_publish_freepublish_failed_status_raises(monkeypatch):
    import pytest

    from app.models.publish import PlatformAccount
    from app.publish.base import PublishError
    from app.publish.wechat import WeChatMPAdapter

    async def _sleep(_seconds):
        return None

    monkeypatch.setattr("app.publish.wechat.asyncio.sleep", _sleep)
    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="发布号",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"publish_id": "1004"})
    )
    respx.post(FREEPUBLISH_GET).mock(
        return_value=Response(200, json={"publish_id": "1004", "publish_status": 3})
    )
    with pytest.raises(PublishError) as exc:
        await WeChatMPAdapter().publish(
            account=account, content=_content(), storage=_NoopStorage()
        )
    assert "publish_status=3" in str(exc.value)
    assert "T0" not in str(exc.value)


@respx.mock
async def test_publish_freepublish_submit_error_raises(monkeypatch):
    import pytest

    from app.models.publish import PlatformAccount
    from app.publish.base import PublishError
    from app.publish.wechat import WeChatMPAdapter

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="发布号",
        credential_enc=encrypt_secret(json.dumps(CREDENTIAL)),
        status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"errcode": 45009, "errmsg": "limit"})
    )
    get_route = respx.post(FREEPUBLISH_GET).mock(
        return_value=Response(200, json={"publish_status": 0})
    )
    with pytest.raises(PublishError) as exc:
        await WeChatMPAdapter().publish(
            account=account, content=_content(), storage=_NoopStorage()
        )
    assert "45009" in str(exc.value)
    assert "T0" not in str(exc.value)
    assert get_route.call_count == 0
