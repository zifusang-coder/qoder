import httpx
import pytest
import respx
from httpx import Response

from app.publish.base import PublishError
from app.services.wechat_media import MATERIAL_URL, replace_body_images, upload_image

PNG = b"\x89PNGfake"
IMG_URL = "https://mmbiz.qpic.cn/mmbiz/abc.png"


@respx.mock
async def test_upload_image_posts_multipart():
    route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        result = await upload_image(client, "T0", filename="cover.png", data=PNG)
    assert result == {"media_id": "M1", "url": IMG_URL}
    request = route.calls.last.request
    assert "access_token=T0" in str(request.url)
    assert request.headers["content-type"].startswith("multipart/form-data")


@respx.mock
async def test_upload_image_error_raises_publish_error():
    respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"errcode": 40007, "errmsg": "invalid media"})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(PublishError) as exc_info:
            await upload_image(client, "T0", filename="cover.png", data=PNG)
    assert "40007" in str(exc_info.value)
    assert "T0" not in str(exc_info.value)


class FakeStorage:
    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def read_bytes(self, project_id: str, relpath: str) -> bytes:
        if relpath not in self.files:
            raise KeyError(relpath)
        return self.files[relpath]


@respx.mock
async def test_replace_body_images_dedup_and_local():
    html = (
        '<p><img src="images/a.png" alt="a"></p>'
        '<p><img src="https://cdn.example.com/a.png" alt="b"></p>'
        '<p><img src="images/b.png" alt="c"></p>'
        '<p><img src="data:image/png;base64,xxx" alt="d"></p>'
        '<p><img src="#anchor" alt="e"></p>'
    )
    # 本地 a.png 与 CDN a.png 内容相同 → sha256 去重只上传一次
    route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    respx.get("https://cdn.example.com/a.png").mock(return_value=Response(200, content=PNG))
    storage = FakeStorage({"images/a.png": PNG, "images/b.png": b"\x89PNGother"})
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", storage, "p1", html
        )
    assert failed == []
    assert route.call_count == 2  # a（去重后 1 次） + b（1 次）
    assert new_html.count(IMG_URL) == 3  # a 本地、a CDN、b 三处都替换
    assert 'src="images/a.png"' not in new_html
    assert 'src="https://cdn.example.com/a.png"' not in new_html
    assert 'src="images/b.png"' not in new_html
    # data: 与 # 源不触发上传、不被改写、不进 failed
    assert 'src="data:image/png;base64,xxx"' in new_html
    assert 'src="#anchor"' in new_html


@respx.mock
async def test_replace_body_images_failure_keeps_original():
    html = (
        '<p><img src="images/a.png" alt="a"></p>'
        '<p><img src="images/b.png" alt="c"></p>'
    )
    respx.post(MATERIAL_URL).mock(return_value=Response(500))
    storage = FakeStorage({"images/a.png": PNG, "images/b.png": b"\x89PNGother"})
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", storage, "p1", html
        )
    assert new_html == html  # 上传失败 → 保留原 html
    assert sorted(failed) == ["images/a.png", "images/b.png"]
