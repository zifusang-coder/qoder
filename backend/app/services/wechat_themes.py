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
    "paragraphSpacing",
    "firstLineIndent",
    "blockquoteStyle",
    "dividerStyle",
    "imageShadow",
    "captionFontSize",
    "captionColor",
    "followGuide",
    "followGuideText",
    "showQr",
    "showRelatedPosts",
    "relatedPostsTitle",
)

_SIZE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?px$")
_LINE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|em|%)?$")
_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGBA_RE = re.compile(
    r"^rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*(?:0|1|0?\.[0-9]+)\s*\)$"
)
_RADIUS_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|%)$")
_SPACING_RE = re.compile(r"^(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em))$")
# 1–4 个间距值，空串单独放行（表示省略 section padding）
_PADDING_RE = re.compile(
    r"^(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em|%))"
    r"(?:\s+(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em|%))){0,3}$"
)
_INDENT_RE = re.compile(r"^(?:0|[0-9]+(?:\.[0-9]+)?em)$")
_BLOCKQUOTE_STYLE_RE = re.compile(r"^(?:bar|card)$")
_DIVIDER_STYLE_RE = re.compile(r"^(?:line|dashed|none)$")
_SHADOW_RE = re.compile(r"^(?:none|soft)$")
_TOGGLE_RE = re.compile(r"^(?:off|on)$")
_FORBIDDEN = ("expression(", "javascript:", "url(", ";")

# 纯文本 token：只允许普通字符，长度受限，渲染时再做 html.escape
_TEXT_KEYS = {"followGuideText", "relatedPostsTitle"}
_TEXT_MAX_LEN = 40
_TEXT_FORBIDDEN_MARKS = ("<", ">", "{", "}")

# captionFontSize / captionColor 默认空串；空串表示「不注入图注样式」
_EMPTY_ALLOWED = {"sectionPadding", "captionFontSize", "captionColor"}

_RULES = {
    "fontSize": _SIZE_RE,
    "lineHeight": _LINE_RE,
    "color": _COLOR_RE,
    "headingColor": _COLOR_RE,
    "blockquoteBg": _COLOR_RE,
    "codeBg": _COLOR_RE,
    "imageRadius": _RADIUS_RE,
    "sectionPadding": _PADDING_RE,
    "paragraphSpacing": _SPACING_RE,
    "firstLineIndent": _INDENT_RE,
    "blockquoteStyle": _BLOCKQUOTE_STYLE_RE,
    "dividerStyle": _DIVIDER_STYLE_RE,
    "imageShadow": _SHADOW_RE,
    "captionFontSize": _SIZE_RE,
    "captionColor": _COLOR_RE,
    "followGuide": _TOGGLE_RE,
    "showQr": _TOGGLE_RE,
    "showRelatedPosts": _TOGGLE_RE,
}


def _is_colorish(key: str) -> bool:
    return key in {"color", "headingColor", "blockquoteBg", "codeBg", "captionColor"}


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
        if key in _TEXT_KEYS:
            if len(value) > _TEXT_MAX_LEN or any(
                mark in value for mark in _TEXT_FORBIDDEN_MARKS
            ):
                raise AppError(
                    "invalid_theme_tokens", f"token {key} 只能是不含标记的纯文本", 422
                )
            continue
        if value == "" and key in _EMPTY_ALLOWED:
            continue
        pattern = _RULES[key]
        if pattern.fullmatch(value) is None and (
            not _is_colorish(key) or _RGBA_RE.fullmatch(value) is None
        ):
            raise AppError(
                "invalid_theme_tokens",
                f"token {key} 的值不符合安全格式",
                422,
            )