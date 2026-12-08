from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.config import get_settings
from app.errors import AppError
from app.services.review import (
    build_anchor,
    build_file_url,
    build_share_token,
    decode_share_token,
    image_refs,
    line_diff,
    locate_anchor,
    sign_file_ref,
    verify_file_ref,
)


def test_build_anchor_keeps_context():
    body = "前言" * 5 + "需要修改的句子" + "后文" * 4
    start = body.index("需要修改")
    anchor = build_anchor(body, start, start + 6)
    assert anchor["quote"] == "需要修改的句"
    assert anchor["prefix"] == "前言" * 5
    assert anchor["suffix"] == "子" + "后文" * 4


def test_build_anchor_rejects_empty_and_oversized():
    with pytest.raises(AppError) as empty:
        build_anchor("abc", 1, 1)
    assert empty.value.code == "invalid_anchor"
    with pytest.raises(AppError):
        build_anchor("x" * 400, 0, 301)


def test_locate_anchor_exact_shifted_moved_lost():
    body = "开头" + "目标句子" + "结尾"
    anchor = {"start": 2, "end": 6, "quote": "目标句子", "prefix": "开头", "suffix": "结尾"}
    assert locate_anchor(body, anchor) == {"start": 2, "end": 6, "status": "exact"}

    shifted = dict(anchor, start=0, end=0)
    assert locate_anchor("新增内容" + body, shifted) == {
        "start": 6,
        "end": 10,
        "status": "shifted",
    }

    moved = dict(anchor, start=0, end=0)
    far = "目标句子" + "x" * 500 + body
    assert locate_anchor(far, moved)["status"] == "shifted"

    far_unique = "前" * 498 + body
    assert locate_anchor(far_unique, moved) == {
        "start": 500,
        "end": 504,
        "status": "moved",
    }

    assert locate_anchor("完全不同的正文", anchor) == {
        "start": None,
        "end": None,
        "status": "lost",
    }


def test_locate_anchor_rejects_duplicate_quote_after_window():
    anchor = {"start": 0, "end": 2, "quote": "重复", "prefix": "", "suffix": ""}
    body = "x" * 500 + "重复" + "y" * 500 + "重复"
    assert locate_anchor(body, anchor)["status"] == "lost"


def test_line_diff_segments():
    old = "第一行\n第二行\n第三行"
    new = "第一行\n第二行改了\n第三行\n第四行"
    segments = line_diff(old, new)
    assert [s["op"] for s in segments] == ["equal", "replace", "equal", "insert"]
    replace = segments[1]
    assert replace["old_lines"] == ["第二行"]
    assert replace["new_lines"] == ["第二行改了"]
    insert = segments[3]
    assert insert["new_lines"] == ["第四行"]
    assert insert["new_start"] == 4


def test_line_diff_rejects_oversized():
    with pytest.raises(AppError) as exc:
        line_diff("x" * 120_000, "y" * 120_000)
    assert exc.value.code == "diff_too_large"
    assert exc.value.status == 422


def test_image_refs_skips_remote_and_internal_protocols():
    body = (
        "![a](images/a.png)\n"
        "![b](https://cdn.example.com/b.png)\n"
        "![c](nm-asset:abc)\n"
        "![d](images/a.png)\n"
        "![e](data:image/png;base64,xxx)\n"
        "![f](/api/projects/x/files)\n"
    )
    assert image_refs(body) == ["images/a.png", "nm-asset:abc"]


def test_share_token_roundtrip_and_expiry():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    token = build_share_token(
        jti="j1",
        content_id="c1",
        tenant_id="t1",
        scope="view",
        expires_at=now + timedelta(days=7),
        now=now,
    )
    payload = decode_share_token(token)
    assert payload["typ"] == "review_share"
    assert payload["jti"] == "j1"
    assert payload["cid"] == "c1"
    assert payload["tid"] == "t1"
    assert payload["scope"] == "view"

    expired = build_share_token(
        jti="j2",
        content_id="c1",
        tenant_id="t1",
        scope="comment",
        expires_at=now - timedelta(seconds=1),
        now=now - timedelta(days=1),
    )
    with pytest.raises(AppError) as exc:
        decode_share_token(expired)
    assert exc.value.code == "review_share_expired"
    assert exc.value.status == 410

    wrong_typ = jwt.encode(
        {
            "typ": "access",
            "jti": "j3",
            "cid": "c1",
            "tid": "t1",
            "scope": "view",
            "iat": now,
            "exp": now + timedelta(days=1),
        },
        get_settings().jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as bad:
        decode_share_token(wrong_typ)
    assert bad.value.code == "review_share_not_found"


def test_file_signature_binds_jti_ref_and_expiry():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    exp = int(now.timestamp()) + 900
    sig = sign_file_ref("j1", "images/a.png", exp)
    assert verify_file_ref("j1", "images/a.png", exp, sig, now=now)
    assert not verify_file_ref("j2", "images/a.png", exp, sig, now=now)
    assert not verify_file_ref("j1", "images/b.png", exp, sig, now=now)
    assert not verify_file_ref("j1", "images/a.png", exp - 1000, sig, now=now)
    url = build_file_url(
        token="tok", jti="j1", ref="images/a b.png", ttl=900, now=now
    )
    assert url.startswith("/api/public/review/tok/files?ref=images%2Fa%20b.png&exp=")
    assert "sig=" in url


def test_file_signature_rejects_non_ascii_without_raising():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    exp = int(now.timestamp()) + 900
    assert not verify_file_ref("j1", "images/a.png", exp, "签名", now=now)
