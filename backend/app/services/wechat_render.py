"""按主题 token 把 Markdown 渲染成公众号内联样式 HTML。

流程：Markdown -> 白名单清洗 -> 注入内联样式 -> 追加受控组件。
token 键与前端/白名单一致；缺省值与前端 resolveTokens 的默认一致，
保证后端重新生成与前端所见一致。默认 token 下正文输出与此前实现
逐字节一致，新样式只在 token 非默认值时注入。
"""

import html
import re

import markdown

DEFAULT_TOKENS = {
    "fontSize": "15px",
    "lineHeight": "1.85",
    "color": "#374151",
    "headingColor": "#111827",
    "blockquoteBg": "#f8fafc",
    "codeBg": "#f3f4f6",
    "imageRadius": "8px",
    "sectionPadding": "",
    "paragraphSpacing": "16px",
    "firstLineIndent": "0",
    "blockquoteStyle": "bar",
    "dividerStyle": "line",
    "imageShadow": "none",
    "captionFontSize": "",
    "captionColor": "",
    "followGuide": "off",
    "followGuideText": "",
    "showQr": "off",
    "showRelatedPosts": "off",
    "relatedPostsTitle": "往期推荐",
}

# --- 白名单清洗（与前端 sanitizeWechatHtml 同等口径） -----------------------

_ALLOWED_TAGS = {
    "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
    "strong", "em", "del", "a", "img", "hr", "br",
    # markdown extra 表格：保留结构，避免退化为散文本
    "table", "thead", "tbody", "tfoot", "tr", "th", "td",
}
_DANGEROUS_BLOCKS = ("script", "style", "iframe", "object", "embed", "svg", "math")
_ATTRS = {
    "a": ("href", "title"),
    "img": ("src", "alt", "title"),
    "code": ("class",),
    "pre": ("class",),
}
# 允许 http(s)、mailto、批次 3 的 nm-asset 素材引用、站内绝对/相对路径与锚点
_SAFE_URL = re.compile(
    r"^(?:https?:|mailto:|nm-asset:|\/|#)", re.IGNORECASE
)
_ATTR_RE = re.compile(r'([a-zA-Z-]+)\s*=\s*"([^"]*)"')
_HTTP_URL = re.compile(r"^https?://", re.IGNORECASE)
_LANGUAGE_CLASS = re.compile(r"^language-[A-Za-z0-9_+-]+$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _safe_url(value: str, *, allow_nm_asset: bool = False) -> bool:
    cleaned = value.strip()
    if _CONTROL_CHARS.search(cleaned):
        return False
    # 拒绝协议相对 URL（//host），避免绕过协议白名单
    if cleaned.startswith("//"):
        return False
    if cleaned.lower().startswith("nm-asset:"):
        return allow_nm_asset
    return _SAFE_URL.match(cleaned) is not None


def sanitize_wechat_html(html_text: str) -> str:
    """移除脚本/事件处理器等危险内容，只保留白名单标签与属性。"""
    output = html_text.replace("\x00", "")
    output = re.sub(r"<!--[\s\S]*?-->", "", output)
    for name in _DANGEROUS_BLOCKS:
        output = re.sub(
            rf"<{name}(?:\s[^>]*)?>[\s\S]*?</{name}\s*>",
            "",
            output,
            flags=re.IGNORECASE,
        )

    def _tag(match: re.Match) -> str:
        raw = match.group(0)
        parsed = re.match(r"^<\s*(/?)\s*([a-zA-Z0-9]+)([^>]*)>$", raw)
        if not parsed:
            return ""
        closing, name, attrs = parsed.groups()
        name = name.lower()
        if name not in _ALLOWED_TAGS:
            return ""
        if closing:
            return f"</{name}>"
        allowed = _ATTRS.get(name, ())
        kept = ""
        seen: set[str] = set()
        for attr_match in _ATTR_RE.finditer(attrs):
            attr, value = attr_match.group(1).lower(), attr_match.group(2)
            if attr not in allowed or attr in seen:
                continue
            if attr in {"href", "src"} and not _safe_url(
                value, allow_nm_asset=(name == "img" and attr == "src")
            ):
                continue
            if attr == "class" and not _LANGUAGE_CLASS.fullmatch(value):
                continue
            seen.add(attr)
            kept += f' {attr}="{value}"'
        return f"<{name}{kept}>"

    return re.sub(r"<[^>]*>", _tag, output)


# --- 受控组件 ---------------------------------------------------------------


def _components(merged: dict) -> str:
    """顶部关注引导；默认 off 时返回空串（保持既有输出不变）。"""
    if merged.get("followGuide") != "on":
        return ""
    label = (merged.get("followGuideText") or "").strip()
    text = f"点击上方蓝字关注「{html.escape(label)}」" if label else "点击上方蓝字关注我们"
    return (
        '<section style="margin:0 0 20px;padding:12px 16px;border-radius:8px;'
        "background:#eff6ff;text-align:center;font-size:13px;line-height:1.6;"
        f'color:#1d4ed8;">{text}</section>'
    )


def _tail_components(merged: dict, qr_url: str) -> str:
    """底部二维码 + 往期推荐占位；两者都关闭时返回空串。"""
    blocks: list[str] = []
    qr = (qr_url or "").strip()
    if merged.get("showQr") == "on" and _HTTP_URL.match(qr):
        blocks.append(
            '<p style="margin:0 0 8px;font-size:14px;color:#374151;">扫码关注</p>'
            f'<img src="{html.escape(qr, quote=True)}" alt="扫码关注" '
            'style="display:block;width:160px;height:160px;margin:0 auto;'
            'border-radius:8px;">'
        )
    if merged.get("showRelatedPosts") == "on":
        title = (merged.get("relatedPostsTitle") or "").strip()
        label = html.escape(title) if title else "往期推荐"
        blocks.append(
            '<p style="margin:16px 0 8px;font-size:15px;font-weight:700;'
            f'color:#111827;">{label}</p>'
            '<p style="margin:0;font-size:13px;color:#94a3b8;">'
            "发布后可在公众号后台插入往期文章链接</p>"
        )
    if not blocks:
        return ""
    return (
        '<section style="margin:24px 0 0;padding:16px 0 0;'
        'border-top:1px solid #e5e7eb;text-align:center;">'
        + "".join(blocks)
        + "</section>"
    )


def render_wechat_html(markdown_text: str, tokens: dict, *, qr_url: str = "") -> str:
    merged = {**DEFAULT_TOKENS, **(tokens or {})}
    body = markdown.markdown(
        markdown_text or "", extensions=["extra", "sane_lists"]
    )
    body = sanitize_wechat_html(body)

    indent = merged["firstLineIndent"]
    indent_style = f"text-indent:{indent};" if indent not in ("", "0") else ""
    blockquote = (
        f"margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;"
        f"background:{merged['blockquoteBg']};color:#475569;"
        if merged["blockquoteStyle"] == "bar"
        else f"margin:0 0 16px;padding:14px 16px;border-radius:8px;"
        f"background:{merged['blockquoteBg']};color:#475569;"
    )
    divider = {
        "line": "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
        "dashed": "border:none;border-top:1px dashed #cbd5e1;margin:24px 0;",
        "none": "border:none;margin:24px 0;",
    }[merged["dividerStyle"]]
    shadow = (
        "box-shadow:0 4px 14px rgba(15,23,42,0.12);"
        if merged["imageShadow"] == "soft"
        else ""
    )
    caption = (
        f"font-size:{merged['captionFontSize']};color:{merged['captionColor']};"
        if merged["captionFontSize"] and merged["captionColor"]
        else ""
    )
    styles = {
        "h1": f"margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h2": f"margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h3": f"margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:{merged['headingColor']};",
        "p": f"margin:0 0 {merged['paragraphSpacing']};font-size:{merged['fontSize']};"
        f"line-height:{merged['lineHeight']};color:{merged['color']};{indent_style}",
        "ul": "margin:0 0 16px;padding-left:22px;",
        "ol": "margin:0 0 16px;padding-left:22px;",
        "li": f"margin:0 0 8px;font-size:{merged['fontSize']};line-height:{merged['lineHeight']};color:{merged['color']};",
        "blockquote": blockquote,
        "pre": f"margin:0 0 16px;padding:14px 16px;background:{merged['codeBg']};border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;",
        "code": f"font-family:Menlo,Consolas,monospace;font-size:13px;background:{merged['codeBg']};padding:2px 5px;border-radius:4px;color:#be185d;",
        "a": "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
        "img": f"display:block;max-width:100%;height:auto;margin:16px auto;border-radius:{merged['imageRadius']};{shadow}",
        "hr": divider,
    }
    pattern = re.compile(r"<(h[123]|p|ul|ol|li|blockquote|pre|code|a|img|hr)(\s[^>]*)?>")

    def _inject(match: re.Match) -> str:
        tag, attrs = match.group(1), match.group(2) or ""
        return f'<{tag}{attrs} style="{styles[tag]}">'

    styled = pattern.sub(_inject, body)
    if caption:
        styled = re.sub(
            r"<em(\s[^>]*)?>",
            lambda m: f'<em{m.group(1) or ""} style="{caption}">',
            styled,
        )

    padding = (
        f"padding:{merged['sectionPadding']};" if merged["sectionPadding"] else ""
    )
    root = (
        f'<section style="font-size:{merged["fontSize"]};'
        f'line-height:{merged["lineHeight"]};color:{merged["color"]};'
        f'{padding}word-break:break-word;">'
    )
    return (
        f"{root}{_components(merged)}{styled}"
        f"{_tail_components(merged, qr_url)}</section>"
    )