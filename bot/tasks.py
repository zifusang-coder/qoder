"""发布任务注册表与状态机：filling → awaiting_confirm → published/failed/cancelled。

- 截图的 API 字段为相对 outputs 根的字符串路径（见 screenshot_relpath）；
- confirm 在提交前 sleep 30–120s 随机延迟（delay_fn 可注入，测试置 no-op）；
- 同一 (platform, account) 的提交经 per-account asyncio.Lock 串行化；
- 30 分钟未确认由惰性启动的后台协程/显式 sweep 取消：释放上下文并清空正文；
- 终态不清除注册表条目（后端发布后仍会轮询状态），但 content 一律置 None。
"""

import asyncio
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bot import browser
from bot.auth import BotHTTPError
from bot.pages import CREATOR_PAGES, publish_selector
from bot.settings import get_settings

TASKS: dict[str, "BotTask"] = {}

TASK_TTL_SECONDS = 1800
CONFIRM_DELAY_MIN_SECONDS = 30.0
CONFIRM_DELAY_MAX_SECONDS = 120.0

STATES = ("filling", "awaiting_confirm", "published", "failed", "cancelled")
TERMINAL_STATES = ("published", "failed", "cancelled")

SELECTOR_KEYS = ("title_input", "body_input", "media_input", "submit_button")


def screenshot_relpath(task_id: str) -> str:
    """截图相对 outputs 根的路径字符串：API 的 screenshot 字段即此值。"""
    return f"bot/{task_id}/screen-1.png"


async def _default_delay(seconds: float) -> None:
    await asyncio.sleep(seconds)


_delay_fn: Callable[[float], Awaitable[None]] = _default_delay
_now_fn: Callable[[], float] = time.time
_account_locks: dict[tuple[str, str], asyncio.Lock] = {}
_auto_cancel_task: asyncio.Task[None] | None = None


def set_delay_fn(fn: Callable[[float], Awaitable[None]] | None) -> None:
    """测试注入：替换 confirm 前的随机延迟（None 恢复默认真实 sleep）。"""
    global _delay_fn
    _delay_fn = fn or _default_delay


def set_now_fn(fn: Callable[[], float]) -> None:
    """测试注入：替换时钟（TTL 判定与 created_at/confirmed_at 取值）。"""
    global _now_fn
    _now_fn = fn


def account_lock(platform: str, account_id: str) -> asyncio.Lock:
    """取 (platform, account) 级串行锁：同账号提交互不交错。"""
    key = (platform, account_id)
    lock = _account_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _account_locks[key] = lock
    return lock


def reset_registry() -> asyncio.Task[None] | None:
    """测试辅助：清空注册表/锁/注入项；返回被取消的后台协程任务供善后。"""
    global _auto_cancel_task, _now_fn
    pending, _auto_cancel_task = _auto_cancel_task, None
    if pending is not None:
        pending.cancel()
    TASKS.clear()
    _account_locks.clear()
    set_delay_fn(None)
    _now_fn = time.time
    return pending


def _selectors(platform: str) -> dict[str, str]:
    return {key: publish_selector(platform, key) for key in SELECTOR_KEYS}


def _validate_media_paths(content: dict) -> None:
    """安全边界：media 与 cover 一经 resolve 必须落在 outputs_dir 内，否则拒绝。"""
    outputs_root = get_settings().outputs_dir.resolve()
    raw_paths = [*(content.get("media") or [])]
    if content.get("cover"):
        raw_paths.append(content["cover"])
    for raw in raw_paths:
        if not Path(raw).resolve().is_relative_to(outputs_root):
            raise BotHTTPError(
                400, "invalid_media_path", f"媒体路径必须位于 OUTPUTS_DIR 下：{raw}"
            )


@dataclass
class BotTask:
    task_id: str
    platform: str
    account_id: str
    mode: str
    state: str
    content: dict | None
    screenshot_path: str | None
    created_at: float = field(default_factory=time.time)
    confirmed_at: float | None = None
    # 以下为内部字段，绝不出现在任何 API 响应中
    context: Any = field(default=None, repr=False, compare=False)
    page: Any = field(default=None, repr=False, compare=False)
    external_id: str | None = None
    url: str | None = None
    error: str | None = None


async def _release_terminal(task: BotTask, backend: Any) -> None:
    """终态收敛（幂等）：清空正文并关闭浏览器上下文。"""
    task.content = None
    if task.context is not None:
        context, task.context = task.context, None
        task.page = None
        await backend.close(context)


async def start_publish(
    platform: str, account_id: str, mode: str, content: dict, task_id: str | None = None
) -> BotTask:
    """填写草稿：launch → 打开创作页 → 填表 → 截图，成功后进入 awaiting_confirm。"""
    if mode != "draft":
        raise BotHTTPError(
            400,
            "mode_not_supported",
            f"暂不支持 mode={mode}：确认提交请使用 POST /publish/{{task_id}}/confirm",
        )
    if task_id is not None and task_id in TASKS:
        raise BotHTTPError(409, "task_exists", f"发布任务 {task_id} 已存在")
    _validate_media_paths(content)
    backend = browser.get_backend()
    context = await backend.launch_chromium(storage_state=browser.load_profile(account_id))
    resolved_id = task_id or uuid.uuid4().hex
    task = BotTask(
        task_id=resolved_id,
        platform=platform,
        account_id=account_id,
        mode="draft",
        state="filling",
        content=content,
        screenshot_path=None,
        created_at=_now_fn(),
        context=context,
    )
    TASKS[resolved_id] = task
    try:
        page = await backend.new_page(context, CREATOR_PAGES[platform])
        task.page = page
        await backend.fill_publish_form(page, content, _selectors(platform))
        shot_abs = get_settings().outputs_dir / screenshot_relpath(resolved_id)
        shot_abs.parent.mkdir(parents=True, exist_ok=True)
        await backend.capture_screen_png(page, shot_abs)
    except Exception as exc:
        task.state = "failed"
        task.error = f"草稿填写失败：{exc}"
        await _release_terminal(task, backend)
        raise BotHTTPError(500, "publish_start_failed", f"发布草稿填写失败：{exc}") from exc
    task.screenshot_path = screenshot_relpath(resolved_id)
    task.state = "awaiting_confirm"
    _ensure_auto_cancel_loop()
    return task


async def confirm_task(task_id: str) -> BotTask:
    """人工确认后提交：随机延迟 → 同账号串行锁内提交并抓取发布结果。"""
    task = TASKS.get(task_id)
    if task is None:
        raise BotHTTPError(404, "task_not_found", f"发布任务 {task_id} 不存在")
    if task.state != "awaiting_confirm":
        raise BotHTTPError(
            409, "invalid_task_state", f"任务 {task_id} 状态 {task.state} 不可确认"
        )
    task.confirmed_at = _now_fn()
    delay = random.uniform(CONFIRM_DELAY_MIN_SECONDS, CONFIRM_DELAY_MAX_SECONDS)
    await _delay_fn(delay)
    backend = browser.get_backend()
    async with account_lock(task.platform, task.account_id):
        # 拿到锁后复核状态：等待期间可能已被 TTL 扫取消或二次确认
        if task.state != "awaiting_confirm":
            raise BotHTTPError(
                409, "invalid_task_state", f"任务 {task_id} 状态 {task.state} 不可确认"
            )
        try:
            await backend.submit_publish(task.page, _selectors(task.platform))
            result = await backend.scrape_publish_result(task.page)
        except Exception as exc:  # noqa: BLE001 — 浏览器异常形态多样，一律收敛为 failed
            task.state = "failed"
            task.error = f"提交失败：{exc}"
            await _release_terminal(task, backend)
            return task
        task.external_id = result.get("external_id")
        task.url = result.get("url")
        task.state = "published"
        await _release_terminal(task, backend)
        return task


async def _maybe_cancel(task: BotTask) -> bool:
    """TTL 判定并取消单个任务；confirm 进行中（锁被占）则跳过本轮。"""
    if task.state != "awaiting_confirm" or task.confirmed_at is not None:
        return False
    if _now_fn() - task.created_at <= TASK_TTL_SECONDS:
        return False
    lock = account_lock(task.platform, task.account_id)
    if lock.locked():
        return False
    async with lock:
        if task.state != "awaiting_confirm" or task.confirmed_at is not None:
            return False
        task.state = "cancelled"
        task.error = "30 分钟未确认，任务已自动取消"
        await _release_terminal(task, browser.get_backend())
        return True


async def sweep_expired_tasks() -> int:
    """扫描全部任务并取消超时未确认者；返回本轮取消数量。"""
    cancelled = 0
    for task in list(TASKS.values()):
        if await _maybe_cancel(task):
            cancelled += 1
    return cancelled


async def auto_cancel_loop(interval_seconds: float = 60.0) -> None:
    """后台协程：周期性扫描并取消 30 分钟未确认的任务。"""
    while True:
        await asyncio.sleep(interval_seconds)
        await sweep_expired_tasks()


def _ensure_auto_cancel_loop() -> None:
    """惰性启动自动取消协程（首个发布任务创建时）。"""
    global _auto_cancel_task
    if _auto_cancel_task is None or _auto_cancel_task.done():
        _auto_cancel_task = asyncio.get_running_loop().create_task(auto_cancel_loop())


async def get_task(task_id: str) -> BotTask | None:
    """查询任务（含 TTL 即时判定）：不存在返回 None。"""
    task = TASKS.get(task_id)
    if task is None:
        return None
    await _maybe_cancel(task)
    return task
