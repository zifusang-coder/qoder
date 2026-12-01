"""DashScope 图像模型配置加载。

本模块只做常量与配置读取，导入时不产生 DB/事件循环副作用；
后续任务在同一模块追加 generate_image 时不得改变这一约束。
"""

from dataclasses import dataclass

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import LLMProvider
from app.security import decrypt_secret

DEFAULT_IMAGE_BASE_URL = "https://dashscope.aliyuncs.com"
DEFAULT_IMAGE_MODEL = "wanx2.1-t2i-turbo"
RATIO_SIZES: dict[str, tuple[int, int]] = {
    "wechat_cover": (900, 383),
    "xhs_first": (1080, 1440),
    "video_cover": (1280, 720),
}


@dataclass(frozen=True)
class ImagegenConfig:
    base_url: str
    api_key: str
    model: str


async def load_imagegen_config(
    session: AsyncSession, tenant_id: str
) -> ImagegenConfig | None:
    """读取租户的 DashScope 图像配置；未配置或密文解不开时返回 None。"""
    row = (
        await session.execute(
            select(LLMProvider)
            .where(LLMProvider.tenant_id == tenant_id, LLMProvider.kind == "dashscope")
            .order_by(LLMProvider.created_at, LLMProvider.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        api_key = decrypt_secret(row.api_key_enc)
    except (InvalidToken, TypeError, ValueError):
        # MASTER_KEY 轮换或密文损坏时按未配置处理，不向上抛错
        return None
    return ImagegenConfig(
        base_url=row.base_url or DEFAULT_IMAGE_BASE_URL,
        api_key=api_key,
        model=(row.tiers or {}).get("image") or DEFAULT_IMAGE_MODEL,
    )
