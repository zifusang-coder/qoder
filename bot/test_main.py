import pytest
from httpx import ASGITransport, AsyncClient

from bot.main import app
from bot.settings import get_settings

# 兼容 backend 的 asyncio 配置：无论 rootdir 是否找到 backend/pyproject
# （asyncio_mode=auto）或回退到默认 strict 模式，marker 均可用。
pytestmark = pytest.mark.asyncio

LOGIN_URL = "/sessions/xiaohongshu/login"


@pytest.fixture(autouse=True)
def fresh_bot_settings(monkeypatch):
    """每个用例使用全新 settings，避免全局 lru_cache 泄漏状态。"""
    monkeypatch.setenv("BOT_TOKEN", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_health_is_public_without_token():
    async with _client() as c:
        resp = await c.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_stub_route_without_token_is_401(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "sekret")
    get_settings.cache_clear()
    async with _client() as c:
        resp = await c.post(LOGIN_URL)
    assert resp.status_code == 401
    assert resp.json()["code"] == "bot_unauthorized"


async def test_stub_route_with_wrong_token_is_401(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "sekret")
    get_settings.cache_clear()
    async with _client() as c:
        resp = await c.post(LOGIN_URL, headers={"Authorization": "Bearer nope"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "bot_unauthorized"


async def test_stub_route_with_empty_configured_token_is_503():
    # BOT_TOKEN 未配置（空）时，非 /health 接口一律 503 bot_disabled
    async with _client() as c:
        resp = await c.post(LOGIN_URL, headers={"Authorization": "Bearer whatever"})
    assert resp.status_code == 503
    assert resp.json()["code"] == "bot_disabled"


async def test_login_route_with_correct_token_without_body_is_422(monkeypatch):
    # 登录接口已实现：缺 {account_id} 请求体返回 422，而不进入业务逻辑
    monkeypatch.setenv("BOT_TOKEN", "sekret")
    get_settings.cache_clear()
    async with _client() as c:
        resp = await c.post(LOGIN_URL, headers={"Authorization": "Bearer sekret"})
    assert resp.status_code == 422


async def test_require_token_constant_time_compare(monkeypatch):
    # require_token 用 secrets.compare_digest：同令牌放行、不同令牌 401
    from fastapi.security import HTTPAuthorizationCredentials

    from bot.auth import BotHTTPError, require_token

    monkeypatch.setenv("BOT_TOKEN", "sekret")
    get_settings.cache_clear()
    require_token(HTTPAuthorizationCredentials(scheme="Bearer", credentials="sekret"))
    with pytest.raises(BotHTTPError) as excinfo:
        require_token(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="nope")
        )
    assert excinfo.value.status_code == 401
    assert excinfo.value.code == "bot_unauthorized"
