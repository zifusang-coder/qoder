"""bot_client 六个端点封装：令牌头、payload 形状与错误映射测试。"""

import json

import httpx
import pytest
import respx

from app.config import get_settings
from app.errors import AppError
from app.services.bot_client import (
    bot_check_session,
    bot_confirm,
    bot_login,
    bot_login_status,
    bot_publish,
    bot_task_status,
)

BOT_URL = "http://127.0.0.1:8090"
BOT_TOKEN = "bot-secret-token"
AUTH = f"Bearer {BOT_TOKEN}"


@pytest.fixture
def bot_configured(monkeypatch):
    monkeypatch.setenv("BOT_URL", BOT_URL)
    monkeypatch.setenv("BOT_TOKEN", BOT_TOKEN)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def bot_unconfigured(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@respx.mock
async def test_bot_publish_sends_token_and_draft_payload(bot_configured):
    route = respx.post(f"{BOT_URL}/publish").mock(
        return_value=httpx.Response(
            200,
            json={
                "task_id": "task-1",
                "state": "awaiting_confirm",
                "screenshot": "bot/task-1/screen-1.png",
            },
        )
    )

    result = await bot_publish(
        "xiaohongshu",
        "acc-1",
        mode="draft",
        title="标题",
        body_text="正文",
        media_paths=["/data/outputs/bot-media/v.mp4"],
        cover=None,
        tags=[],
        category=None,
    )

    assert result["task_id"] == "task-1"
    request = route.calls[0].request
    assert request.headers["authorization"] == AUTH
    payload = json.loads(request.content)
    assert payload["platform"] == "xiaohongshu"
    assert payload["account_id"] == "acc-1"
    assert payload["mode"] == "draft"
    assert payload["content"] == {
        "title": "标题",
        "body_text": "正文",
        "media": ["/data/outputs/bot-media/v.mp4"],
        "cover": None,
        "tags": [],
        "category": None,
    }


@respx.mock
async def test_bot_confirm_posts_and_returns_state(bot_configured):
    route = respx.post(f"{BOT_URL}/publish/task-1/confirm").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "published",
                "external_id": "ext-1",
                "url": "https://example.com/p/1",
                "screenshot": "bot/task-1/screen-1.png",
            },
        )
    )

    result = await bot_confirm("task-1")

    assert result["state"] == "published"
    assert route.calls[0].request.headers["authorization"] == AUTH


@respx.mock
async def test_bot_task_status_gets_payload(bot_configured):
    route = respx.get(f"{BOT_URL}/publish/task-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "awaiting_confirm",
                "external_id": None,
                "url": None,
                "screenshot": "bot/task-1/screen-1.png",
                "created_at": "2026-12-01T00:00:00+00:00",
            },
        )
    )

    result = await bot_task_status("task-1")

    assert result["state"] == "awaiting_confirm"
    assert route.calls[0].request.headers["authorization"] == AUTH


@respx.mock
async def test_bot_login_posts_account_id(bot_configured):
    route = respx.post(f"{BOT_URL}/sessions/xiaohongshu/login").mock(
        return_value=httpx.Response(
            200,
            json={"session_id": "sess-1", "qr_png_base64": "qr-data"},
        )
    )

    result = await bot_login("xiaohongshu", "acc-1")

    assert result["session_id"] == "sess-1"
    request = route.calls[0].request
    assert request.headers["authorization"] == AUTH
    assert json.loads(request.content) == {"account_id": "acc-1"}


@respx.mock
async def test_bot_login_status_polls_session(bot_configured):
    route = respx.get(f"{BOT_URL}/sessions/xiaohongshu/login/sess-1").mock(
        return_value=httpx.Response(
            200,
            json={"state": "confirmed", "account_id": "acc-1"},
        )
    )

    result = await bot_login_status("xiaohongshu", "sess-1")

    assert result["state"] == "confirmed"
    assert route.calls[0].request.headers["authorization"] == AUTH


@respx.mock
async def test_bot_check_session_returns_validity(bot_configured):
    route = respx.get(f"{BOT_URL}/sessions/xiaohongshu/acc-1").mock(
        return_value=httpx.Response(
            200,
            json={"valid": True, "checked_at": "2026-12-01T00:00:00+00:00"},
        )
    )

    result = await bot_check_session("xiaohongshu", "acc-1")

    assert result["valid"] is True
    assert route.calls[0].request.headers["authorization"] == AUTH


@pytest.mark.parametrize(
    "call",
    [
        lambda: bot_publish(
            "xiaohongshu",
            "acc-1",
            mode="draft",
            title="t",
            body_text="b",
            media_paths=[],
            cover=None,
            tags=[],
            category=None,
        ),
        lambda: bot_confirm("task-1"),
        lambda: bot_task_status("task-1"),
        lambda: bot_login("xiaohongshu", "acc-1"),
        lambda: bot_login_status("xiaohongshu", "sess-1"),
        lambda: bot_check_session("xiaohongshu", "acc-1"),
    ],
)
async def test_unconfigured_token_raises_503(bot_unconfigured, call):
    with pytest.raises(AppError) as excinfo:
        await call()
    assert excinfo.value.code == "bot_not_configured"
    assert excinfo.value.status == 503
    assert excinfo.value.message == "publisher-bot 未配置"


@respx.mock
async def test_bot_error_maps_code_message_and_status(bot_configured):
    respx.post(f"{BOT_URL}/publish").mock(
        return_value=httpx.Response(
            400,
            json={"code": "invalid_media_path", "message": "媒体路径必须位于 OUTPUTS_DIR 下"},
        )
    )

    with pytest.raises(AppError) as excinfo:
        await bot_publish(
            "xiaohongshu",
            "acc-1",
            mode="draft",
            title="t",
            body_text="b",
            media_paths=["/etc/passwd"],
            cover=None,
            tags=[],
            category=None,
        )
    assert excinfo.value.code == "invalid_media_path"
    assert excinfo.value.status == 400
    assert "OUTPUTS_DIR" in excinfo.value.message


@respx.mock
async def test_bot_5xx_status_passes_through(bot_configured):
    respx.post(f"{BOT_URL}/publish").mock(
        return_value=httpx.Response(
            500,
            json={"code": "publish_start_failed", "message": "发布草稿填写失败：boom"},
        )
    )

    with pytest.raises(AppError) as excinfo:
        await bot_publish(
            "xiaohongshu",
            "acc-1",
            mode="draft",
            title="t",
            body_text="b",
            media_paths=[],
            cover=None,
            tags=[],
            category=None,
        )
    assert excinfo.value.code == "publish_start_failed"
    assert excinfo.value.status == 500


@respx.mock
async def test_bot_unreachable_is_sanitized_502(bot_configured):
    respx.post(f"{BOT_URL}/publish").mock(
        side_effect=httpx.ConnectError("failed http://127.0.0.1:8090")
    )

    with pytest.raises(AppError) as excinfo:
        await bot_publish(
            "xiaohongshu",
            "acc-1",
            mode="draft",
            title="t",
            body_text="b",
            media_paths=[],
            cover=None,
            tags=[],
            category=None,
        )
    assert excinfo.value.code == "bot_unreachable"
    assert excinfo.value.status == 502
    assert "127.0.0.1" not in excinfo.value.message
