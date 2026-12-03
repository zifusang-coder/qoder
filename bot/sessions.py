"""扫码登录会话内存状态机：pending → scanned → confirmed，超时 10 分钟转 expired。

- 状态单调只进不退：到达 scanned 的会话绝不回退 pending；
- confirmed/expired 收敛由每会话 asyncio.Lock 串行化，close 只执行一次；
- 终态（confirmed/expired）轮询返回时即从 SESSIONS 移除，防止无限增长。
"""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from bot import browser
from bot.auth import BotHTTPError
from bot.pages import CREATOR_PAGES, LOGIN_PAGES, qr_selector

SESSIONS: dict[str, "LoginSession"] = {}

SESSION_TTL_SECONDS = 600

TERMINAL_STATES = ("confirmed", "expired")


@dataclass
class LoginSession:
    session_id: str
    platform: str
    account_id: str
    context: Any
    page: Any
    created_at: float = field(default_factory=time.time)
    state: str = "pending"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    def is_expired(self) -> bool:
        return time.time() - self.created_at > SESSION_TTL_SECONDS


async def start_login(platform: str, account_id: str) -> tuple[LoginSession, str]:
    backend = browser.get_backend()
    storage_state = browser.load_profile(account_id)
    context = await backend.launch_chromium(storage_state=storage_state)
    session = LoginSession(
        session_id=uuid.uuid4().hex,
        platform=platform,
        account_id=account_id,
        context=context,
        page=None,
    )
    SESSIONS[session.session_id] = session
    try:
        session.page = await backend.new_page(context, LOGIN_PAGES[platform])
        qr_png = await backend.capture_qr_png(session.page, qr_selector(platform))
    except Exception as exc:
        # 页面/二维码失败：关闭已启动的 context 并清掉会话条目，不留泄漏资源
        await backend.close(context)
        SESSIONS.pop(session.session_id, None)
        raise BotHTTPError(500, "login_session_failed", f"登录会话创建失败：{exc}") from exc
    return session, qr_png


async def poll(session_id: str, platform: str | None = None) -> LoginSession | None:
    session = SESSIONS.get(session_id)
    if session is None:
        return None
    if platform is not None and session.platform != platform:
        raise BotHTTPError(404, "platform_mismatch", f"会话 {session_id} 不属于平台 {platform}")
    backend = browser.get_backend()
    # 每会话锁串行化终态收敛：并发轮询只有一个真正执行 close/落盘
    async with session.lock:
        if session.state in TERMINAL_STATES:
            # 并发场景下后到的轮询：终态已收敛，直接返回，绝不重复 close
            SESSIONS.pop(session_id, None)
            return session
        if session.is_expired():
            session.state = "expired"
            await backend.close(session.context)
            SESSIONS.pop(session_id, None)
            return session
        if await backend.wait_login(session.page):
            browser.save_profile(session.account_id, await backend.storage_state(session.context))
            session.state = "confirmed"
            await backend.close(session.context)
            SESSIONS.pop(session_id, None)
            return session
        # 状态单调：scanned 不回退 pending，只有 pending 才可能向前推进到 scanned
        if session.state == "pending" and await backend.is_scanned(session.page):
            session.state = "scanned"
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
