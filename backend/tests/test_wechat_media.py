import httpx
import pytest
import respx
from httpx import Response

from app.publish.base import PublishError
from app.services.wechat_media import (
    MATERIAL_URL,
    _remote_source_blocked,
    replace_body_images,
    upload_image,
)

PNG = b"\x89PNGfake"
IMG_URL = "https://mmbiz.qpic.cn/mmbiz/abc.png"


def test_remote_source_blocked_matches_private_and_reserved():
    blocked = [
        "http://localhost/x.png",
        "http://LOCALHOST/x.png",
        "http://foo.localhost/x.png",
        "http://myhost.local/x.png",
        "http://127.0.0.1/x.png",
        "http://0.0.0.0/x.png",
        "http://10.1.2.3/x.png",
        "http://172.16.0.9/x.png",
        "http://172.31.255.1/x.png",
        "http://192.168.1.4/x.png",
        "http://169.254.1.1/x.png",
        "http://100.64.0.1/x.png",
        "http://192.0.2.1/x.png",
        "http://[::1]/x.png",
        "http://[fe80::1]/x.png",
        "http://[fc00::1]/x.png",
        "ftp://cdn.example.com/x.png",
        "file:///etc/passwd",
    ]
    for url in blocked:
        assert _remote_source_blocked(url), url
    allowed = [
        "https://mmbiz.qpic.cn/mmbiz/abc.png",
        "https://cdn.example.com/a.png",
        "http://8.8.8.8/x.png",
        "http://[2606:4700::6810:84e5]/x.png",
    ]
    for url in allowed:
        assert not _remote_source_blocked(url), url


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


class TrackingStorage(FakeStorage):
    def __init__(self, files: dict[str, bytes]):
        super().__init__(files)
        self.reads: list[str] = []

    def read_bytes(self, project_id: str, relpath: str) -> bytes:
        self.reads.append(relpath)
        return super().read_bytes(project_id, relpath)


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


@respx.mock
async def test_replace_body_images_rejects_private_host():
    # 内网 IP 字面量：不做任何抓取/上传，进入 failed
    html = '<p><img src="http://127.0.0.1/x.png" alt="x"></p>'
    fetch = respx.get("http://127.0.0.1/x.png").mock(
        return_value=Response(200, content=PNG, headers={"Content-Type": "image/png"})
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == ["http://127.0.0.1/x.png"]
    assert fetch.call_count == 0  # 从未发起抓取
    assert upload.call_count == 0
    assert 'src="http://127.0.0.1/x.png"' in new_html


@respx.mock
async def test_replace_body_images_rejects_numeric_ip_encodings():
    # 数字型 IP 字面量变体：OS 解析器会映射到 127.0.0.1 等，必须拒绝。
    # 127.000.000.001 连 httpx 都拒绝解析，故用正则路由断言从未发起抓取。
    blocked_urls = [
        "http://127.1/x.png",
        "http://2130706433/x.png",
        "http://0x7f000001/x.png",
        "http://127.000.000.001/x.png",
        "http://0x7f.0x0.0x0.0x1/x.png",
    ]
    for url in blocked_urls:
        assert _remote_source_blocked(url), url
    html = "".join(
        f'<p><img src="{url}" alt="i"></p>' for url in blocked_urls
    )
    fetch = respx.get(url__regex=r"^http://127\.1/x\.png$").mock(
        return_value=Response(200, content=PNG, headers={"Content-Type": "image/png"})
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == blocked_urls
    assert fetch.call_count == 0
    assert upload.call_count == 0
    assert new_html == html


@respx.mock
async def test_replace_body_images_rejects_non_image_content_type():
    # 公网主机返回 text/html（HTML 外泄场景）：拒绝并进 failed
    html = '<p><img src="https://cdn.example.com/page.png" alt="x"></p>'
    respx.get("https://cdn.example.com/page.png").mock(
        return_value=Response(
            200, content=b"<html>exfil</html>", headers={"Content-Type": "text/html"}
        )
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == ["https://cdn.example.com/page.png"]
    assert upload.call_count == 0
    assert 'src="https://cdn.example.com/page.png"' in new_html


@respx.mock
async def test_replace_body_images_rejects_oversized_download():
    # 超过 10 MiB 上限：拒绝并进 failed
    big = b"x" * (10 * 1024 * 1024 + 1)
    html = '<p><img src="https://cdn.example.com/big.png" alt="x"></p>'
    respx.get("https://cdn.example.com/big.png").mock(
        return_value=Response(200, content=big, headers={"Content-Type": "image/png"})
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == ["https://cdn.example.com/big.png"]
    assert upload.call_count == 0
    assert 'src="https://cdn.example.com/big.png"' in new_html


@respx.mock
async def test_replace_body_images_skips_wechat_hosted_urls():
    # 已是微信图床（mmbiz.qpic.cn）的 URL：不下载、不重传、不计入 unreplaced
    wechat_url = "https://mmbiz.qpic.cn/mmbiz/abc.png"
    plain_url = "https://cdn.example.com/a.png"
    html = (
        f'<p><img src="{wechat_url}" alt="wx"></p>'
        f'<p><img src="{plain_url}" alt="plain"></p>'
    )
    wechat_fetch = respx.get(wechat_url).mock(
        return_value=Response(200, content=PNG, headers={"Content-Type": "image/png"})
    )
    plain_fetch = respx.get(plain_url).mock(
        return_value=Response(200, content=PNG, headers={"Content-Type": "image/png"})
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == []
    assert wechat_fetch.call_count == 0  # 微信图床 URL 不发起请求
    assert plain_fetch.call_count == 1
    assert upload.call_count == 1  # 只处理普通图
    assert f'src="{wechat_url}"' in new_html  # 原样保留
    assert f'src="{plain_url}"' not in new_html
    assert IMG_URL in new_html


@respx.mock
async def test_replace_body_images_matches_src_not_first_single_quotes():
    # src 不是首个属性且用单引号：也要被识别与替换
    html = """<p><img alt="a" class="pic" src='https://cdn.example.com/a.png'></p>"""
    respx.get("https://cdn.example.com/a.png").mock(
        return_value=Response(200, content=PNG, headers={"Content-Type": "image/png"})
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == []
    assert upload.call_count == 1
    assert new_html == f"""<p><img alt="a" class="pic" src='{IMG_URL}'></p>"""


@respx.mock
async def test_replace_body_images_accepts_missing_content_type():
    # 部分 CDN 不回 Content-Type：视为可接受
    html = '<p><img src="https://cdn.example.com/a.png" alt="x"></p>'
    respx.get("https://cdn.example.com/a.png").mock(
        return_value=Response(200, content=PNG)
    )
    upload = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        new_html, failed = await replace_body_images(
            client, "T0", FakeStorage({}), "p1", html
        )
    assert failed == []
    assert upload.call_count == 1
    assert IMG_URL in new_html


@respx.mock
async def test_replace_body_images_uses_preloaded_asset_bytes():
    route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    ref = "nm-asset:7f4d3c2b-1a09-4b8c-9d7e-6f5a4b3c2d1e"
    html = f'<p>x</p><img src="{ref}" />'
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            FakeStorage({}),  # 项目存储里没有该文件
            "proj",
            html,
            asset_bytes={ref: PNG},
        )
    assert failed == []
    assert swapped == f'<p>x</p><img src="{IMG_URL}" />'
    assert route.call_count == 1


@respx.mock
async def test_replace_body_images_missing_asset_keeps_original():
    ref = "nm-asset:00000000-0000-4000-8000-000000000000"
    html = f'<img src="{ref}" />'
    tracking = TrackingStorage({})
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            tracking,
            "proj",
            html,
            asset_bytes={},
        )
    assert swapped == html
    assert failed == [ref]
    # 预加载缺失的素材不得回退项目存储
    assert tracking.reads == []


@respx.mock
async def test_replace_body_images_nm_asset_ref_is_case_insensitive():
    respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    canonical = "nm-asset:7f4d3c2b-1a09-4b8c-9d7e-6f5a4b3c2d1e"
    upper_ref = f"nm-asset:{canonical[len('nm-asset:'):].upper()}"
    html = f'<img src="{upper_ref}" />'
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            FakeStorage({}),
            "proj",
            html,
            asset_bytes={canonical: PNG},
        )
    assert failed == []
    assert IMG_URL in swapped
