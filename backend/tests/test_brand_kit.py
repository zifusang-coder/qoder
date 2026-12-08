import uuid
from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.deps import get_current_user
from app.main import app
from app.models.base import DEFAULT_TENANT_ID
from app.models.user import User
from app.storage import LocalStorage, get_storage


def png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (2, 2), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def _image_asset(client) -> dict:
    resp = await client.post(
        "/api/assets", files={"file": ("logo.png", png(), "image/png")}
    )
    return resp.json()


async def test_brand_kit_defaults_to_empty(client):
    resp = await client.get("/api/brand-kit")
    assert resp.status_code == 200
    assert resp.json() == {
        "logo_asset_id": None,
        "qr_asset_id": None,
        "colors": [],
        "fonts": [],
        "updated_by": "",
    }


async def test_put_then_get_brand_kit(client):
    asset = await _image_asset(client)
    payload = {
        "logo_asset_id": asset["id"],
        "qr_asset_id": None,
        "colors": [{"name": "主色", "hex": "#2563EB"}],
        "fonts": [{"role": "title", "family": "Source Han Sans"}],
    }
    resp = await client.put("/api/brand-kit", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["logo_asset_id"] == asset["id"]
    assert body["colors"][0]["hex"] == "#2563EB"
    again = (await client.get("/api/brand-kit")).json()
    assert again["fonts"][0]["role"] == "title"
    assert again["updated_by"]


async def test_put_rejects_bad_color_and_foreign_asset(client):
    bad = await client.put(
        "/api/brand-kit", json={"colors": [{"name": "x", "hex": "blue"}]}
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_brand_kit"

    foreign = await client.put(
        "/api/brand-kit", json={"logo_asset_id": str(uuid.uuid4())}
    )
    assert foreign.status_code == 404
    assert foreign.json()["code"] == "asset_not_found"


async def test_viewer_cannot_update_brand_kit(client):
    original = app.dependency_overrides[get_current_user]
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.put("/api/brand-kit", json={"colors": []})
        assert resp.status_code == 403
        assert (await client.get("/api/brand-kit")).status_code == 200
    finally:
        app.dependency_overrides[get_current_user] = original
