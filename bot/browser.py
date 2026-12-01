"""Playwright Chromium 封装：真实导入延迟到方法内，测试经 set_backend 注入 fake。"""

import json
from pathlib import Path
from typing import Any

from bot.pages import DEFAULT_QR_SELECTOR, LOGIN_WAIT_TIMEOUT_MS, SCANNED_HINT_SELECTOR
from bot.settings import get_settings


class BrowserBackend:
    async def launch_chromium(self, storage_state: dict | None = None) -> Any:
        from playwright.async_api import async_playwright

        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=True)
        return await browser.new_context(storage_state=storage_state)

    async def new_page(self, context: Any, url: str) -> Any:
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded")
        return page

    async def capture_qr_png(self, page: Any, selector: str | None = None) -> str:
        import base64

        shot = await page.locator(selector or DEFAULT_QR_SELECTOR).screenshot()
        return base64.b64encode(shot).decode("ascii")

    async def wait_login(self, page: Any) -> bool:
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        try:
            await page.wait_for_url(
                lambda url: "/login" not in url, timeout=LOGIN_WAIT_TIMEOUT_MS
            )
            return True
        except PlaywrightTimeout:
            return False

    async def is_scanned(self, page: Any) -> bool:
        return await page.locator(SCANNED_HINT_SELECTOR).count() > 0

    async def is_logged_in(self, page: Any, login_url: str) -> bool:
        return not page.url.startswith(login_url)

    async def storage_state(self, context: Any) -> dict:
        return await context.storage_state()

    async def close(self, context: Any) -> None:
        await context.close()


_backend: BrowserBackend = BrowserBackend()


def get_backend() -> BrowserBackend:
    return _backend


def set_backend(backend: Any) -> None:
    global _backend
    _backend = backend


def reset_backend() -> None:
    set_backend(BrowserBackend())


async def launch_chromium(storage_state: dict | None = None) -> Any:
    return await get_backend().launch_chromium(storage_state)


async def capture_qr_png(page: Any, selector: str | None = None) -> str:
    return await get_backend().capture_qr_png(page, selector)


def profile_path(account_id: str) -> Path:
    return get_settings().browser_profiles_dir / f"{account_id}.json"


def load_profile(account_id: str) -> dict | None:
    path = profile_path(account_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_profile(account_id: str, state: dict) -> None:
    path = profile_path(account_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
