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


def test_render_default_output_unchanged():
    html = render_wechat_html("# 标题\n\n正文", {})
    assert "text-indent" not in html
    assert "box-shadow" not in html
    assert "扫码关注" not in html


def test_render_default_prose_is_byte_identical():
    # 约束口径：纯正文（无表格/代码块/独立图片/分割线）逐字节一致；
    # 非正文元素按清洗后字节锁定（见下方 test_render_default_elements_snapshot）。
    sample = (
        "# 标题\n\n正文**加粗**与*斜体*，[链接](https://example.com)。"
        "\n\n## 二级\n\n- 一\n- 二\n\n> 引用"
    )
    expected = (
        '<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;">'
        '<h1 style="margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:#111827;">标题</h1>\n'
        '<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;">正文<strong>加粗</strong>与<em>斜体</em>，<a href="https://example.com" style="color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;">链接</a>。</p>\n'
        '<h2 style="margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:#111827;">二级</h2>\n'
        '<ul style="margin:0 0 16px;padding-left:22px;">\n'
        '<li style="margin:0 0 8px;font-size:15px;line-height:1.85;color:#374151;">一</li>\n'
        '<li style="margin:0 0 8px;font-size:15px;line-height:1.85;color:#374151;">二</li>\n'
        '</ul>\n'
        '<blockquote style="margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:#f8fafc;color:#475569;">\n'
        '<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;">引用</p>\n'
        '</blockquote></section>'
    )
    assert render_wechat_html(sample, {}) == expected


def test_render_default_elements_snapshot():
    # 非正文元素按清洗后新字节锁定：表格保留结构、code 保留 language class、
    # img/hr 为合法 HTML（不再出现旧的 "/ style" 畸形输出）。
    sample = (
        "![图](https://example.com/a.png)\n\n"
        "---\n\n"
        "```python\nprint(1)\n```\n\n"
        "| A | B |\n| --- | --- |\n| 1 | 2 |"
    )
    expected = (
        '<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;">'
        '<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;">'
        '<img alt="图" src="https://example.com/a.png" style="display:block;max-width:100%;'
        'height:auto;margin:16px auto;border-radius:8px;"></p>\n'
        '<hr style="border:none;border-top:1px solid #e5e7eb;margin:24px 0;">\n'
        '<pre style="margin:0 0 16px;padding:14px 16px;background:#f3f4f6;border-radius:8px;'
        'overflow-x:auto;font-size:13px;line-height:1.6;">'
        '<code class="language-python" style="font-family:Menlo,Consolas,monospace;'
        'font-size:13px;background:#f3f4f6;padding:2px 5px;border-radius:4px;color:#be185d;">'
        "print(1)\n</code></pre>\n"
        "<table>\n<thead>\n<tr>\n<th>A</th>\n<th>B</th>\n</tr>\n</thead>\n"
        "<tbody>\n<tr>\n<td>1</td>\n<td>2</td>\n</tr>\n</tbody>\n</table></section>"
    )
    html = render_wechat_html(sample, {})
    assert html == expected
    # 结构断言：表格不退化、语言 class 保留
    assert "<table>" in html
    assert "<tr>" in html
    assert "<td>" in html
    assert 'class="language-python"' in html
    # img/hr 合法：无 void 标签自闭合斜杠残留
    assert ' / style=' not in html
    assert html.count("<img ") == 1 and html.count("<hr ") == 1
    assert 'style="display:block;max-width:100%;' in html


def test_render_sanitizer_rejects_unsafe_urls_and_foreign_classes():
    from app.services.wechat_render import sanitize_wechat_html

    html = sanitize_wechat_html(
        '<a href="//evil.example/x">协议相对</a>'
        '<img src="//evil.example/a.png">'
        '<a href="https://x/\x01">控制字符</a>'
        '<a href="nm-asset:abc">链接不能用素材前缀</a>'
        '<img src="nm-asset:abc">'
        '<code class="language-python">ok</code>'
        '<code class="language-c++">ok</code>'
        '<code class="evil">no</code>'
        '<pre class="language-js">ok</pre>'
        '<pre class="language-"><bad></pre>'
    )
    assert 'href="//evil.example/x"' not in html
    assert 'src="//evil.example/a.png"' not in html
    assert "控制字符" in html
    assert 'href="https://x/\x01"' not in html
    assert 'href="nm-asset:abc"' not in html
    assert 'src="nm-asset:abc"' in html
    assert 'class="language-python"' in html
    assert 'class="language-c++"' in html
    assert 'class="evil"' not in html
    assert 'class="language-js"' in html
    assert 'class="language-"' not in html


def test_render_new_style_tokens_inject_only_when_non_default():
    default = render_wechat_html("正文", {})
    assert "margin:0 0 16px;" in default

    spaced = render_wechat_html(
        "正文", {"paragraphSpacing": "24px", "firstLineIndent": "2em"}
    )
    assert "margin:0 0 24px;" in spaced
    assert "text-indent:2em;" in spaced

    card = render_wechat_html("> 引用", {"blockquoteStyle": "card"})
    assert "border-left" not in card
    assert "border-radius:8px;" in card
    assert "border-left:3px solid #93c5fd;" in render_wechat_html("> 引用", {})

    dashed = render_wechat_html("---", {"dividerStyle": "dashed"})
    assert "border-top:1px dashed #cbd5e1;" in dashed
    none = render_wechat_html("---", {"dividerStyle": "none"})
    assert "border:none;margin:24px 0;" in none
    assert "border-top:1px solid #e5e7eb;" in render_wechat_html("---", {})

    styled = render_wechat_html(
        "![图](https://x/1.png)\n\n*图注*",
        {"imageShadow": "soft", "captionFontSize": "13px", "captionColor": "#64748b"},
    )
    assert "box-shadow:0 4px 14px rgba(15,23,42,0.12);" in styled
    assert "font-size:13px;color:#64748b;" in styled


def test_render_sanitizes_raw_html_and_components():
    html = render_wechat_html(
        "<script>alert(1)</script>\n\n<img src=\"javascript:alert(1)\">\n\n正文",
        {},
    )
    assert "<script" not in html
    assert "javascript:" not in html
    assert "正文" in html


def test_render_strips_event_handlers_and_dangerous_blocks():
    from app.services.wechat_render import sanitize_wechat_html

    html = render_wechat_html(
        '<a href="javascript:alert(1)" onclick="x()">x</a>\n\n'
        '<img src="https://x/a.png" onerror="alert(1)">\n\n'
        '<iframe src="https://evil"></iframe>',
        {},
    )
    assert "onclick" not in html
    assert "onerror" not in html
    assert "<iframe" not in html
    assert 'src="https://x/a.png"' in html

    stripped = sanitize_wechat_html(
        '<style>body{}</style><p onclick="x">ok</p><!-- c -->'
    )
    assert "<style" not in stripped
    assert "onclick" not in stripped
    assert "<!--" not in stripped
    assert "<p>ok</p>" in stripped


def test_render_keeps_nm_asset_images():
    asset_id = str(uuid.uuid4())
    html = render_wechat_html(f"![素材](nm-asset:{asset_id})", {})
    assert f'src="nm-asset:{asset_id}"' in html


def test_render_components_with_qr():
    html = render_wechat_html(
        "正文",
        {
            "followGuide": "on",
            "followGuideText": "新媒体研究所",
            "showQr": "on",
            "showRelatedPosts": "on",
            "relatedPostsTitle": "往期推荐",
        },
        qr_url="https://mmbiz.qpic.cn/qr.png",
    )
    assert "新媒体研究所" in html
    assert "https://mmbiz.qpic.cn/qr.png" in html
    assert "往期推荐" in html


def test_render_components_off_by_default_and_qr_requires_http():
    assert "扫码关注" not in render_wechat_html("正文", {})
    unsafe = render_wechat_html(
        "正文", {"showQr": "on"}, qr_url="javascript:alert(1)"
    )
    assert "javascript:" not in unsafe
    assert "扫码关注" not in unsafe


def test_render_escapes_component_text_tokens():
    html = render_wechat_html(
        "正文",
        {
            "followGuide": "on",
            "followGuideText": "<script>alert(1)</script>",
            "showRelatedPosts": "on",
            "relatedPostsTitle": "<img src=x onerror=alert(1)>",
        },
        qr_url="https://mmbiz.qpic.cn/qr.png",
    )
    assert "<script" not in html
    assert "&lt;script&gt;" in html
    assert "<img src=x" not in html
    assert "&lt;img src=x" in html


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
async def test_wechat_draft_uploads_brand_kit_qr(client, db_session, tmp_path):
    from app.main import app
    from app.models.asset import Asset, BrandKit
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    qr_asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="二维码",
        filename="qr.png",
        mime="image/png",
        size=len(png),
        checksum="a" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "qr.png", png),
    )
    db_session.add(qr_asset)
    await db_session.flush()
    db_session.add(
        BrandKit(tenant_id=DEFAULT_TENANT_ID, qr_asset_id=qr_asset.id)
    )
    theme = WechatTheme(
        tenant_id=DEFAULT_TENANT_ID, name="二维码主题", tokens={"showQr": "on"}
    )
    db_session.add(theme)
    await db_session.commit()

    account = await _seed_account(
        db_session, meta={"author": "作者甲", "thumb_media_id": "T0"}
    )
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        material_route = respx.post(MATERIAL_URL).mock(
            return_value=Response(
                200,
                json={"media_id": "QR", "url": "https://mmbiz.qpic.cn/qr.png"},
            )
        )
        # 二维码已是微信图床 URL：replace_body_images 会直接跳过，不再回源
        qr_fetch = respx.get("https://mmbiz.qpic.cn/qr.png").mock(
            return_value=Response(404)
        )
        respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )

        resp = await client.post(
            f"/api/publish/jobs/{job.id}/wechat-draft",
            json={"theme_id": str(theme.id)},
        )
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 1  # 仅二维码（封面走 thumb_media_id）
        assert qr_fetch.call_count == 0  # 微信图床 URL 不再二次回源
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "扫码关注" in article["content"]
        assert "https://mmbiz.qpic.cn/qr.png" in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_qr_upload_failure_still_creates_draft(
    client, db_session, tmp_path, caplog
):
    from app.main import app
    from app.models.asset import Asset, BrandKit
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    qr_asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="二维码",
        filename="qr.png",
        mime="image/png",
        size=len(png),
        checksum="b" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "qr.png", png),
    )
    db_session.add(qr_asset)
    await db_session.flush()
    db_session.add(
        BrandKit(tenant_id=DEFAULT_TENANT_ID, qr_asset_id=qr_asset.id)
    )
    theme = WechatTheme(
        tenant_id=DEFAULT_TENANT_ID, name="二维码主题", tokens={"showQr": "on"}
    )
    db_session.add(theme)
    await db_session.commit()

    account = await _seed_account(
        db_session, meta={"author": "作者甲", "thumb_media_id": "T0"}
    )
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        material_route = respx.post(MATERIAL_URL).mock(
            return_value=Response(
                200, json={"errcode": 40001, "errmsg": "invalid credential"}
            )
        )
        draft_route = respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )

        with caplog.at_level("WARNING", logger="app.api.publish"):
            resp = await client.post(
                f"/api/publish/jobs/{job.id}/wechat-draft",
                json={"theme_id": str(theme.id)},
            )
        assert resp.status_code == 200, resp.text
        assert draft_route.call_count == 1
        assert material_route.call_count == 1  # 二维码上传失败后不重试
        # 只记录异常类型，不落 token/secret/错误详情
        qr_logs = [r.getMessage() for r in caplog.records if r.name == "app.api.publish"]
        assert qr_logs == ["wechat qr upload skipped (PublishError)"]
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "扫码关注" not in article["content"]
        assert "mmbiz.qpic.cn" not in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_qr_skips_missing_asset(client, db_session, tmp_path):
    from datetime import UTC, datetime

    from app.main import app
    from app.models.asset import Asset, BrandKit
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    qr_asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="已删二维码",
        filename="qr-gone.png",
        mime="image/png",
        size=len(png),
        checksum="c" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "qr-gone.png", png),
        deleted_at=datetime.now(UTC),
    )
    db_session.add(qr_asset)
    await db_session.flush()
    db_session.add(
        BrandKit(tenant_id=DEFAULT_TENANT_ID, qr_asset_id=qr_asset.id)
    )
    theme = WechatTheme(
        tenant_id=DEFAULT_TENANT_ID, name="二维码主题", tokens={"showQr": "on"}
    )
    db_session.add(theme)
    await db_session.commit()

    account = await _seed_account(
        db_session, meta={"author": "作者甲", "thumb_media_id": "T0"}
    )
    job = await _seed_job(db_session, account_id=account.id, meta={})
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, draft_route = _mock_wechat_ok()
        resp = await client.post(
            f"/api/publish/jobs/{job.id}/wechat-draft",
            json={"theme_id": str(theme.id)},
        )
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 0  # 二维码素材缺失，不上传任何素材
        assert draft_route.call_count == 1
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "扫码关注" not in article["content"]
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
