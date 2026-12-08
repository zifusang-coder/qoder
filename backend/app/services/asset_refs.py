import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset import Asset, ContentAssetRef
from app.services.assets import parse_asset_refs


async def sync_content_asset_refs(
    session: AsyncSession,
    *,
    tenant_id: str,
    content_id: uuid.UUID,
    version: int,
    body: str,
) -> list[uuid.UUID]:
    ids = [uuid.UUID(value) for value in parse_asset_refs(body)]
    if not ids:
        return []
    existing = (
        (
            await session.execute(
                select(Asset.id).where(
                    Asset.id.in_(ids),
                    Asset.tenant_id == tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for asset_id in existing:
        session.add(
            ContentAssetRef(
                tenant_id=tenant_id,
                content_id=content_id,
                asset_id=asset_id,
                version=version,
            )
        )
    return list(existing)
