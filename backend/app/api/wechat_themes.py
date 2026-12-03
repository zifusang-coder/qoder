import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.user import User
from app.models.wechat import WechatTheme
from app.permissions import editor_access, viewer_access
from app.services.audit import record_best_effort
from app.services.wechat_themes import validate_theme_tokens

router = APIRouter(prefix="/wechat-themes", tags=["wechat-themes"])


class ThemeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=50)
    tokens: dict
    is_active: bool = True


class ThemePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=50)
    tokens: dict | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _require_any_field(self) -> "ThemePatch":
        if self.name is None and self.tokens is None and self.is_active is None:
            raise ValueError("至少需要提供一个要更新的字段")
        return self


class ThemeOut(BaseModel):
    id: str
    name: str
    tokens: dict
    is_active: bool
    created_at: datetime | None


def _theme_out(row: WechatTheme) -> ThemeOut:
    return ThemeOut(
        id=str(row.id),
        name=row.name,
        tokens=row.tokens or {},
        is_active=row.is_active,
        created_at=row.created_at,
    )


async def _owned_theme(
    session: AsyncSession, theme_id: uuid.UUID, tenant_id: str
) -> WechatTheme:
    row = (
        await session.execute(
            select(WechatTheme).where(
                WechatTheme.id == theme_id,
                WechatTheme.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("not_found", "主题不存在", 404)
    return row


@router.get("", response_model=list[ThemeOut])
async def list_themes(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ThemeOut]:
    rows = (
        await session.execute(
            select(WechatTheme)
            .where(WechatTheme.tenant_id == user.tenant_id)
            .order_by(
                WechatTheme.created_at.desc(),
                WechatTheme.id.desc(),
            )
        )
    ).scalars().all()
    return [_theme_out(row) for row in rows]


@router.post("", response_model=ThemeOut, status_code=201)
async def create_theme(
    payload: ThemeIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ThemeOut:
    validate_theme_tokens(payload.tokens)
    row = WechatTheme(
        tenant_id=user.tenant_id,
        name=payload.name.strip(),
        tokens=payload.tokens,
        is_active=payload.is_active,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError("theme_exists", "主题名称重复", 409) from None
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.theme.create",
        actor=user,
        resource_type="wechat_theme",
        resource_id=str(row.id),
        detail={"name": row.name},
        request=request,
    )
    await session.refresh(row)
    return _theme_out(row)


@router.patch("/{theme_id}", response_model=ThemeOut)
async def update_theme(
    theme_id: uuid.UUID,
    payload: ThemePatch,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ThemeOut:
    row = await _owned_theme(session, theme_id, user.tenant_id)
    # 显式传入的空 dict 也要走校验（None 表示不更新该字段）
    if payload.tokens is not None:
        validate_theme_tokens(payload.tokens)
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.tokens is not None:
        row.tokens = payload.tokens
    if payload.is_active is not None:
        row.is_active = payload.is_active
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError("theme_exists", "主题名称重复", 409) from None
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.theme.update",
        actor=user,
        resource_type="wechat_theme",
        resource_id=str(row.id),
        detail={"name": row.name},
        request=request,
    )
    await session.refresh(row)
    return _theme_out(row)


@router.delete("/{theme_id}", status_code=204)
async def delete_theme(
    theme_id: uuid.UUID,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    row = await _owned_theme(session, theme_id, user.tenant_id)
    name = row.name
    await session.delete(row)
    await session.flush()
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.theme.delete",
        actor=user,
        resource_type="wechat_theme",
        resource_id=str(theme_id),
        detail={"name": name},
        request=request,
    )
