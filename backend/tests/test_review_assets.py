import uuid
from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.deps import get_current_user
from app.main import app
from app.models.user import User
from app.storage import LocalStorage, get_storage


def png(size=(5, 4)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (9, 9, 9)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def _review_setup(client) -> tuple[dict, str, str]:
    data = png()
    asset = (
        await client.post(
            "/api/assets", files={"file": ("cover.png", data, "image/png")}
        )
    ).json()
    project = (await client.post("/api/projects", json={"title": "素材审稿"})).json()
    body = f"第一段。\n![封面](nm-asset:{asset['id']})\n第二段。"
    content = (
        await client.post(
            f"/api/projects/{project['id']}/contents",
            json={"platform": "wechat", "title": "待审", "body": body},
        )
    ).json()
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 7},
        )
    ).json()
    return asset, share["token"], data


async def test_public_review_signs_and_serves_asset_refs(client):
    asset, token, data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    ref = f"nm-asset:{asset['id']}"
    assert page["files"][ref].startswith(f"/api/public/review/{token}/files?ref=")

    served = await client.get(page["files"][ref])
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    assert served.headers["referrer-policy"] == "no-referrer"
    assert served.content == data


async def test_public_review_asset_gone_after_soft_delete(client):
    asset, token, _data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    url = page["files"][f"nm-asset:{asset['id']}"]
    assert (await client.delete(f"/api/assets/{asset['id']}")).status_code == 204
    assert (await client.get(url)).status_code == 404


async def test_public_review_rejects_foreign_asset(client, tenant_factory):
    tenant = await tenant_factory(name="外租户")
    foreign_user = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email=f"owner-{tenant.slug}@local",
        password_hash="x",
        display_name="外租户",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    original = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: foreign_user
    try:
        foreign = (
            await client.post(
                "/api/assets", files={"file": ("x.png", png(), "image/png")}
            )
        ).json()
    finally:
        app.dependency_overrides[get_current_user] = original
    project = (await client.post("/api/projects", json={"title": "外租户素材"})).json()
    content = (
        await client.post(
            f"/api/projects/{project['id']}/contents",
            json={
                "platform": "wechat",
                "title": "待审",
                "body": f"![封面](nm-asset:{foreign['id']})",
            },
        )
    ).json()
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 7},
        )
    ).json()
    page = (await client.get(f"/api/public/review/{share['token']}")).json()
    url = page["files"][f"nm-asset:{foreign['id']}"]
    assert (await client.get(url)).status_code == 404


async def test_public_review_asset_ref_rejects_tampered_signature(client):
    asset, token, _data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    url = page["files"][f"nm-asset:{asset['id']}"]
    sigless, sig = url.rsplit("sig=", 1)
    tampered = f"{sigless}sig={'0' * len(sig)}"
    assert (await client.get(tampered)).status_code == 403
