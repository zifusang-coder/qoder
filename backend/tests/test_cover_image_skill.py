"""cover-image 技能定义与执行器 imagegen 钩子测试。"""

import dataclasses
import io
import json
import uuid

import pytest
from PIL import Image

from app.llm.types import Usage
from app.skills.executor import SkillExecutor
from app.skills.manifest import LoadedSkill
from app.skills.registry import get_registry


def _png_bytes(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 90)).save(buf, format="PNG")
    return buf.getvalue()


class FakeLLMGateway:
    """按队列依次返回预设响应的网关桩。"""

    def __init__(self):
        self.responses: list[str] = []
        self.last_usage = Usage(11, 7)

    async def complete(self, messages, **kwargs):
        assert self.responses, "FakeLLMGateway.responses 为空"
        return self.responses.pop(0)


@pytest.fixture
def tenant_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def fake_llm_gateway() -> FakeLLMGateway:
    return FakeLLMGateway()


def test_manifest_declares_imagegen():
    skill = get_registry().get("cover-image")
    assert skill.manifest.imagegen is True
    props = skill.manifest.inputs["properties"]
    assert props["ratio"]["enum"] == ["wechat_cover", "xhs_first", "video_cover"]
    assert set(skill.manifest.inputs["required"]) == {"title", "style", "ratio"}


def test_manifest_defaults_to_no_imagegen():
    skill = get_registry().get("xhs-cards")
    assert skill.manifest.imagegen is False


async def test_executor_calls_imagegen_and_injects_image(
    monkeypatch, tmp_path, db_session, tenant_id, fake_llm_gateway
):
    registry = get_registry()
    skill = registry.get("cover-image")
    # 伪 LLM：返回图像描述 JSON
    fake_llm_gateway.responses = [
        json.dumps(
            {
                "image_prompt": "极简中国山水插画，大量留白，柔和蓝绿",
                "negative_prompt": "text, words, letters",
            }
        )
    ]
    captured = {}

    async def fake_generate_image(
        prompt, *, size, negative_prompt=None, session, tenant_id, **kw
    ):
        captured["prompt"] = prompt
        captured["size"] = size
        captured["negative_prompt"] = negative_prompt
        img = tmp_path / "base.png"
        img.write_bytes(_png_bytes(*size))
        return {"path": str(img), "width": size[0], "height": size[1]}

    monkeypatch.setattr("app.skills.executor.generate_image", fake_generate_image)
    # 伪后处理脚本：直接回显收到的 payload
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import json,sys\n"
        "payload=json.load(sys.stdin)\n"
        "print(json.dumps({'echo': payload}))\n",
        encoding="utf-8",
    )
    # frozen dataclass：用 dataclasses.replace 构造替换后的技能并注入注册表
    patched = LoadedSkill(
        manifest=dataclasses.replace(skill.manifest, postprocess=str(stub)),
        prompt=skill.prompt,
    )
    monkeypatch.setattr(
        registry, "_skills", {**registry._skills, "cover-image": patched}
    )
    executor = SkillExecutor(registry, fake_llm_gateway, db_session, tenant_id)
    result = await executor.run(
        "cover-image",
        {"title": "储能进阶指南", "style": "杂志简约", "ratio": "wechat_cover"},
    )
    echo = result.data["echo"]
    assert captured["prompt"] == "极简中国山水插画，大量留白，柔和蓝绿"
    assert captured["size"] == (900, 383)
    assert captured["negative_prompt"] == "text, words, letters"
    assert echo["output"]["image"]["width"] == 900
    assert echo["output"]["image"]["height"] == 383
    assert echo["output"]["image"]["path"].endswith("base.png")
