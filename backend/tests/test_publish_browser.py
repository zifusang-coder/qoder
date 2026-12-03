"""BrowserAdapter 草稿发布：素材落盘 outputs、payload 形状与失败传播测试。"""

import json
from pathlib import Path

import httpx
import pytest
import respx

from app.config import get_settings
from app.errors import AppError
from app.models.publish import PlatformAccount
from app.publish.base import PublishConfigError, PublishContent, PublishMedia
from app.publish.browser import BrowserAdapter
from app.security import encrypt_secret

BOT_URL = "http://127.0.0.1:8090"
PUBLISH_URL = f"{BOT_URL}/publish"


@pytest.fixture
def browser_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_URL", BOT_URL)
    monkeypatch.setenv("BOT_TOKEN", "bot-token")
    monkeypatch.setenv("OUTPUTS_DIR", str(tmp_path / "outputs"))
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


class FakeStorage:
    def __init__(self, files=None):
        self.files = files or {}
        self.calls = []

    def read_bytes(self, project_id, relpath):
        self.calls.append((project_id, relpath))
        if relpath not in self.files:
            raise FileNotFoundError(relpath)
        return self.files[relpath]


def _account():
    return PlatformAccount(
        tenant_id="t",
        platform="xiaohongshu",
        name="小红书号",
        credential_enc=encrypt_secret("{}"),
        status="active",
        meta={},
    )


def _content():
    return PublishContent(
        project_id="p1",
        title="标题",
        body="正文",
        kind="note",
        media=(PublishMedia("v.mp4", "video", "media/v.mp4"),),
        cover_path="cover.png",
    )


@respx.mock
async def test_publish_materializes_media_into_outputs(browser_env):
    storage = FakeStorage(
        {"media/v.mp4": b"video-bytes", "cover.png": b"cover-bytes"}
    )
    route = respx.post(PUBLISH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "task_id": "task-1",
                "state": "awaiting_confirm",
                "screenshot": "bot/task-1/screen-1.png",
            },
        )
    )

    result = await BrowserAdapter(platform="xiaohongshu").publish(
        account=_account(), content=_content(), storage=storage
    )

    assert result.external_id == "task-1"
    assert result.url is None
    assert result.raw == {
        "state": "awaiting_confirm",
        "screenshot": "bot/task-1/screen-1.png",
        "task_id": "task-1",
    }

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer bot-token"
    payload = json.loads(request.content)
    assert payload["platform"] == "xiaohongshu"
    assert payload["account_id"]
    assert payload["mode"] == "draft"
    outputs_root = get_settings().outputs_dir.resolve()
    media_path = Path(payload["content"]["media"][0])
    assert media_path.is_relative_to(outputs_root)
    assert media_path.read_bytes() == b"video-bytes"
    cover_path = Path(payload["content"]["cover"])
    assert cover_path.is_relative_to(outputs_root)
    assert cover_path.read_bytes() == b"cover-bytes"
    assert payload["content"]["title"] == "标题"
    assert payload["content"]["body_text"] == "正文"
    assert payload["content"]["tags"] == []
    assert payload["content"]["category"] is None
    assert storage.calls == [("p1", "media/v.mp4"), ("p1", "cover.png")]


@respx.mock
async def test_publish_without_media_and_cover_omits_them(browser_env):
    route = respx.post(PUBLISH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "task_id": "task-2",
                "state": "awaiting_confirm",
                "screenshot": "bot/task-2/screen-1.png",
            },
        )
    )
    content = PublishContent(
        project_id="p1", title="标题", body="正文", kind="note"
    )

    await BrowserAdapter(platform="kuaishou").publish(
        account=_account(), content=content, storage=FakeStorage()
    )

    payload = json.loads(route.calls[0].request.content)
    assert payload["platform"] == "kuaishou"
    assert payload["content"]["media"] == []
    assert payload["content"]["cover"] is None


@respx.mock
async def test_publish_missing_media_raises_without_http(browser_env):
    route = respx.post(PUBLISH_URL).mock(
        return_value=httpx.Response(200, json={})
    )

    with pytest.raises(PublishConfigError, match="素材文件不可用"):
        await BrowserAdapter(platform="xiaohongshu").publish(
            account=_account(), content=_content(), storage=FakeStorage()
        )

    assert not route.called


@respx.mock
async def test_publish_bot_error_propagates_as_app_error(browser_env):
    storage = FakeStorage(
        {"media/v.mp4": b"video-bytes", "cover.png": b"cover-bytes"}
    )
    respx.post(PUBLISH_URL).mock(
        return_value=httpx.Response(
            400,
            json={
                "code": "invalid_media_path",
                "message": "媒体路径必须位于 OUTPUTS_DIR 下",
            },
        )
    )

    with pytest.raises(AppError) as excinfo:
        await BrowserAdapter(platform="xiaohongshu").publish(
            account=_account(), content=_content(), storage=storage
        )
    assert excinfo.value.code == "invalid_media_path"
    assert excinfo.value.status == 400


async def test_publish_without_bot_token_is_503(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_TOKEN", "")
    monkeypatch.setenv("OUTPUTS_DIR", str(tmp_path / "outputs"))
    get_settings.cache_clear()
    storage = FakeStorage(
        {"media/v.mp4": b"video-bytes", "cover.png": b"cover-bytes"}
    )

    with pytest.raises(AppError) as excinfo:
        await BrowserAdapter(platform="xiaohongshu").publish(
            account=_account(), content=_content(), storage=storage
        )
    assert excinfo.value.code == "bot_not_configured"
    assert excinfo.value.status == 503

    get_settings.cache_clear()
