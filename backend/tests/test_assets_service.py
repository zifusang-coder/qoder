import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image

from app.errors import AppError
from app.services.assets import (
    THUMB_SIZE,
    asset_ref,
    build_asset_url,
    inspect_image,
    kind_for_mime,
    mime_for_name,
    normalize_tags,
    parse_asset_refs,
    safe_filename,
    sign_asset_ref,
    validate_brand_kit,
    verify_asset_ref,
)


def test_mime_and_kind_lookup():
    assert mime_for_name("a.PNG") == "image/png"
    assert mime_for_name("a.png ") == "image/png"
    assert mime_for_name("a.svg") is None
    assert kind_for_mime("image/webp") == "image"
    assert kind_for_mime("video/mp4") == "video"
    assert kind_for_mime("audio/mpeg") == "audio"
    assert kind_for_mime("application/pdf") == "doc"
    assert kind_for_mime("text/html") is None
    assert kind_for_mime(None) is None


def test_safe_filename_strips_paths_and_controls():
    assert safe_filename("../目录/封面\x00.png") == "封面.png"
    assert safe_filename("") == "file"


def test_normalize_tags_lowercases_dedupes_and_limits():
    assert normalize_tags([" 产品  图 ", "产品 图", "LOGO", ""]) == ["产品 图", "logo"]
    many = [f"tag{i}" for i in range(30)]
    assert len(normalize_tags(many)) == 20
    assert normalize_tags(["x" * 40]) == ["x" * 32]


def test_asset_ref_roundtrip_and_parse():
    value = str(uuid.uuid4())
    body = (
        f"前言\n![图]({asset_ref(value)})\n"
        f"![重复]({asset_ref(value)})\n![坏](nm-asset:not-a-uuid)"
    )
    assert parse_asset_refs(body) == [value]


def test_asset_signature_verifies_and_expires():
    tenant, asset = "t1", str(uuid.uuid4())
    exp = int(datetime.now(UTC).timestamp()) + 60
    sig = sign_asset_ref(tenant, asset, exp)
    assert verify_asset_ref(tenant, asset, exp, sig)
    assert not verify_asset_ref("t2", asset, exp, sig)
    assert not verify_asset_ref(tenant, asset, exp + 60, sig)
    tampered = sig[:-1] + ("0" if sig[-1] != "0" else "1")
    assert not verify_asset_ref(tenant, asset, exp, tampered)
    assert not verify_asset_ref(
        tenant, asset, exp, sig, now=datetime.now(UTC) + timedelta(seconds=61)
    )
    url = build_asset_url(tenant, asset, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert url.startswith(f"/api/assets/files/signed?asset={asset}&exp=")


def test_validate_brand_kit_rejects_bad_colors_and_fonts():
    colors, fonts = validate_brand_kit(
        [{"name": "主色", "hex": "#2563EB"}],
        [{"role": "title", "family": "Source Han Sans", "fallback": "sans-serif"}],
    )
    assert colors[0]["hex"] == "#2563EB"
    assert fonts[0]["role"] == "title"
    with pytest.raises(AppError) as bad_color:
        validate_brand_kit([{"name": "x", "hex": "blue"}], [])
    assert bad_color.value.code == "invalid_brand_kit"
    with pytest.raises(AppError):
        validate_brand_kit([], [{"role": "logo", "family": "x"}])
    with pytest.raises(AppError):
        validate_brand_kit([{"name": str(i), "hex": "#000000"} for i in range(9)], [])


def _png(size=(40, 20)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _bmp() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(buf, format="BMP")
    return buf.getvalue()


def test_inspect_image_returns_dims_mime_and_jpeg_thumb():
    width, height, mime, thumb = inspect_image(_png((1024, 512)))
    assert (width, height, mime) == (1024, 512, "image/png")
    with Image.open(BytesIO(thumb)) as image:
        assert image.format == "JPEG"
        assert image.size == (THUMB_SIZE, THUMB_SIZE // 2)


def test_inspect_image_rejects_non_image_bytes():
    with pytest.raises(AppError) as err:
        inspect_image(b"not an image")
    assert err.value.code == "asset_type_unsupported"


def test_inspect_image_rejects_unsupported_real_format():
    with pytest.raises(AppError) as err:
        inspect_image(_bmp())
    assert err.value.code == "asset_type_unsupported"
    assert err.value.status == 415
