import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "skills/cover-image/scripts/render_cover.py"


def _png_bytes(w, h):
    import io
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 60, 120)).save(buf, format="PNG")
    return buf.getvalue()


def _run(payload, tmp_path):
    base = tmp_path / "base.png"
    base.write_bytes(_png_bytes(1203, 512))
    payload["output"]["image"] = {"path": str(base), "width": 1203, "height": 512}
    out_dir = tmp_path / "runs" / uuid.uuid4().hex
    env = {**os.environ, "OUTPUTS_DIR": str(out_dir)}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout), out_dir


def test_render_cover_wechat_ratio(tmp_path):
    payload = {
        "inputs": {"title": "储能进阶指南", "subtitle": "从入门到落地", "style": "杂志简约", "ratio": "wechat_cover"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run(payload, tmp_path)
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
    data, _ = _run(payload, tmp_path)
    cover = Image.open(data["files"][0]["path"])
    assert cover.size == (1080, 1440)


def test_render_cover_rejects_missing_image(tmp_path):
    payload = {"inputs": {"title": "x", "style": "y", "ratio": "video_cover"}, "output": {}}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload), capture_output=True, text=True,
        env={**os.environ, "OUTPUTS_DIR": str(tmp_path)}, timeout=60,
    )
    assert proc.returncode != 0
