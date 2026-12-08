import uuid
from io import BytesIO
from urllib.parse import unquote

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.deps import get_current_user
from app.main import app
from app.models.asset import Asset
from app.services.assets import MAX_ASSET_BYTES
from app.storage import LocalStorage, get_storage


def png(size=(4, 3)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (200, 30, 90)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def upload(client, *, filename="cover.png", data=None, **fields):
    return await client.post(
        "/api/assets",
        files={"file": (filename, data if data is not None else png(), "image/png")},
        data=fields,
    )


async def test_upload_image_returns_tags_and_signed_preview(client):
    resp = await upload(client, title="封面", tags="封面, 首图")
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "image"
    assert (body["width"], body["height"]) == (4, 3)
    assert body["tags"] == ["封面", "首图"]
    assert body["preview_url"].startswith("/api/assets/files/signed?asset=")
    assert body["thumb_url"].endswith("thumb=1")


async def test_upload_rejects_oversize_and_unsupported(client):
    too_big = await upload(
        client, filename="big.png", data=b"0" * (MAX_ASSET_BYTES + 1)
    )
    assert too_big.status_code == 413
    assert too_big.json()["code"] == "asset_too_large"

    svg = await upload(client, filename="cover.svg", data=b"<svg/>")
    assert svg.status_code == 415
    assert svg.json()["code"] == "asset_type_unsupported"

    fake = await upload(client, filename="fake.png", data=b"not-an-image")
    assert fake.status_code == 415


async def test_list_filters_by_tag_query_and_kind(client):
    await upload(client, title="产品图", tags="产品")
    await upload(client, title="活动图", tags="活动")

    by_tag = (await client.get("/api/assets?tag=产品")).json()
    assert by_tag["total"] == 1
    assert by_tag["items"][0]["title"] == "产品图"

    by_q = (await client.get("/api/assets?q=活动")).json()
    assert by_q["total"] == 1

    no_video = (await client.get("/api/assets?kind=video")).json()
    assert no_video["total"] == 0

    everything = (await client.get("/api/assets")).json()
    assert everything["total"] == 2
    assert everything["page_size"] == 24


async def test_patch_updates_title_and_tags(client):
    asset = (await upload(client, title="旧标题", tags="a")).json()
    resp = await client.patch(
        f"/api/assets/{asset['id']}", json={"title": "新标题", "tags": ["A", "a", "B"]}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "新标题"
    assert body["tags"] == ["a", "b"]


async def test_soft_delete_hides_asset(client):
    asset = (await upload(client, title="待删")).json()
    assert (await client.delete(f"/api/assets/{asset['id']}")).status_code == 204
    assert (await client.get("/api/assets")).json()["total"] == 0
    assert (
        await client.patch(f"/api/assets/{asset['id']}", json={"title": "x"})
    ).status_code == 404


async def test_usage_reports_size_and_kinds(client):
    await upload(client)
    await upload(client)
    usage = (await client.get("/api/assets/usage")).json()
    assert usage["count"] == 2
    assert usage["by_kind"] == {"image": 2}
    assert usage["total_size"] > 0


async def test_cross_tenant_asset_is_404(client, db_session):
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
    resp = await client.patch(f"/api/assets/{other.id}", json={"title": "hack"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "asset_not_found"


async def test_tag_filter_normalizes_case_and_space(client):
    await upload(client, title="品牌图", tags="Brand")
    by_tag = (await client.get("/api/assets?tag=BRAND")).json()
    assert by_tag["total"] == 1
    assert by_tag["items"][0]["title"] == "品牌图"


async def test_ref_usage_returns_contents_and_brand_kit_shape(client):
    asset = (await upload(client, title="引用图")).json()
    resp = await client.get(f"/api/assets/{asset['id']}/usage")
    assert resp.status_code == 200
    assert resp.json() == {
        "contents": [],
        "brand_kit": {"logo": False, "qr": False},
    }


async def test_signed_preview_url_serves_file_without_login(client):
    data = png()
    asset = (await upload(client, data=data)).json()
    app.dependency_overrides.pop(get_current_user, None)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as anon:
        resp = await anon.get(asset["preview_url"])
    assert resp.status_code == 200
    assert resp.content == data
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["x-content-type-options"] == "nosniff"


async def test_signed_url_rejects_bad_signature_and_expiry(client):
    asset = (await upload(client)).json()
    sigless, sig = asset["preview_url"].rsplit("sig=", 1)
    tampered = f"{sigless}sig={'0' * len(sig)}"
    assert (await client.get(tampered)).status_code == 403

    expired = f"/api/assets/files/signed?asset={asset['id']}&exp=1&sig=00"
    assert (await client.get(expired)).status_code == 403


async def test_signed_thumb_returns_jpeg(client):
    asset = (await upload(client)).json()
    resp = await client.get(asset["thumb_url"])
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.content.startswith(b"\xff\xd8")


async def test_authenticated_file_and_download(client):
    asset = (await upload(client)).json()
    served = await client.get(f"/api/assets/{asset['id']}/file")
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"

    download = await client.get(f"/api/assets/{asset['id']}/download")
    assert download.status_code == 200
    disposition = unquote(download.headers["content-disposition"])
    assert disposition.startswith("attachment;")
    assert "cover.png" in disposition


async def test_preview_urls_batch_maps_refs(client):
    asset = (await upload(client)).json()
    good = f"nm-asset:{asset['id']}"
    missing = f"nm-asset:{uuid.uuid4()}"
    resp = await client.post("/api/assets/preview-urls", json={"refs": [good, missing]})
    assert resp.status_code == 200
    urls = resp.json()["urls"]
    assert set(urls) == {good}
    assert urls[good].startswith("/api/assets/files/signed?asset=")


async def test_preview_urls_scope_to_tenant_and_skip_deleted(client, db_session):
    live = (await upload(client, title="本租户")).json()
    foreign = Asset(
        tenant_id="other",
        kind="image",
        title="别人的图",
        filename="x.png",
        mime="image/png",
        size=1,
        checksum="a" * 64,
        storage_key="assets/other/x.png",
    )
    db_session.add(foreign)
    await db_session.commit()
    deleted = (await upload(client, title="待删")).json()
    await client.delete(f"/api/assets/{deleted['id']}")

    refs = [
        f"nm-asset:{live['id']}",
        f"nm-asset:{foreign.id}",
        f"nm-asset:{deleted['id']}",
    ]
    resp = await client.post("/api/assets/preview-urls", json={"refs": refs})
    assert resp.status_code == 200
    assert set(resp.json()["urls"]) == {f"nm-asset:{live['id']}"}


async def test_file_endpoints_require_login(client):
    asset = (await upload(client)).json()
    app.dependency_overrides.pop(get_current_user, None)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as anon:
        assert (await anon.get(f"/api/assets/{asset['id']}/file")).status_code == 401
        assert (
            await anon.get(f"/api/assets/{asset['id']}/download")
        ).status_code == 401
        assert (
            await anon.post("/api/assets/preview-urls", json={"refs": ["nm-asset:x"]})
        ).status_code == 401


async def test_signed_url_hides_existence_for_unknown_malformed_and_deleted(client):
    unknown = f"/api/assets/files/signed?asset={uuid.uuid4()}&exp=9999999999&sig=00"
    malformed = "/api/assets/files/signed?asset=not-a-uuid&exp=9999999999&sig=00"
    asset = (await upload(client)).json()
    assert (await client.delete(f"/api/assets/{asset['id']}")).status_code == 204
    deleted = f"/api/assets/files/signed?asset={asset['id']}&exp=9999999999&sig=00"
    for url in (unknown, malformed, deleted):
        resp = await client.get(url)
        assert resp.status_code == 403
        assert resp.json()["code"] == "asset_signature_invalid"
        assert resp.json()["message"] == "素材链接无效或已过期"


async def test_upload_rejects_decompression_bomb_warning(client, monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    # 12x12 = 144 px: above MAX_IMAGE_PIXELS(100) but <= 2x, so Pillow warns
    resp = await upload(client, data=png(size=(12, 12)))
    assert resp.status_code == 415
    assert resp.json()["code"] == "asset_type_unsupported"
