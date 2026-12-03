import re

from app.errors import AppError

THEME_TOKEN_KEYS = (
    "fontSize",
    "lineHeight",
    "color",
    "headingColor",
    "blockquoteBg",
    "codeBg",
    "imageRadius",
    "sectionPadding",
)

_SIZE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?px$")
_LINE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|em|%)?$")
_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGBA_RE = re.compile(
    r"^rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*(?:0|1|0?\.[0-9]+)\s*\)$"
)
_RADIUS_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|%)$")
_FORBIDDEN = ("expression(", "javascript:", "url(", ";")

_RULES = {
    "fontSize": _SIZE_RE,
    "lineHeight": _LINE_RE,
    "color": _COLOR_RE,
    "headingColor": _COLOR_RE,
    "blockquoteBg": _COLOR_RE,
    "codeBg": _COLOR_RE,
    "imageRadius": _RADIUS_RE,
    "sectionPadding": _RADIUS_RE,
}


def _is_colorish(key: str) -> bool:
    return key in {"color", "headingColor", "blockquoteBg", "codeBg"}


def validate_theme_tokens(tokens: dict) -> None:
    if not isinstance(tokens, dict) or not tokens:
        raise AppError("invalid_theme_tokens", "主题 token 不能为空", 422)
    unknown = [key for key in tokens if key not in THEME_TOKEN_KEYS]
    if unknown:
        raise AppError(
            "invalid_theme_tokens", f"不支持的 token：{'、'.join(sorted(unknown)[:5])}", 422
        )
    for key, value in tokens.items():
        if not isinstance(value, str):
            raise AppError("invalid_theme_tokens", f"token {key} 必须是字符串", 422)
        value = value.strip()
        if any(mark in value for mark in _FORBIDDEN):
            raise AppError("invalid_theme_tokens", f"token {key} 包含非法内容", 422)
        pattern = _RULES[key]
        if pattern.fullmatch(value) is None and (
            not _is_colorish(key) or _RGBA_RE.fullmatch(value) is None
        ):
            raise AppError(
                "invalid_theme_tokens",
                f"token {key} 的值不符合安全格式",
                422,
            )
