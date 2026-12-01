"""发布草稿与人工确认测试：注入 fake browser 后端与 no-op 延迟/可拨时钟。"""

import asyncio
import contextlib
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from bot import browser
from bot import tasks as task_service
from bot.main import app
from bot.settings import get_settings
from bot.tasks import TASK_TTL_SECONDS, TASKS

pytestmark = pytest.mark.asyncio

AUTH = {"Authorization": "Bearer sekret"}

TITLE_MARK = "TITLEMARK"
BODY_MARK = "SECRETBODY"


class FakePage:
    def __init__(self, url: str) -> None:
        self.url = url
        self.title_text: str | None = None


class FakeContext:
    def __init__(self, storage_state: dict | None) -> None:
        self.storage_state_value = storage_state
        self.closed = False


class FakeBackend:
    def __init__(self) -> None:
        self.contexts: list[FakeContext] = []
        self.pages: list[FakePage] = []
        self.filled: list[dict] = []
        self.submitted: list[str] = []
        self.submit_gate: asyncio.Event | None = None
        self.fail_on_new_page = False
        self.fail_on_fill = False
        self.fail_on_submit = False
        self.scrape_result = {
            "external_id": "ext-123",
            "url": "https://creator.example.com/post/ext-123",
        }
        self.close_calls = 0

    async def launch_chromium(self, storage_state: dict | None = None) -> FakeContext:
        context = FakeContext(storage_state)
        self.contexts.append(context)
        return context

    async def new_page(self, context: FakeContext, url: str) -> FakePage:
        if self.fail_on_new_page:
            raise RuntimeError("fake new_page boom")
        page = FakePage(url)
        self.pages.append(page)
        return page

    async def fill_publish_form(self, page: FakePage, content: dict, selectors: dict) -> None:
        if self.fail_on_fill:
            raise RuntimeError("fake fill boom")
        self.filled.append(dict(content))
        page.title_text = content["title"]

    async def submit_publish(self, page: FakePage, selectors: dict) -> None:
        if self.submit_gate is not None and not self.submit_gate.is_set():
            await self.submit_gate.wait()
        if self.fail_on_submit:
            raise RuntimeError("fake submit boom")
        self.submitted.append(page.title_text or "untitled")

    async def scrape_publish_result(self, page: FakePage) -> dict:
        return dict(self.scrape_result)

    async def capture_screen_png(self, page: FakePage, path) -> None:
        from pathlib import Path

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fake-screen")

    async def storage_state(self, context: FakeContext) -> dict:
        return {"cookies": [{"name": "sid", "value": "fake"}]}

    async def close(self, context: FakeContext) -> None:
        if context.closed:
            raise RuntimeError("context already closed")
        context.closed = True
        self.close_calls += 1


async def _no_delay(seconds: float) -> None:
    return None


@pytest_asyncio.fixture(autouse=True)
async def publish_env(monkeypatch, tmp_path):
    """全新设置 + fake 后端 + no-op 延迟；收尾时清空注册表并善后后台协程。"""
    monkeypatch.setenv("BOT_TOKEN", "sekret")
    monkeypatch.setenv("BROWSER_PROFILES_DIR", str(tmp_path / "browser-profiles"))
    monkeypatch.setenv("OUTPUTS_DIR", str(tmp_path / "outputs"))
    get_settings.cache_clear()
    task_service.reset_registry()
    backend = FakeBackend()
    browser.set_backend(backend)
    task_service.set_delay_fn(_no_delay)
    yield backend
    pending = task_service.reset_registry()
    if pending is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await pending
    browser.reset_backend()
    get_settings.cache_clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _content(title: str = TITLE_MARK, media: list[str] | None = None, cover: str | None = None) -> dict:
    return {
        "title": title,
        "body_html": f"<p>{BODY_MARK}</p>",
        "body_text": None,
        "media": media or [],
        "cover": cover,
        "tags": ["tag1"],
        "category": "cat1",
    }


def _publish_payload(title: str = TITLE_MARK, media: list[str] | None = None,
                     cover: str | None = None, mode: str = "draft") -> dict:
    return {
        "platform": "xiaohongshu",
        "account_id": "acc-1",
        "mode": mode,
        "content": _content(title, media, cover),
    }


async def _start(platform: str = "xiaohongshu", account_id: str = "acc-1",
                 title: str = TITLE_MARK, media: list[str] | None = None) -> "task_service.BotTask":
    return await task_service.start_publish(platform, account_id, "draft", _content(title, media))


async def test_draft_happy_path_returns_awaiting_confirm_and_screenshot(publish_env):
    backend = publish_env
    outputs = get_settings().outputs_dir
    browser.save_profile("acc-1", {"cookies": []})
    # 嵌套但在 outputs 目录内的媒体路径必须放行
    media = str(outputs / "media" / "sub" / "a.png")
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload(media=[media]))
    assert resp.status_code == 200
    body = resp.json()
    task_id = body["task_id"]
    assert body["state"] == "awaiting_confirm"
    assert body["screenshot"] == f"bot/{task_id}/screen-1.png"
    shot = outputs / "bot" / task_id / "screen-1.png"
    assert shot.read_bytes() == b"fake-screen"
    assert backend.filled[0]["title"] == TITLE_MARK
    # 登录态 profile 被用于启动上下文，但绝不出现在响应里
    assert backend.contexts[0].storage_state_value == {"cookies": []}
    assert "cookies" not in json.dumps(body)
    assert TASKS[task_id].state == "awaiting_confirm"


async def test_mode_confirm_in_publish_body_is_rejected():
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload(mode="confirm"))
    assert resp.status_code == 400
    assert resp.json()["code"] == "mode_not_supported"
    assert TASKS == {}


@pytest.mark.parametrize("bad", ["/etc/passwd", "../../etc/passwd"])
async def test_media_path_escape_is_400_invalid_media_path(bad):
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload(media=[bad]))
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_media_path"
    assert TASKS == {}


async def test_cover_path_escape_is_400_invalid_media_path():
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload(cover="/etc/passwd"))
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_media_path"


async def test_unknown_platform_is_404_on_publish_routes():
    async with _client() as c:
        resp = await c.post(
            "/publish", headers=AUTH,
            json={
                "platform": "douyin", "account_id": "a", "mode": "draft",
                "content": _content(),
            },
        )
    assert resp.status_code == 404
    assert resp.json()["code"] == "platform_not_supported"


async def test_duplicate_task_id_is_409():
    async with _client() as c:
        first = await c.post("/publish", headers=AUTH, json=_publish_payload())
        task_id = first.json()["task_id"]
        second = await c.post(
            "/publish", headers=AUTH, json=_publish_payload() | {"task_id": task_id}
        )
    assert second.status_code == 409
    assert second.json()["code"] == "task_exists"


async def test_confirm_publishes_with_external_id_and_url(publish_env):
    backend = publish_env
    task = await _start()
    async with _client() as c:
        resp = await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "published"
    assert body["external_id"] == "ext-123"
    assert body["url"] == "https://creator.example.com/post/ext-123"
    assert body["screenshot"] == f"bot/{task.task_id}/screen-1.png"
    # 终态：条目保留可查询，但 content 已清空、上下文已释放
    assert TASKS[task.task_id].state == "published"
    assert TASKS[task.task_id].content is None
    assert backend.contexts[0].closed
    assert backend.close_calls == 1


async def test_confirm_failure_is_failed_error_in_get_not_content(publish_env):
    backend = publish_env
    backend.fail_on_submit = True
    task = await _start()
    async with _client() as c:
        resp = await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
        get = await c.get(f"/publish/{task.task_id}", headers=AUTH)
    assert resp.json()["state"] == "failed"
    assert "fake submit boom" in get.json()["error"]
    combined = json.dumps({"confirm": resp.json(), "get": get.json()})
    assert BODY_MARK not in combined and TITLE_MARK not in combined
    assert TASKS[task.task_id].content is None
    assert backend.contexts[0].closed


async def test_get_task_response_never_contains_content(publish_env):
    task = await _start()
    async with _client() as c:
        await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
        get = await c.get(f"/publish/{task.task_id}", headers=AUTH)
    body = get.json()
    assert body["state"] == "published"
    assert body["external_id"] == "ext-123"
    assert body["url"]
    assert body["screenshot"] == f"bot/{task.task_id}/screen-1.png"
    assert body["created_at"]
    combined = json.dumps(body)
    assert BODY_MARK not in combined and TITLE_MARK not in combined
    assert task.task_id in TASKS


async def test_same_account_confirms_are_serialized(publish_env):
    backend = publish_env
    backend.submit_gate = asyncio.Event()
    first = await _start(title="T1")
    second = await _start(title="T2")
    f1 = asyncio.create_task(task_service.confirm_task(first.task_id))
    for _ in range(4):
        await asyncio.sleep(0)
    f2 = asyncio.create_task(task_service.confirm_task(second.task_id))
    for _ in range(8):
        await asyncio.sleep(0)
    # 第一个提交停在闸门、第二个被同账号锁挡住：都未真正提交
    assert backend.submitted == []
    backend.submit_gate.set()
    await asyncio.gather(f1, f2)
    assert backend.submitted == ["T1", "T2"]
    assert TASKS[first.task_id].state == "published"
    assert TASKS[second.task_id].state == "published"
    assert backend.close_calls == 2


async def test_task_over_ttl_is_cancelled_and_context_released(publish_env):
    backend = publish_env
    clock = {"now": 1000.0}
    task_service.set_now_fn(lambda: clock["now"])
    task = await _start()
    assert task.created_at == 1000.0
    clock["now"] += TASK_TTL_SECONDS + 1
    cancelled = await task_service.sweep_expired_tasks()
    assert cancelled == 1
    assert task.state == "cancelled"
    assert backend.contexts[0].closed
    assert task.content is None
    assert task.task_id in TASKS


async def test_get_route_triggers_ttl_cancel(publish_env):
    clock = {"now": 2000.0}
    task_service.set_now_fn(lambda: clock["now"])
    task = await _start()
    clock["now"] += TASK_TTL_SECONDS + 1
    async with _client() as c:
        get = await c.get(f"/publish/{task.task_id}", headers=AUTH)
    assert get.json()["state"] == "cancelled"
    assert get.json()["error"]
    assert task.task_id in TASKS


async def test_confirm_on_cancelled_task_is_409():
    clock = {"now": 1000.0}
    task_service.set_now_fn(lambda: clock["now"])
    task = await _start()
    clock["now"] += TASK_TTL_SECONDS + 1
    await task_service.sweep_expired_tasks()
    async with _client() as c:
        resp = await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["code"] == "invalid_task_state"


async def test_confirm_on_published_task_is_409(publish_env):
    task = await _start()
    async with _client() as c:
        await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
        again = await c.post(f"/publish/{task.task_id}/confirm", headers=AUTH)
    assert again.status_code == 409
    assert again.json()["code"] == "invalid_task_state"


async def test_fill_failure_marks_task_failed_and_releases_context(publish_env):
    backend = publish_env
    backend.fail_on_fill = True
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload())
    assert resp.status_code == 500
    assert resp.json()["code"] == "publish_start_failed"
    assert len(TASKS) == 1
    task = next(iter(TASKS.values()))
    assert task.state == "failed"
    assert task.content is None
    assert task.error
    assert backend.contexts[0].closed


async def test_unknown_task_is_404_on_confirm_and_get():
    async with _client() as c:
        confirm = await c.post("/publish/nope/confirm", headers=AUTH)
        get = await c.get("/publish/nope", headers=AUTH)
    for resp in (confirm, get):
        assert resp.status_code == 404
        assert resp.json()["code"] == "task_not_found"
