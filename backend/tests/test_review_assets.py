from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.main import app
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
