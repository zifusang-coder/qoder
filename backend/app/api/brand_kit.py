import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset, BrandKit
from app.models.user import User
from app.permissions import admin_access, viewer_access
from app.services.assets import validate_brand_kit
from app.services.audit import record

router = APIRouter(prefix="/brand-kit", tags=["assets"])


class BrandKitOut(BaseModel):
    logo_asset_id: str | None
    qr_asset_id: str | None
    colors: list[dict]
    fonts: list[dict]
    updated_by: str


class BrandKitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logo_asset_id: str | None = None
    qr_asset_id: str | None = None
    colors: list[dict] = Field(default_factory=list)
    fonts: list[dict] = Field(default_factory=list)


def _kit_out(row: BrandKit | None) -> BrandKitOut:
    if row is None:
        return BrandKitOut(
            logo_asset_id=None, qr_asset_id=None, colors=[], fonts=[], updated_by=""
        )
    return BrandKitOut(
        logo_asset_id=str(row.logo_asset_id) if row.logo_asset_id else None,
        qr_asset_id=str(row.qr_asset_id) if row.qr_asset_id else None,
        colors=row.colors or [],
        fonts=row.fonts or [],
        updated_by=row.updated_by,
    )


async def _image_asset(
    session: AsyncSession, asset_id: str | None, tenant_id: str
) -> uuid.UUID | None:
    if not asset_id:
        return None
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    row = (
        await session.execute(
            select(Asset).where(
                Asset.id == parsed,
                Asset.tenant_id == tenant_id,
                Asset.kind == "image",
                Asset.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row.id


@router.get("", response_model=BrandKitOut)
async def get_brand_kit(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BrandKitOut:
    row = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    return _kit_out(row)


@router.put("", response_model=BrandKitOut)
async def put_brand_kit(
    payload: BrandKitIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BrandKitOut:
    colors, fonts = validate_brand_kit(payload.colors, payload.fonts)
    logo_id = await _image_asset(session, payload.logo_asset_id, user.tenant_id)
    qr_id = await _image_asset(session, payload.qr_asset_id, user.tenant_id)

    row = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = BrandKit(tenant_id=user.tenant_id)
        session.add(row)
    row.logo_asset_id = logo_id
    row.qr_asset_id = qr_id
    row.colors = colors
    row.fonts = fonts
    row.updated_by = str(user.id)
    await session.flush()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="brand_kit.update",
        actor=user,
        resource_type="brand_kit",
        resource_id=str(row.id),
        detail={
            "colors": len(colors),
            "fonts": len(fonts),
            "has_logo": bool(logo_id),
            "has_qr": bool(qr_id),
        },
        request=request,
    )
    await session.commit()
    await session.refresh(row)
    return _kit_out(row)
