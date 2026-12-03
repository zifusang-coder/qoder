import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "skills/cover-image/scripts/render_cover.py"


def _png_bytes(w, h, color=(30, 60, 120)):
    import io
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _run(payload, tmp_path, base_color=(30, 60, 120), unset_outputs_dir=False):
    base = tmp_path / "base.png"
    base.write_bytes(_png_bytes(1203, 512, base_color))
    payload["output"]["image"] = {"path": str(base), "width": 1203, "height": 512}
    out_dir = tmp_path / "runs" / uuid.uuid4().hex
    env = {**os.environ, "OUTPUTS_DIR": str(out_dir)}
    if unset_outputs_dir:
        env.pop("OUTPUTS_DIR", None)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    return proc, out_dir


def _run_ok(payload, tmp_path, base_color=(30, 60, 120)):
    proc, out_dir = _run(payload, tmp_path, base_color=base_color)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout), out_dir


def test_render_cover_wechat_ratio(tmp_path):
    payload = {
        "inputs": {"title": "储能进阶指南", "subtitle": "从入门到落地", "style": "杂志简约", "ratio": "wechat_cover"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run_ok(payload, tmp_path)
    assert data["cover"] == "cover.png"
    assert len(data["files"]) == 1
    cover = Image.open(data["files"][0]["path"])
    assert cover.size == (900, 383)
    assert data["files"][0]["kind"] == "image"


def test_render_cover_without_subtitle(tmp_path):
    payload = {
        "inputs": {"title": "只用标题的封面", "style": "国潮", "ratio": "xhs_first"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run_ok(payload, tmp_path)
    cover = Image.open(data["files"][0]["path"])
    assert cover.size == (1080, 1440)


def test_render_cover_gradient_darkest_at_bottom(tmp_path):
    """渐变遮罩应在底边最暗（约 60% 黑），向上渐透明。"""
    payload = {
        "inputs": {"title": "短标题", "subtitle": "短副标题", "style": "x", "ratio": "wechat_cover"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run_ok(payload, tmp_path, base_color=(200, 200, 200))
    cover = Image.open(data["files"][0]["path"]).convert("RGB")
    _, height = cover.size
    gradient_h = int(height * 0.30)
    # 探测左侧远离文字的列（文字从 pad>=48 起，角标在右侧）
    probe_x = 40
    bottom_px = cover.getpixel((probe_x, height - 2))
    above_px = cover.getpixel((probe_x, height - gradient_h - 10))
    assert sum(bottom_px) < sum(above_px), (bottom_px, above_px)
    # 底边应被显著压暗（>=30%）
    assert sum(bottom_px) < 0.70 * 3 * 200


def test_render_cover_relative_output_dir_requires_outputs_dir(tmp_path):
    """相对 output_dir 且未设置 OUTPUTS_DIR 时应报错退出，而非写入 cwd。"""
    payload = {
        "inputs": {
            "title": "储能进阶指南",
            "style": "杂志简约",
            "ratio": "wechat_cover",
            "output_dir": "relative_runs",
        },
        "output": {"image_prompt": "x"},
    }
    proc, _ = _run(payload, tmp_path, unset_outputs_dir=True)
    assert proc.returncode != 0
    assert proc.stderr.strip()
    assert not (Path.cwd() / "relative_runs").exists()


def test_render_cover_rejects_missing_image(tmp_path):
    payload = {"inputs": {"title": "x", "style": "y", "ratio": "video_cover"}, "output": {}}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload), capture_output=True, text=True,
        env={**os.environ, "OUTPUTS_DIR": str(tmp_path)}, timeout=60, check=False,
    )
    assert proc.returncode != 0
