"""按主题 token 把 Markdown 渲染成公众号内联样式 HTML。

token 键与前端/白名单一致；缺省值与前端 resolveTokens 的默认一致，
保证后端重新生成与前端所见一致。
"""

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
}


def render_wechat_html(markdown_text: str, tokens: dict) -> str:
    merged = dict(DEFAULT_TOKENS)
    merged.update(tokens or {})
    body = markdown.markdown(
        markdown_text or "", extensions=["extra", "sane_lists"]
    )
    styles = {
        "h1": f"margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h2": f"margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h3": f"margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:{merged['headingColor']};",
        "p": f"margin:0 0 16px;font-size:{merged['fontSize']};line-height:{merged['lineHeight']};color:{merged['color']};",
        "ul": "margin:0 0 16px;padding-left:22px;",
        "ol": "margin:0 0 16px;padding-left:22px;",
        "li": f"margin:0 0 8px;font-size:{merged['fontSize']};line-height:{merged['lineHeight']};color:{merged['color']};",
        "blockquote": f"margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:{merged['blockquoteBg']};color:#475569;",
        "pre": f"margin:0 0 16px;padding:14px 16px;background:{merged['codeBg']};border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;",
        "code": f"font-family:Menlo,Consolas,monospace;font-size:13px;background:{merged['codeBg']};padding:2px 5px;border-radius:4px;color:#be185d;",
        "a": "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
        "img": f"display:block;max-width:100%;height:auto;margin:16px auto;border-radius:{merged['imageRadius']};",
        "hr": "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
    }
    pattern = re.compile(r"<(h[123]|p|ul|ol|li|blockquote|pre|code|a|img|hr)(\s[^>]*)?>")

    def _inject(match: re.Match) -> str:
        tag, attrs = match.group(1), match.group(2) or ""
        return f'<{tag}{attrs} style="{styles[tag]}">'

    styled = pattern.sub(_inject, body)
    padding = (
        f"padding:{merged['sectionPadding']};" if merged["sectionPadding"] else ""
    )
    root = (
        f'<section style="font-size:{merged["fontSize"]};'
        f'line-height:{merged["lineHeight"]};color:{merged["color"]};'
        f'{padding}word-break:break-word;">'
    )
    return f"{root}{styled}</section>"
