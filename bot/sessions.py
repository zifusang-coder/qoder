"""扫码登录会话内存状态机：pending → scanned → confirmed，超时 10 分钟转 expired。"""

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from bot import browser
from bot.pages import CREATOR_PAGES, LOGIN_PAGES, qr_selector

SESSIONS: dict[str, "LoginSession"] = {}

SESSION_TTL_SECONDS = 600


@dataclass
class LoginSession:
    session_id: str
    platform: str
    account_id: str
    context: Any
    page: Any
    created_at: float = field(default_factory=time.time)
    state: str = "pending"

    def is_expired(self) -> bool:
        return time.time() - self.created_at > SESSION_TTL_SECONDS


async def start_login(platform: str, account_id: str) -> tuple[LoginSession, str]:
    backend = browser.get_backend()
    storage_state = browser.load_profile(account_id)
    context = await backend.launch_chromium(storage_state=storage_state)
    page = await backend.new_page(context, LOGIN_PAGES[platform])
    qr_png = await backend.capture_qr_png(page, qr_selector(platform))
    session = LoginSession(
        session_id=uuid.uuid4().hex,
        platform=platform,
        account_id=account_id,
        context=context,
        page=page,
    )
    SESSIONS[session.session_id] = session
    return session, qr_png


async def poll(session_id: str) -> LoginSession | None:
    session = SESSIONS.get(session_id)
    if session is None:
        return None
    backend = browser.get_backend()
    if session.state in ("confirmed", "expired"):
        return session
    if session.is_expired():
        session.state = "expired"
        await backend.close(session.context)
        return session
    if await backend.wait_login(session.page):
        browser.save_profile(session.account_id, await backend.storage_state(session.context))
        session.state = "confirmed"
        await backend.close(session.context)
    elif await backend.is_scanned(session.page):
        session.state = "scanned"
    else:
        session.state = "pending"
    return session


async def check_session(platform: str, account_id: str) -> bool:
    storage_state = browser.load_profile(account_id)
    if storage_state is None:
        return False
    backend = browser.get_backend()
    context = await backend.launch_chromium(storage_state=storage_state)
    try:
        page = await backend.new_page(context, CREATOR_PAGES[platform])
        return await backend.is_logged_in(page, LOGIN_PAGES[platform])
    finally:
        await backend.close(context)
