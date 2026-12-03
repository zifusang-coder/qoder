"""浏览器平台发布适配器：经 publisher-bot 以草稿模式代填并等待人工确认。"""

import asyncio
import re
import uuid
from pathlib import Path

from app.config import get_settings
from app.models.publish import PlatformAccount
from app.publish.base import (
    PublishConfigError,
    PublishContent,
    PublishResult,
)
from app.services.bot_client import bot_publish
from app.storage import StorageBackend, StorageError

# bot 要求 media/cover 落在共享 outputs 卷内，落到其中的固定暂存目录
MEDIA_STAGING_DIR = "bot-media"

_SUFFIX = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def _staging_name(name: str) -> str:
    suffix = Path(name).suffix
    return uuid.uuid4().hex + (suffix if _SUFFIX.match(suffix) else "")


class BrowserAdapter:
    """小红书/视频号/快手/B站共用：bot 侧账号 id 即后端账号 id。"""

    capability = "auto_publish"

    def __init__(self, platform: str):
        self.platform = platform

    async def _materialize(
        self,
        storage: StorageBackend,
        project_id: str,
        relpath: str,
        *,
        name: str,
    ) -> str:
        try:
            blob = await asyncio.to_thread(storage.read_bytes, project_id, relpath)
        except (StorageError, OSError):
            raise PublishConfigError(
                f"{self.platform}素材文件不可用，请重新生成"
            ) from None
        target = (
            get_settings().outputs_dir / MEDIA_STAGING_DIR / project_id
        ) / _staging_name(name)
        await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, blob)
        return str(target)

    async def publish(
        self,
        *,
        account: PlatformAccount,
        content: PublishContent,
        storage: StorageBackend,
    ) -> PublishResult:
        media_paths = [
            await self._materialize(
                storage, content.project_id, item.path, name=item.name
            )
            for item in content.media
        ]
        cover = None
        if content.cover_path:
            cover = await self._materialize(
                storage, content.project_id, content.cover_path, name="cover"
            )
        payload = await bot_publish(
            self.platform,
            str(account.id),
            mode="draft",
            title=content.title,
            body_html=None,
            body_text=content.body,
            media_paths=media_paths,
            cover=cover,
            tags=[],
            category=None,
        )
        task_id = payload.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise PublishConfigError(f"{self.platform}发布任务创建异常")
        # 真正发布由后续 confirm 接口完成（Task 5 接线）
        return PublishResult(
            external_id=task_id,
            url=None,
            raw={
                "state": "awaiting_confirm",
                "screenshot": payload.get("screenshot"),
                "task_id": task_id,
            },
        )
