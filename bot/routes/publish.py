"""发布任务路由：草稿填写、人工确认提交与状态查询（截图字段为相对 outputs 根路径）。"""

from datetime import UTC, datetime

from fastapi import APIRouter
from pydantic import BaseModel, Field

from bot import tasks as task_service
from bot.auth import BotHTTPError
from bot.pages import BROWSER_PLATFORMS

router = APIRouter()


class PublishContent(BaseModel):
    title: str
    body_html: str | None = None
    body_text: str | None = None
    media: list[str] = Field(default_factory=list)
    cover: str | None = None
    tags: list[str] = Field(default_factory=list)
    category: str | None = None


class PublishRequest(BaseModel):
    task_id: str | None = None
    platform: str
    account_id: str
    mode: str = "draft"
    content: PublishContent


def _require_platform(platform: str) -> None:
    if platform not in BROWSER_PLATFORMS:
        raise BotHTTPError(404, "platform_not_supported", f"不支持的平台 {platform}")


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()


@router.post("/publish")
async def create_publish(body: PublishRequest) -> dict:
    _require_platform(body.platform)
    task = await task_service.start_publish(
        body.platform, body.account_id, body.mode, body.content.model_dump(), body.task_id
    )
    return {
        "task_id": task.task_id,
        "state": task.state,
        "screenshot": task.screenshot_path,
    }


@router.post("/publish/{task_id}/confirm")
async def confirm_publish(task_id: str) -> dict:
    task = await task_service.confirm_task(task_id)
    return {
        "state": task.state,
        "external_id": task.external_id,
        "url": task.url,
        "screenshot": task.screenshot_path,
    }


@router.get("/publish/{task_id}")
async def get_publish(task_id: str) -> dict:
    task = await task_service.get_task(task_id)
    if task is None:
        raise BotHTTPError(404, "task_not_found", f"发布任务 {task_id} 不存在")
    payload = {
        "state": task.state,
        "external_id": task.external_id,
        "url": task.url,
        "screenshot": task.screenshot_path,
        "created_at": _iso(task.created_at),
    }
    if task.error:
        payload["error"] = task.error
    return payload
