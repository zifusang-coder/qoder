import uuid
from datetime import UTC, datetime
from io import BytesIO

import pytest_asyncio
from PIL import Image
from sqlalchemy import func, select

from app.api import projects as projects_api
from app.main import app
from app.models.asset import Asset, ContentAssetRef
from app.models.base import DEFAULT_TENANT_ID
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


async def _upload(client) -> dict:
    resp = await client.post(
        "/api/assets", files={"file": ("cover.png", png(), "image/png")}
    )
    return resp.json()


async def _content(client, body: str) -> dict:
    project = (await client.post("/api/projects", json={"title": "素材引用"})).json()
    resp = await client.post(
        f"/api/projects/{project['id']}/contents",
        json={"platform": "wechat", "title": "引用", "body": body},
    )
    return resp.json()


async def test_content_creation_records_asset_ref(client):
    asset = await _upload(client)
    content = await _content(client, f"你好\n![封面](nm-asset:{asset['id']})")
    usage = (await client.get(f"/api/assets/{asset['id']}/usage")).json()
    assert usage["contents"] == [{"id": content["id"], "title": "引用", "version": 1}]
    assert usage["brand_kit"] == {"logo": False, "qr": False}


async def test_new_version_advances_ref_version(client):
    asset = await _upload(client)
    content = await _content(client, f"![封面](nm-asset:{asset['id']})")
    resp = await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "引用", "body": f"改稿\n![封面](nm-asset:{asset['id']})"},
    )
    assert resp.status_code == 201
    usage = (await client.get(f"/api/assets/{asset['id']}/usage")).json()
    assert usage["contents"][0]["version"] == 2


async def test_unknown_and_foreign_refs_are_ignored(client, db_session):
    other = Asset(
        tenant_id="other",
        kind="image",
        title="别人的图",
        filename="x.png",
        mime="image/png",
        size=1,
        checksum="a" * 64,
        storage_key="assets/other/x.png",
    )
    db_session.add(other)
    await db_session.commit()
    unknown = uuid.uuid4()
    await _content(client, f"![a](nm-asset:{unknown})\n![b](nm-asset:{other.id})")
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_deleted_asset_ref_is_ignored(client, db_session):
    deleted = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="已删",
        filename="old.png",
        mime="image/png",
        size=1,
        checksum="d" * 64,
        storage_key="assets/default/old.png",
        deleted_at=datetime.now(UTC),
    )
    db_session.add(deleted)
    await db_session.commit()
    await _content(client, f"![旧图](nm-asset:{deleted.id})")
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_version_conflict_with_refs_returns_409(client, db_session, monkeypatch):
    asset = await _upload(client)
    content = await _content(client, "初稿")

    async def fake_next_version(session, content_id):
        return 1

    monkeypatch.setattr(projects_api, "_next_version", fake_next_version)
    conflict = await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "重复版本", "body": f"![封面](nm-asset:{asset['id']})"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "version_conflict"
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_content_delete_cascades_refs(client, db_session):
    asset = await _upload(client)
    content = await _content(client, f"![封面](nm-asset:{asset['id']})")
    before = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert before == 1
    assert (await client.delete(f"/api/contents/{content['id']}")).status_code == 204
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0
