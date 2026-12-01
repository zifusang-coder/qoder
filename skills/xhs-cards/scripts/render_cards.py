import json
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

THEMES = {
    "warm": ((255, 247, 237), (67, 20, 7), (249, 115, 22)),
    "fresh": ((236, 253, 245), (6, 78, 59), (16, 185, 129)),
    "dark": ((15, 23, 42), (226, 232, 240), (99, 102, 241)),
}
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
]
W, H = 1080, 1440
MARGIN = 96
ROOT = Path(__file__).resolve().parents[3]
# 容器内脚本位于 /skills/xhs-cards/scripts/，parents[3] 是 "/"，
# 因此真实产物根目录由 OUTPUTS_DIR 显式下发；本地开发回退到仓库 outputs。
OUTPUTS_ROOT = Path(
    os.environ.get("OUTPUTS_DIR") or (ROOT / "outputs")
).resolve()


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


def resolve_output_dir(raw: str) -> Path:
    candidate = Path(raw)
    target = candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()
    try:
        target.relative_to(OUTPUTS_ROOT)
    except ValueError:
        raise SystemExit("output_dir 必须位于 outputs 目录下") from None
    target.mkdir(parents=True, exist_ok=True)
    return target


def draw_card(path: Path, *, heading: str, lines: list[str], index: int, total: int, theme: str) -> None:
    bg, fg, accent = THEMES[theme]
    image = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, W, 18], fill=accent)
    heading_font = load_font(96 if index == 1 else 76)
    body_font = load_font(44)
    y = 220
    for line in wrap(heading, heading_font, W - MARGIN * 2)[:5]:
        draw.text((MARGIN, y), line, font=heading_font, fill=fg)
        y += int(getattr(heading_font, "size", 76) * 1.3)
    y += 36
    draw.rectangle([MARGIN, y, MARGIN + 96, y + 8], fill=accent)
    y += 64
    for line in lines:
        for wrapped in wrap(line, body_font, W - MARGIN * 2):
            if y > H - 220:
                break
            draw.text((MARGIN, y), wrapped, font=body_font, fill=fg)
            y += int(getattr(body_font, "size", 44) * 1.5)
        y += 24
    footer_font = load_font(30)
    draw.text((MARGIN, H - 120), "云AI新媒体运营系统", font=footer_font, fill=fg)
    page = f"{index}/{total}"
    draw.text(
        (W - MARGIN - draw.textlength(page, font=footer_font), H - 120),
        page,
        font=footer_font,
        fill=accent,
    )
    if image.size != (W, H):
        raise SystemExit(f"卡片尺寸异常：{image.size}")
    image.save(path, format="PNG")


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        raise SystemExit("stdin 不是合法 JSON") from None
    if not isinstance(payload, dict):
        raise SystemExit("stdin 必须是 JSON 对象")
    inputs = payload.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise SystemExit("inputs 必须是 JSON 对象")
    output = payload.get("output") or {}
    if not isinstance(output, dict):
        raise SystemExit("LLM 输出必须是 JSON 对象")
    raw_dir = str(inputs.get("output_dir") or "").strip()
    if not raw_dir:
        raise SystemExit("output_dir 不能为空")
    theme = str(inputs.get("theme") or "warm")
    if theme not in THEMES:
        raise SystemExit(f"非法 theme：{theme}")
    try:
        max_cards = int(inputs.get("max_cards") or 6)
    except (TypeError, ValueError):
        max_cards = 6
    max_cards = max(2, min(9, max_cards))
    cards = output.get("cards")
    if not isinstance(cards, list) or not cards:
        raise SystemExit("LLM 输出缺少 cards 数组")
    cards = [card for card in cards if isinstance(card, dict)][:max_cards]
    if not cards:
        raise SystemExit("cards 为空")
    if len(cards) < 2:
        raise SystemExit("卡片数量不足：至少需要 2 张")
    target = resolve_output_dir(raw_dir)
    written = []
    total = len(cards)
    for index, card in enumerate(cards, 1):
        heading = " ".join(str(card.get("heading") or "").split())[:60] or f"第 {index} 页"
        raw_lines = card.get("lines")
        if not isinstance(raw_lines, list):
            raw_lines = []
        lines = [
            " ".join(str(line).split())[:120]
            for line in raw_lines
            if str(line).strip()
        ][:8]
        path = target / f"card-{index:02d}.png"
        draw_card(path, heading=heading, lines=lines, index=index, total=total, theme=theme)
        written.append({"index": index, "path": str(path)})
    print(json.dumps({"path": written[0]["path"], "count": len(written), "cards": written}, ensure_ascii=False))


if __name__ == "__main__":
    main()