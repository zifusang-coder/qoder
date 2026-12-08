"""素材库纯函数：类型判定、标签规范化、引用解析、签名、图片校验与品牌套件校验。"""

import hashlib
import hmac
import re
import uuid
import warnings
from collections.abc import Iterable
from datetime import UTC, datetime
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from app.config import get_settings
from app.errors import AppError

ASSET_KINDS = ("image", "video", "audio", "doc")
MAX_ASSET_BYTES = 20 * 1024 * 1024
SIGNED_URL_TTL = 900
THUMB_SIZE = 320
MAX_TAGS = 20
MAX_TAG_LEN = 32

_EXT_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".mp3": "audio/mpeg",
    ".pdf": "application/pdf",
}
ALLOWED_MIME = frozenset(_EXT_MIME.values())
_ASSET_REF_RE = re.compile(r"nm-asset:([0-9a-fA-F-]{36})")
_BAD_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f/\\]")
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_FONT_ROLES = {"title", "body"}


def mime_for_name(name: str) -> str | None:
    lowered = (name or "").strip().lower()
    for ext, mime in _EXT_MIME.items():
        if lowered.endswith(ext):
            return mime
    return None


def kind_for_mime(mime: str | None) -> str | None:
    if not mime:
        return None
    if mime.startswith("image/"):
        return "image"
    if mime == "video/mp4":
        return "video"
    if mime == "audio/mpeg":
        return "audio"
    if mime == "application/pdf":
        return "doc"
    return None


def safe_filename(name: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _BAD_NAME_CHARS.sub("", base).strip().strip(".")
    return (base or "file")[:200]


def normalize_tags(tags: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in tags:
        tag = re.sub(r"\s+", " ", (raw or "").strip().lower())[:MAX_TAG_LEN]
        if tag and tag not in result:
            result.append(tag)
        if len(result) >= MAX_TAGS:
            break
    return result


def asset_ref(asset_id) -> str:
    return f"nm-asset:{asset_id}"


def parse_asset_refs(body: str) -> list[str]:
    values: list[str] = []
    for raw in _ASSET_REF_RE.findall(body or ""):
        try:
            value = str(uuid.UUID(raw))
        except ValueError:
            continue
        if value not in values:
            values.append(value)
    return values


def _asset_key() -> bytes:
    return hashlib.sha256(f"{get_settings().master_key}:asset-file".encode()).digest()


def sign_asset_ref(tenant_id: str, asset_id: str, exp: int) -> str:
    message = f"{tenant_id}\n{asset_id}\n{exp}".encode()
    return hmac.new(_asset_key(), message, hashlib.sha256).hexdigest()


def verify_asset_ref(
    tenant_id: str,
    asset_id: str,
    exp: int,
    sig: str,
    *,
    now: datetime | None = None,
) -> bool:
    current = now or datetime.now(UTC)
    if exp <= int(current.timestamp()):
        return False
    return hmac.compare_digest(
        sign_asset_ref(tenant_id, asset_id, exp).encode(), (sig or "").encode()
    )


def build_asset_url(
    tenant_id: str,
    asset_id: str,
    ttl: int = SIGNED_URL_TTL,
    *,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    exp = int(current.timestamp()) + ttl
    sig = sign_asset_ref(tenant_id, asset_id, exp)
    return f"/api/assets/files/signed?asset={asset_id}&exp={exp}&sig={sig}"


def validate_brand_kit(colors, fonts) -> tuple[list[dict], list[dict]]:
    if not isinstance(colors, list) or len(colors) > 8:
        raise AppError("invalid_brand_kit", "色板最多 8 个颜色", 400)
    clean_colors = []
    for item in colors:
        if not isinstance(item, dict):
            raise AppError("invalid_brand_kit", "色板格式不正确", 400)
        name = str(item.get("name", "")).strip()[:20]
        hex_value = str(item.get("hex", "")).strip()
        if not name or not _HEX_COLOR.fullmatch(hex_value):
            raise AppError("invalid_brand_kit", "色板需要名称与 #RRGGBB 颜色", 400)
        clean_colors.append({"name": name, "hex": hex_value})

    if not isinstance(fonts, list) or len(fonts) > 2:
        raise AppError("invalid_brand_kit", "字体最多两项（标题/正文）", 400)
    clean_fonts = []
    for item in fonts:
        if not isinstance(item, dict):
            raise AppError("invalid_brand_kit", "字体格式不正确", 400)
        role = str(item.get("role", "")).strip()
        family = str(item.get("family", "")).strip()
        fallback = str(item.get("fallback", "")).strip()
        if role not in _FONT_ROLES or not family or len(family) > 100:
            raise AppError("invalid_brand_kit", "字体角色或名称不合法", 400)
        clean_fonts.append(
            {"role": role, "family": family[:100], "fallback": fallback[:100]}
        )
    return clean_colors, clean_fonts


_IMAGE_FORMATS = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}


def inspect_image(data: bytes) -> tuple[int, int, str, bytes]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as probe:
                mime = _IMAGE_FORMATS.get((probe.format or "").upper())
                if mime is None:
                    raise AppError(
                        "asset_type_unsupported", "仅支持 JPEG/PNG/WebP/GIF 图片", 415
                    )
                probe.verify()
            with Image.open(BytesIO(data)) as image:
                width, height = image.size
                canvas = image.convert("RGB")
                canvas.thumbnail((THUMB_SIZE, THUMB_SIZE))
                thumb = BytesIO()
                canvas.save(thumb, format="JPEG", quality=85)
    except AppError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        ValueError,
    ):
        raise AppError("asset_type_unsupported", "图片内容无法识别", 415) from None
    return width, height, mime, thumb.getvalue()
