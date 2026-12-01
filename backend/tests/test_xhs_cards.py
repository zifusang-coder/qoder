import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image


def test_render_cards_produces_png(tmp_path):
    root = Path(__file__).resolve().parents[2]
    out = root / "outputs" / "_test_cards" / uuid.uuid4().hex
    payload = {
        "inputs": {
            "output_dir": str(out),
            "theme": "warm",
            "max_cards": 3,
        },
        "output": {
            "cards": [
                {"heading": "AI 写作的三个误区", "lines": ["误区一：只追热点", "误区二：不做复盘"]},
                {"heading": "误区一", "lines": ["只追热点会让账号失去定位。"]},
            ]
        },
    }
    try:
        proc = subprocess.run(
            [sys.executable, str(root / "skills/xhs-cards/scripts/render_cards.py")],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            check=True,
            env={**os.environ, "OUTPUTS_DIR": str(root / "outputs")},
        )
        data = json.loads(proc.stdout)
        assert data["count"] == 2
        for card in data["cards"]:
            with Image.open(card["path"]) as image:
                assert image.size == (1080, 1440)
                assert image.format == "PNG"
    finally:
        shutil.rmtree(out, ignore_errors=True)
        try:
            out.parent.rmdir()
        except OSError:
            pass


def test_single_card_rejected(tmp_path):
    root = Path(__file__).resolve().parents[2]
    out = root / "outputs" / "_test_cards" / uuid.uuid4().hex
    payload = {
        "inputs": {"output_dir": str(out), "theme": "warm", "max_cards": 3},
        "output": {"cards": [{"heading": "只有一张", "lines": ["孤卡"]}]},
    }
    try:
        proc = subprocess.run(
            [sys.executable, str(root / "skills/xhs-cards/scripts/render_cards.py")],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "OUTPUTS_DIR": str(root / "outputs")},
        )
        assert proc.returncode != 0
        assert "至少需要 2 张" in proc.stderr
        assert proc.stdout.strip() == ""
        assert not out.exists()
    finally:
        shutil.rmtree(out, ignore_errors=True)
        try:
            out.parent.rmdir()
        except OSError:
            pass


def test_missing_cards_fails(tmp_path):
    root = Path(__file__).resolve().parents[2]
    payload = {"inputs": {"output_dir": str(root / "outputs" / "_test_cards" / uuid.uuid4().hex)}, "output": {}}
    proc = subprocess.run(
        [sys.executable, str(root / "skills/xhs-cards/scripts/render_cards.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "OUTPUTS_DIR": str(root / "outputs")},
    )
    assert proc.returncode != 0
    assert "缺少 cards" in proc.stderr
    assert proc.stdout.strip() == ""