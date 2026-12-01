"""扫码登录与会话管理测试：注入 fake browser 后端，绝不启动真 Chromium。"""

import base64
import json

import pytest
from httpx import ASGITransport, AsyncClient

from bot import browser
from bot.main import app
from bot.sessions import SESSION_TTL_SECONDS, SESSIONS
from bot.settings import get_settings

pytestmark = pytest.mark.asyncio

AUTH = {"Authorization": "Bearer sekret"}


class FakePage:
    def __init__(self, url: str) -> None:
        self.url = url
        self.scanned = False


class FakeContext:
    def __init__(self, storage_state: dict | None) -> None:
        self.storage_state_value = storage_state
        self.closed = False


class FakeBackend:
    def __init__(self) -> None:
        self.contexts: list[FakeContext] = []
        self.pages: list[FakePage] = []
        self.poll_script: list[str] = []
        self.creator_redirects_to_login = False

    async def launch_chromium(self, storage_state: dict | None = None) -> FakeContext:
        context = FakeContext(storage_state)
        self.contexts.append(context)
        return context

    async def new_page(self, context: FakeContext, url: str) -> FakePage:
        page = FakePage(url)
        if self.creator_redirects_to_login and "/login" not in url:
            page.url = "https://creator.xiaohongshu.com/login"
        self.pages.append(page)
        return page

    async def capture_qr_png(self, page: FakePage, selector: str | None = None) -> str:
        return base64.b64encode(b"fake-qr").decode("ascii")

    async def wait_login(self, page: FakePage) -> bool:
        step = self.poll_script.pop(0) if self.poll_script else "pending"
        if step == "confirmed":
            page.url = "https://creator.example.com/home"
            return True
        if step == "scanned":
            page.scanned = True
        return False

    async def is_scanned(self, page: FakePage) -> bool:
        return page.scanned

    async def storage_state(self, context: FakeContext) -> dict:
        return {"cookies": [{"name": "sid", "value": "fake"}]}

    async def close(self, context: FakeContext) -> None:
        context.closed = True

    async def is_logged_in(self, page: FakePage, login_url: str) -> bool:
        return not page.url.startswith(login_url)


@pytest.fixture(autouse=True)
def fake_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_TOKEN", "sekret")
    monkeypatch.setenv("BROWSER_PROFILES_DIR", str(tmp_path / "browser-profiles"))
    get_settings.cache_clear()
    SESSIONS.clear()
    backend = FakeBackend()
    browser.set_backend(backend)
    yield backend
    browser.reset_backend()
    SESSIONS.clear()
    get_settings.cache_clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _login(c: AsyncClient, platform: str = "xiaohongshu", account_id: str = "acc-1"):
    return await c.post(
        f"/sessions/{platform}/login", headers=AUTH, json={"account_id": account_id}
    )


async def test_login_returns_session_id_and_qr_png(fake_backend):
    async with _client() as c:
        resp = await _login(c)
    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"]
    assert base64.b64decode(body["qr_png_base64"]) == b"fake-qr"
    assert body["session_id"] in SESSIONS


async def test_poll_before_scan_is_pending():
    async with _client() as c:
        resp = await _login(c)
        session_id = resp.json()["session_id"]
        poll = await c.get(f"/sessions/xiaohongshu/login/{session_id}", headers=AUTH)
    assert poll.status_code == 200
    assert poll.json() == {"state": "pending", "account_id": "acc-1"}


async def test_poll_after_scan_is_scanned(fake_backend):
    async with _client() as c:
        resp = await _login(c)
        session_id = resp.json()["session_id"]
        fake_backend.poll_script = ["scanned"]
        poll = await c.get(f"/sessions/xiaohongshu/login/{session_id}", headers=AUTH)
    assert poll.status_code == 200
    assert poll.json()["state"] == "scanned"


async def test_poll_confirmed_writes_profile_file(fake_backend):
    async with _client() as c:
        resp = await _login(c, account_id="acc-9")
        session_id = resp.json()["session_id"]
        fake_backend.poll_script = ["confirmed"]
        poll = await c.get(f"/sessions/xiaohongshu/login/{session_id}", headers=AUTH)
        again = await c.get(f"/sessions/xiaohongshu/login/{session_id}", headers=AUTH)
    assert poll.json()["state"] == "confirmed"
    assert again.json()["state"] == "confirmed"
    profile_path = get_settings().browser_profiles_dir / "acc-9.json"
    assert profile_path.exists()
    assert json.loads(profile_path.read_text(encoding="utf-8"))["cookies"][0]["name"] == "sid"
    assert fake_backend.contexts[0].closed


async def test_poll_after_10_minutes_is_expired():
    async with _client() as c:
        resp = await _login(c)
        session_id = resp.json()["session_id"]
    SESSIONS[session_id].created_at -= SESSION_TTL_SECONDS + 1
    async with _client() as c:
        poll = await c.get(f"/sessions/xiaohongshu/login/{session_id}", headers=AUTH)
    assert poll.json()["state"] == "expired"


async def test_check_session_without_profile_is_invalid_and_launches_nothing(fake_backend):
    async with _client() as c:
        resp = await c.get("/sessions/xiaohongshu/acc-404", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["valid"] is False
    assert body["checked_at"]
    assert fake_backend.contexts == []


async def test_check_session_with_valid_profile_is_valid():
    browser.save_profile("acc-1", {"cookies": []})
    async with _client() as c:
        resp = await c.get("/sessions/xiaohongshu/acc-1", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["valid"] is True
    assert body["checked_at"]


async def test_check_session_with_redirect_to_login_is_invalid(fake_backend):
    browser.save_profile("acc-1", {"cookies": []})
    fake_backend.creator_redirects_to_login = True
    async with _client() as c:
        resp = await c.get("/sessions/xiaohongshu/acc-1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["valid"] is False


async def test_unknown_platform_is_404_on_all_session_routes():
    async with _client() as c:
        login = await c.post("/sessions/douyin/login", headers=AUTH, json={"account_id": "a"})
        poll = await c.get("/sessions/douyin/login/xyz", headers=AUTH)
        check = await c.get("/sessions/douyin/a", headers=AUTH)
    for resp in (login, poll, check):
        assert resp.status_code == 404
        assert resp.json()["code"] == "platform_not_supported"


async def test_poll_unknown_session_is_404():
    async with _client() as c:
        resp = await c.get("/sessions/xiaohongshu/login/nope", headers=AUTH)
    assert resp.status_code == 404
    assert resp.json()["code"] == "session_not_found"
