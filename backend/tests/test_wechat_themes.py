import uuid

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models.base import DEFAULT_TENANT_ID
from app.models.wechat import WechatTheme
from app.services.wechat_themes import THEME_TOKEN_KEYS, validate_theme_tokens

EXTENDED_TOKENS = {
    "paragraphSpacing": "20px",
    "firstLineIndent": "2em",
    "blockquoteStyle": "card",
    "dividerStyle": "dashed",
    "imageShadow": "soft",
    "captionFontSize": "13px",
    "captionColor": "#64748b",
    "followGuide": "on",
    "followGuideText": "新媒体研究所",
    "showQr": "on",
    "showRelatedPosts": "on",
    "relatedPostsTitle": "往期推荐",
}


def test_section_padding_accepts_spacing_and_empty():
    validate_theme_tokens({"sectionPadding": ""})
    validate_theme_tokens({"sectionPadding": "1em 2em"})
    validate_theme_tokens({"sectionPadding": "12px 16px 12px 16px"})
    validate_theme_tokens({"sectionPadding": "0"})


def test_section_padding_rejects_unsafe_or_overflow_values():
    for bad in (
        "1em 2em 3em 4em 5em",
        "1em;background:url(x)",
        "1rem",
        "auto",
        "-4px",
    ):
        with pytest.raises(AppError) as exc:
            validate_theme_tokens({"sectionPadding": bad})
        assert exc.value.code == "invalid_theme_tokens"


def test_theme_extended_tokens():
    validate_theme_tokens(EXTENDED_TOKENS)
    assert set(EXTENDED_TOKENS) <= set(THEME_TOKEN_KEYS)
    assert len(THEME_TOKEN_KEYS) == 20


def test_theme_extended_tokens_allow_empty_optional_values():
    validate_theme_tokens(
        {
            "captionFontSize": "",
            "captionColor": "",
            "followGuideText": "",
            "relatedPostsTitle": "",
        }
    )


def test_theme_extended_tokens_reject_bad_values():
    for tokens in (
        {"blockquoteStyle": "url(x)"},
        {"dividerStyle": "dotted"},
        {"followGuide": "yes"},
        {"followGuideText": "<script>"},
        {"captionColor": "red"},
        {"captionFontSize": "big"},
        {"paragraphSpacing": "1rem"},
        {"firstLineIndent": "2px"},
        {"imageShadow": "hard"},
        {"relatedPostsTitle": "长" * 41},
    ):
        with pytest.raises(AppError) as exc:
            validate_theme_tokens(tokens)
        assert exc.value.code == "invalid_theme_tokens"


async def test_wechat_theme_tenant_isolation(db_session):
    other = str(uuid.uuid4())
    db_session.add(
        WechatTheme(
            tenant_id=DEFAULT_TENANT_ID,
            name="默认",
            tokens={"fontSize": "15px"},
            is_active=True,
        )
    )
    db_session.add(WechatTheme(tenant_id=other, name="默认", tokens={}, is_active=False))
    await db_session.commit()
    mine = (
        await db_session.execute(
            select(WechatTheme).where(WechatTheme.tenant_id == DEFAULT_TENANT_ID)
        )
    ).scalars().all()
    assert len(mine) == 1
    assert mine[0].tokens == {"fontSize": "15px"}


async def test_theme_crud_lifecycle(client, db_session):
    created = await client.post(
        "/api/wechat-themes",
        json={
            "name": "品牌蓝",
            "tokens": {"fontSize": "16px", "color": "#1f2937"},
            "is_active": True,
        },
    )
    assert created.status_code == 201
    theme_id = created.json()["id"]

    listed = await client.get("/api/wechat-themes")
    assert [t["name"] for t in listed.json()] == ["品牌蓝"]

    patched = await client.patch(
        f"/api/wechat-themes/{theme_id}",
        json={"tokens": {"fontSize": "17px"}},
    )
    assert patched.status_code == 200
    assert patched.json()["tokens"] == {"fontSize": "17px"}

    deleted = await client.delete(f"/api/wechat-themes/{theme_id}")
    assert deleted.status_code == 204
    assert (await client.get("/api/wechat-themes")).json() == []


async def test_theme_tokens_reject_dangerous_values(client):
    for bad in [
        {"fontSize": "16px; color: red"},
        {"color": "expression(alert(1))"},
        {"codeBg": "url(javascript:1)"},
        {"blockquoteBg": "#11223"},
        {"imageRadius": "8"},
        {"sectionPadding": "1em;background:url(x)"},
        {"unknownKey": "1px"},
    ]:
        resp = await client.post(
            "/api/wechat-themes", json={"name": "坏主题", "tokens": bad}
        )
        assert resp.status_code == 422, bad


async def test_theme_patch_empty_tokens_rejected(client):
    # PATCH {"tokens": {}} 不能绕过校验：显式空 dict 也应 422
    created = await client.post(
        "/api/wechat-themes",
        json={"name": "空 token", "tokens": {"fontSize": "16px"}},
    )
    assert created.status_code == 201
    theme_id = created.json()["id"]
    patched = await client.patch(
        f"/api/wechat-themes/{theme_id}", json={"tokens": {}}
    )
    assert patched.status_code == 422
    # 空 token 被拒后，原 token 保持不变
    listed = await client.get("/api/wechat-themes")
    assert listed.json()[0]["tokens"] == {"fontSize": "16px"}


async def test_theme_cross_tenant_404(client, db_session):
    other = str(uuid.uuid4())
    db_session.add(WechatTheme(tenant_id=other, name="他人主题", tokens={}, is_active=True))
    await db_session.commit()
    row = (
        await db_session.execute(select(WechatTheme).where(WechatTheme.tenant_id == other))
    ).scalars().one()
    assert (await client.get("/api/wechat-themes")).json() == []
    assert (
        await client.patch(f"/api/wechat-themes/{row.id}", json={"name": "X"})
    ).status_code == 404
    assert (await client.delete(f"/api/wechat-themes/{row.id}")).status_code == 404
