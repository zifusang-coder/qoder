"""cover-image 后处理脚本：底图裁剪 + Pillow 叠字渲染封面。

结构复用 skills/xhs-cards/scripts/render_cards.py 的字体加载与换行写法。
stdin 输入 payload：{"inputs": {title, subtitle?, style, ratio, output_dir?},
"output": {image_prompt, image: {path, width, height}}}。
stdout 输出 files 契约：{"files": [{"name": "cover.png", "path": "...", "kind": "image"}],
"cover": "cover.png"}。
"""

import json
import os
import sys
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

RATIO_SIZES = {
    "wechat_cover": (900, 383),
    "xhs_first": (1080, 1440),
    "video_cover": (1280, 720),
}
BRAND_TEXT = "云AI新媒体运营系统"
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
]


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(1)


def load_font(size: int):
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    print("警告：未找到中文字体，使用默认字体", file=sys.stderr)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def wrap(text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        trial = current + char
        if font.getlength(trial) <= width:
            current = trial
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines or [""]


def resolve_output_dir(raw_dir: str) -> Path:
    raw_root = os.environ.get("OUTPUTS_DIR")
    if raw_dir:
        target = Path(raw_dir)
        if not target.is_absolute():
            if not raw_root:
                fail("output_dir 为相对路径且未设置 OUTPUTS_DIR 环境变量")
            target = Path(raw_root) / target
    else:
        if not raw_root:
            fail("缺少 output_dir 且未设置 OUTPUTS_DIR 环境变量")
        target = Path(raw_root) / "imagegen" / uuid.uuid4().hex
    target.mkdir(parents=True, exist_ok=True)
    return target


def draw_bottom_gradient(overlay: Image.Image, gradient_h: int) -> None:
    """底部渐变遮罩：自下而上 黑(60%) → 透明，高度不小于 H*0.30 且覆盖文字区域。"""
    width, height = overlay.size
    gradient_h = max(1, min(gradient_h, height))
    step_values = [int(255 * 0.60 * (row / gradient_h)) for row in range(gradient_h)]
    mask = Image.new("L", (1, gradient_h))
    mask.putdata(step_values)
    mask = mask.resize((width, gradient_h))
    black = Image.new("RGBA", (width, gradient_h), (0, 0, 0, 255))
    overlay.paste(black, (0, height - gradient_h), mask)


def clamp_line(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    """按实测宽度截断单行文本，超出部分以省略号收尾。"""
    if draw.textlength(text, font=font) <= max_width:
        return text
    trimmed = text
    while trimmed and draw.textlength(trimmed + "…", font=font) > max_width:
        trimmed = trimmed[:-1]
    return trimmed + "…"


def render_cover(base_path: Path, ratio: str, title: str, subtitle: str) -> Image.Image:
    width, height = RATIO_SIZES[ratio]
    with Image.open(base_path) as source:
        image = ImageOps.fit(source, (width, height), Image.LANCZOS).convert("RGBA")

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    pad = max(48, width // 20)
    title_size = width // 16 if ratio == "wechat_cover" else width // 18
    title_font = load_font(title_size)
    title_line_height = int(title_size * 1.3)

    # 品牌角标（右下角半透明圆角底条 + 小号白字）
    badge_font_size = max(18, width // 46)
    badge_font = load_font(badge_font_size)
    badge_text_width = int(draw.textlength(BRAND_TEXT, font=badge_font))
    badge_padding = max(10, badge_font_size // 2)
    badge_h = badge_font_size + badge_padding * 2
    badge_w = badge_text_width + badge_padding * 2
    badge_x = width - pad - badge_w
    badge_y = height - pad - badge_h

    # 文字整体锚在底部：底部预留品牌角标空间；有 subtitle 时标题整体略上移
    reserve = pad + badge_h + max(24, title_line_height // 4)
    if subtitle:
        subtitle_size = max(1, int(title_size * 0.55))
        subtitle_font = load_font(subtitle_size)
        subtitle_line_height = int(subtitle_size * 1.3)
        subtitle_y = height - reserve - subtitle_line_height
        title_bottom = subtitle_y - int(title_size * 0.30)
        subtitle_text = clamp_line(draw, subtitle, subtitle_font, width - pad * 2)
    else:
        subtitle_text = ""
        title_bottom = height - reserve

    title_lines = wrap(title, title_font, width - pad * 2)[:2]
    title_top = title_bottom - title_line_height * len(title_lines)

    # 渐变遮罩必须先于文字 paste（否则会覆盖已绘制的文字像素），
    # 且高度需覆盖整个文字堆栈，保证标题/副标题落在遮罩内。
    gradient_h = max(int(height * 0.30), height - title_top + pad // 2)
    draw_bottom_gradient(overlay, gradient_h)

    if subtitle_text:
        draw.text(
            (pad, subtitle_y),
            subtitle_text,
            font=subtitle_font,
            fill=(255, 255, 255, int(255 * 0.80)),
        )
    for index, line in enumerate(title_lines):
        draw.text(
            (pad, title_top + index * title_line_height),
            line,
            font=title_font,
            fill=(255, 255, 255, 255),
        )

    draw.rounded_rectangle(
        [badge_x, badge_y, badge_x + badge_w, badge_y + badge_h],
        radius=badge_h // 2,
        fill=(0, 0, 0, 110),
    )
    draw.text(
        (badge_x + badge_padding, badge_y + badge_padding),
        BRAND_TEXT,
        font=badge_font,
        fill=(255, 255, 255, 255),
    )

    result = Image.alpha_composite(image, overlay).convert("RGB")
    if result.size != (width, height):
        fail(f"封面尺寸异常：{result.size}，期望 {(width, height)}")
    return result


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        fail("stdin 不是合法 JSON")
    if not isinstance(payload, dict):
        fail("stdin 必须是 JSON 对象")
    inputs = payload.get("inputs") or {}
    if not isinstance(inputs, dict):
        fail("inputs 必须是 JSON 对象")
    output = payload.get("output") or {}
    if not isinstance(output, dict):
        fail("output 必须是 JSON 对象")

    image = output.get("image")
    if not isinstance(image, dict) or not str(image.get("path") or "").strip():
        fail("output.image.path 缺失，无法渲染封面")
    base_path = Path(str(image["path"]).strip())
    if not base_path.exists():
        fail(f"底图不存在：{base_path}")

    ratio = str(inputs.get("ratio") or "").strip()
    if ratio not in RATIO_SIZES:
        fail(f"非法 ratio：{ratio or '(空)'}，可选：{', '.join(RATIO_SIZES)}")

    title = " ".join(str(inputs.get("title") or "").split())
    if not title:
        fail("title 不能为空")
    raw_subtitle = " ".join(str(inputs.get("subtitle") or "").split())
    subtitle = raw_subtitle if raw_subtitle else ""

    target = resolve_output_dir(str(inputs.get("output_dir") or "").strip())
    cover_path = target / "cover.png"
    try:
        cover = render_cover(base_path, ratio, title, subtitle)
        cover.save(cover_path, format="PNG")
    except OSError as exc:
        fail(f"渲染失败：{exc}")

    print(
        json.dumps(
            {
                "files": [{"name": "cover.png", "path": str(cover_path), "kind": "image"}],
                "cover": "cover.png",
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
