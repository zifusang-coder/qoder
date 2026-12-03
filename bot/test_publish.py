"""发布草稿与人工确认测试：注入 fake browser 后端与 no-op 延迟/可拨时钟。"""

import asyncio
import contextlib
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from bot import browser
from bot import tasks as task_service
from bot.auth import BotHTTPError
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
        self.launch_gate: asyncio.Event | None = None
        self.fail_on_new_page = False
        self.fail_on_fill = False
        self.fail_on_submit = False
        self.fail_on_launch = False
        self.scrape_result = {
            "external_id": "ext-123",
            "url": "https://creator.example.com/post/ext-123",
        }
        self.close_calls = 0

    async def launch_chromium(self, storage_state: dict | None = None) -> FakeContext:
        if self.fail_on_launch:
            raise RuntimeError("fake launch boom")
        if self.launch_gate is not None and not self.launch_gate.is_set():
            await self.launch_gate.wait()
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


async def test_confirm_cancelled_mid_delay_converges_failed_and_releases_context(publish_env):
    """确认协程在随机延迟中被取消：任务收敛 failed、上下文释放、后续 GET 可见。"""
    backend = publish_env
    task = await _start()
    entered = asyncio.Event()

    async def hanging_delay(seconds: float) -> None:
        entered.set()
        await asyncio.Future()  # 永不完成：模拟 30–120s 延迟期间被取消

    task_service.set_delay_fn(hanging_delay)
    confirm = asyncio.create_task(task_service.confirm_task(task.task_id))
    await entered.wait()
    confirm.cancel()
    with pytest.raises(asyncio.CancelledError):
        await confirm
    stored = TASKS[task.task_id]
    assert stored.state == "failed"
    assert "confirm_interrupted" in stored.error
    assert stored.content is None
    assert backend.contexts[0].closed
    assert backend.close_calls == 1
    async with _client() as c:
        get = await c.get(f"/publish/{task.task_id}", headers=AUTH)
    assert get.json()["state"] == "failed"
    assert "confirm_interrupted" in get.json()["error"]


async def test_confirm_cancelled_while_waiting_account_lock_converges_failed(publish_env):
    """确认协程在等待账号锁时被取消：同样收敛 failed 并释放自己的上下文。"""
    backend = publish_env
    backend.submit_gate = asyncio.Event()
    first = await _start(title="T1")
    second = await _start(title="T2")
    confirming_a = asyncio.create_task(task_service.confirm_task(first.task_id))
    for _ in range(8):
        await asyncio.sleep(0)
    confirming_b = asyncio.create_task(task_service.confirm_task(second.task_id))
    for _ in range(8):
        await asyncio.sleep(0)
    confirming_b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await confirming_b
    stored = TASKS[second.task_id]
    assert stored.state == "failed"
    assert "confirm_interrupted" in stored.error
    assert backend.contexts[1].closed  # B 自己的上下文已释放，A 的仍在提交中
    backend.submit_gate.set()
    await confirming_a
    assert TASKS[first.task_id].state == "published"


async def test_concurrent_same_task_id_single_registration_no_leak(publish_env):
    """并发同 task_id：查重与注册原子，恰一个成功、一个 409，无上下文泄漏。"""
    backend = publish_env
    backend.launch_gate = asyncio.Event()
    starts = [
        asyncio.create_task(
            task_service.start_publish("xiaohongshu", "acc-1", "draft", _content(), "race-id")
        )
        for _ in range(2)
    ]
    for _ in range(8):
        await asyncio.sleep(0)
    backend.launch_gate.set()
    results = await asyncio.gather(*starts, return_exceptions=True)
    ok = [r for r in results if isinstance(r, task_service.BotTask)]
    conflicts = [r for r in results if isinstance(r, BotHTTPError)]
    assert len(ok) == 1
    assert len(conflicts) == 1
    assert conflicts[0].status_code == 409
    assert conflicts[0].code == "task_exists"
    assert len(backend.contexts) == 1  # 只有胜者启动了上下文
    assert TASKS["race-id"].state == "awaiting_confirm"


async def test_launch_failure_returns_error_envelope_and_failed_task(publish_env):
    backend = publish_env
    backend.fail_on_launch = True
    async with _client() as c:
        resp = await c.post("/publish", headers=AUTH, json=_publish_payload())
    assert resp.status_code == 500
    body = resp.json()
    assert body["code"] == "browser_launch_failed"
    assert "fake launch boom" in body["message"]
    task = next(iter(TASKS.values()))
    assert task.state == "failed"
    assert task.content is None
    assert backend.close_calls == 0  # 启动失败无上下文可释放


async def test_fill_waits_for_inflight_confirm_on_same_account(publish_env):
    """同账号串行覆盖填表阶段：A 提交占锁期间，B 的填写必须等待。"""
    backend = publish_env
    backend.submit_gate = asyncio.Event()
    first = await _start(title="T1")
    confirming = asyncio.create_task(task_service.confirm_task(first.task_id))
    for _ in range(8):
        await asyncio.sleep(0)
    assert backend.submitted == []  # A 的提交停在闸门上，占着账号锁
    filling = asyncio.create_task(
        task_service.start_publish("xiaohongshu", "acc-1", "draft", _content("T2"))
    )
    for _ in range(8):
        await asyncio.sleep(0)
    assert len(backend.contexts) == 1  # B 未启动第二个上下文
    assert [f["title"] for f in backend.filled] == ["T1"]  # B 的填写未插入
    backend.submit_gate.set()
    second = await filling
    await confirming
    assert second.state == "awaiting_confirm"
    assert [f["title"] for f in backend.filled] == ["T1", "T2"]


# ---------- task_id 形状加固（路径穿越防护） ----------


async def test_screenshot_relpath_accepts_valid_ids():
    from bot.tasks import screenshot_relpath

    assert screenshot_relpath("abc-123") == "bot/abc-123/screen-1.png"
    assert screenshot_relpath("f" * 32) == f"bot/{'f' * 32}/screen-1.png"


@pytest.mark.parametrize(
    "task_id",
    [
        "../escape",
        "a/b",
        "a\\b",
        "..",
        "task id with space",
        "task;id",
        "a" * 65,
        "",
    ],
)
async def test_screenshot_relpath_rejects_invalid_ids(task_id):
    from bot.tasks import screenshot_relpath

    with pytest.raises(BotHTTPError) as excinfo:
        screenshot_relpath(task_id)
    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "invalid_task_id"


async def test_publish_with_path_traversal_task_id_is_400(publish_env):
    async with _client() as c:
        resp = await c.post(
            "/publish", headers=AUTH, json=_publish_payload() | {"task_id": "../evil"}
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_task_id"
    # 非法 task_id 不进入注册表
    assert "../evil" not in TASKS


async def test_publish_with_overlong_task_id_is_400(publish_env):
    async with _client() as c:
        resp = await c.post(
            "/publish", headers=AUTH, json=_publish_payload() | {"task_id": "a" * 65}
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_task_id"


async def test_publish_with_dashed_alphanumeric_task_id_accepted(publish_env):
    async with _client() as c:
        resp = await c.post(
            "/publish", headers=AUTH, json=_publish_payload() | {"task_id": "task-42"}
        )
    assert resp.status_code == 200
    assert resp.json()["task_id"] == "task-42"
