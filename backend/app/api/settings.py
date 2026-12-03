import logging
import uuid
from typing import Annotated, Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.settings import LLMProvider
from app.models.user import User
from app.permissions import admin_access, viewer_access
from app.security import decrypt_secret, encrypt_secret
from app.services.audit import record
from app.services.imagegen import (
    DEFAULT_IMAGE_BASE_URL,
    DEFAULT_IMAGE_MODEL,
    load_imagegen_config,
)
from app.services.publish import get_publish_daily_limit, set_publish_daily_limit

router = APIRouter(prefix="/settings", tags=["settings"])

logger = logging.getLogger(__name__)

ProviderKind = Literal["openai_compatible", "anthropic"]


class DailyLimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: int = Field(ge=1, le=50)


class DailyLimitOut(BaseModel):
    value: int


class ProviderIn(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    kind: ProviderKind = "openai_compatible"
    base_url: str = Field(max_length=500)
    api_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=512)
    ]
    tiers: dict[str, str] = Field(default_factory=dict)
    is_default: bool = False

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url 必须以 http:// 或 https:// 开头")
        return value

    @field_validator("api_key")
    @classmethod
    def _ensure_ascii_api_key(cls, value: str) -> str:
        # Fernet 密文长度随 UTF-8 字节数膨胀，非 ASCII 密钥会超出 api_key_enc 容量
        if not value.isascii():
            raise ValueError("api_key 只能包含 ASCII 字符")
        return value


class ProviderOut(BaseModel):
    id: str
    name: str
    kind: str
    base_url: str
    api_key_masked: str
    tiers: dict[str, str]
    is_default: bool


class ImagegenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(default=DEFAULT_IMAGE_BASE_URL, max_length=500)
    api_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=512)
    ]
    model: str = Field(default=DEFAULT_IMAGE_MODEL, max_length=100)

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url 必须以 http:// 或 https:// 开头")
        return value

    @field_validator("api_key")
    @classmethod
    def _ensure_ascii_api_key(cls, value: str) -> str:
        # Fernet 密文长度随 UTF-8 字节数膨胀，非 ASCII 密钥会超出 api_key_enc 容量
        if not value.isascii():
            raise ValueError("api_key 只能包含 ASCII 字符")
        return value


class ImagegenOut(BaseModel):
    configured: bool
    model: str


class ImagegenAdminOut(ImagegenOut):
    api_key_masked: str


def _mask(key: str) -> str:
    # 不返回任何前缀，避免短密钥在掩码中泄露可用信息
    return f"****{key[-4:]}" if len(key) > 8 else "****"


def _to_out(provider: LLMProvider) -> ProviderOut:
    try:
        masked = _mask(decrypt_secret(provider.api_key_enc))
    except (InvalidToken, UnicodeDecodeError):
        # MASTER_KEY 轮换后旧密文无法解密，只降级展示，绝不泄露密文或明文
        logger.warning("api_key_decrypt_failed provider_id=%s", provider.id)
        masked = "****"
    return ProviderOut(
        id=str(provider.id),
        name=provider.name,
        kind=provider.kind,
        base_url=provider.base_url,
        api_key_masked=masked,
        tiers=dict(provider.tiers or {}),
        is_default=provider.is_default,
    )


@router.get("/publish-daily-limit", response_model=DailyLimitOut)
async def read_publish_daily_limit(
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DailyLimitOut:
    """每日发布上限读取：缺省回落 5。"""
    return DailyLimitOut(
        value=await get_publish_daily_limit(session, user.tenant_id)
    )


@router.put("/publish-daily-limit", response_model=DailyLimitOut)
async def write_publish_daily_limit(
    payload: DailyLimitIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DailyLimitOut:
    """每日发布上限写入（1–50）：SystemSetting upsert，变更时落审计。"""
    previous = await get_publish_daily_limit(session, user.tenant_id)
    await set_publish_daily_limit(session, user.tenant_id, payload.value)
    if previous != payload.value:
        await record(
            session,
            tenant_id=user.tenant_id,
            action="settings.publish_daily_limit",
            actor=user,
            resource_type="system_setting",
            resource_id="publish_daily_limit",
            detail={"old": previous, "new": payload.value},
            request=request,
        )
    await session.commit()
    return DailyLimitOut(value=payload.value)


@router.get("/providers", response_model=list[ProviderOut])
async def list_providers(
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ProviderOut]:
    rows = (
        await session.execute(
            select(LLMProvider)
            .where(
                LLMProvider.tenant_id == user.tenant_id,
                # kind="dashscope" 是图像模型配置行，不属于 LLM 提供商管理面
                LLMProvider.kind != "dashscope",
            )
            .order_by(LLMProvider.created_at, LLMProvider.id)
        )
    ).scalars()
    return [_to_out(row) for row in rows]


@router.post("/providers", response_model=ProviderOut, status_code=201)
async def create_provider(
    payload: ProviderIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ProviderOut:
    if payload.is_default:
        await session.execute(
            update(LLMProvider)
            .where(
                LLMProvider.tenant_id == user.tenant_id,
                LLMProvider.is_default.is_(True),
            )
            .values(is_default=False)
        )
    provider = LLMProvider(
        tenant_id=user.tenant_id,
        name=payload.name,
        kind=payload.kind,
        base_url=payload.base_url,
        api_key_enc=encrypt_secret(payload.api_key),
        tiers=payload.tiers,
        is_default=payload.is_default,
    )
    session.add(provider)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError("default_conflict", "默认提供商冲突，请重试", 409) from None
    await record(
        session,
        tenant_id=user.tenant_id,
        action="provider.create",
        actor=user,
        resource_type="provider",
        resource_id=str(provider.id),
        detail={"name": provider.name},
        request=request,
    )
    await session.commit()
    await session.refresh(provider)
    return _to_out(provider)


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    try:
        parsed_id = uuid.UUID(provider_id)
    except ValueError:
        raise AppError("not_found", "提供商不存在", 404) from None
    provider = (
        await session.execute(
            select(LLMProvider).where(
                LLMProvider.id == parsed_id,
                LLMProvider.tenant_id == user.tenant_id,
                # 图像模型配置行不允许经由提供商删除接口移除
                LLMProvider.kind != "dashscope",
            )
        )
    ).scalar_one_or_none()
    if provider is None:
        raise AppError("not_found", "提供商不存在", 404)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="provider.delete",
        actor=user,
        resource_type="provider",
        resource_id=str(provider.id),
        request=request,
    )
    await session.delete(provider)
    await session.commit()
    return Response(status_code=204)


@router.get("/imagegen", response_model=ImagegenOut)
async def read_imagegen_settings(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImagegenOut:
    """图像模型配置状态：登录成员即可查看，绝不返回任何密钥信息。"""
    config = await load_imagegen_config(session, user.tenant_id)
    return ImagegenOut(
        configured=config is not None,
        model=config.model if config is not None else "",
    )


@router.put("/imagegen", response_model=ImagegenAdminOut)
async def write_imagegen_settings(
    payload: ImagegenIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImagegenAdminOut:
    """图像模型配置写入（admin）：每租户 upsert 单行 kind="dashscope"。

    is_default 恒为 False，避免影响 LLM 网关默认提供商选择。
    """
    provider = (
        await session.execute(
            select(LLMProvider)
            .where(
                LLMProvider.tenant_id == user.tenant_id,
                LLMProvider.kind == "dashscope",
            )
            # 与 load_imagegen_config 读取口径一致：排序取首行，
            # 防御并发 PUT 双写残留多行导致 MultipleResultsFound
            .order_by(LLMProvider.created_at, LLMProvider.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if provider is None:
        provider = LLMProvider(
            tenant_id=user.tenant_id,
            name="dashscope-image",
            kind="dashscope",
            base_url=payload.base_url,
            api_key_enc=encrypt_secret(payload.api_key),
            tiers={"image": payload.model},
            is_default=False,
        )
        session.add(provider)
    else:
        provider.base_url = payload.base_url
        provider.api_key_enc = encrypt_secret(payload.api_key)
        provider.tiers = {"image": payload.model}
        provider.is_default = False
    await session.flush()
    # 审计只记录 model 与 base_url，不含密钥明文或密文
    await record(
        session,
        tenant_id=user.tenant_id,
        action="settings.imagegen.update",
        actor=user,
        resource_type="provider",
        resource_id=str(provider.id),
        detail={"model": payload.model, "base_url": payload.base_url},
        request=request,
    )
    await session.commit()
    return ImagegenAdminOut(
        configured=True,
        model=payload.model,
        api_key_masked=_mask(payload.api_key),
    )
