import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset, AssetTag, BrandKit, ContentAssetRef
from app.models.project import Content
from app.models.user import User
from app.permissions import editor_access, viewer_access
from app.services.assets import (
    ALLOWED_MIME,
    ASSET_KINDS,
    MAX_ASSET_BYTES,
    build_asset_url,
    inspect_image,
    kind_for_mime,
    mime_for_name,
    normalize_tags,
    safe_filename,
    verify_asset_ref,
)
from app.services.audit import record
from app.storage import (
    StorageBackend,
    StorageError,
    StorageNotFound,
    get_storage,
)

router = APIRouter(prefix="/assets", tags=["assets"])

_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "audio/mpeg": ".mp3",
    "application/pdf": ".pdf",
}
_LIST_SORTS = {"created_desc", "created_asc"}


class AssetOut(BaseModel):
    id: str
    kind: str
    title: str
    filename: str
    mime: str
    size: int
    width: int | None
    height: int | None
    duration_ms: int | None
    source: str
    tags: list[str]
    preview_url: str | None
    thumb_url: str | None
    created_at: datetime
    updated_at: datetime


class AssetListOut(BaseModel):
    items: list[AssetOut]
    total: int
    page: int
    page_size: int


class AssetUsageOut(BaseModel):
    total_size: int
    count: int
    by_kind: dict[str, int]


class AssetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    tags: list[str] | None = None


class ContentUsageOut(BaseModel):
    id: str
    title: str
    version: int


class AssetRefUsageOut(BaseModel):
    contents: list[ContentUsageOut]
    brand_kit: dict[str, bool]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _asset_out(row: Asset, tags: list[str]) -> AssetOut:
    preview = (
        build_asset_url(row.tenant_id, str(row.id)) if row.kind == "image" else None
    )
    thumb = f"{preview}&thumb=1" if preview and row.thumb_key else None
    return AssetOut(
        id=str(row.id),
        kind=row.kind,
        title=row.title,
        filename=row.filename,
        mime=row.mime,
        size=row.size,
        width=row.width,
        height=row.height,
        duration_ms=row.duration_ms,
        source=row.source,
        tags=tags,
        preview_url=preview,
        thumb_url=thumb,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _tags_for(
    session: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    if not asset_ids:
        return {}
    rows = (
        await session.execute(
            select(AssetTag.asset_id, AssetTag.tag)
            .where(AssetTag.asset_id.in_(asset_ids))
            .order_by(AssetTag.tag)
        )
    ).all()
    result: dict[uuid.UUID, list[str]] = {}
    for asset_id, tag in rows:
        result.setdefault(asset_id, []).append(tag)
    return result


async def _owned_asset(session: AsyncSession, asset_id: str, user: User) -> Asset:
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    query = select(Asset).where(
        Asset.id == parsed,
        Asset.tenant_id == user.tenant_id,
        Asset.deleted_at.is_(None),
    )
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row


def _verify_payload(
    data: bytes, declared: str
) -> tuple[str, int | None, int | None, bytes | None]:
    if declared.startswith("image/"):
        width, height, mime, thumb = inspect_image(data)
        if mime != declared:
            raise AppError("asset_type_unsupported", "图片格式与扩展名不一致", 415)
        return mime, width, height, thumb
    if declared == "application/pdf" and not data.startswith(b"%PDF-"):
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    if declared == "video/mp4" and data[4:8] != b"ftyp":
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    if declared == "audio/mpeg" and not (
        data[:3] == b"ID3"
        or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    ):
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    return declared, None, None, None


@router.post("", response_model=AssetOut, status_code=201)
async def upload_asset(
    request: Request,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    file: UploadFile = File(...),  # noqa: B008
    title: str = Form(default=""),
    tags: str = Form(default=""),
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetOut:
    data = await file.read(MAX_ASSET_BYTES + 1)
    if len(data) > MAX_ASSET_BYTES:
        raise AppError("asset_too_large", "素材不能超过 20MB", 413)
    filename = safe_filename(file.filename or "file")
    declared = mime_for_name(filename)
    if declared is None or declared not in ALLOWED_MIME or not data:
        raise AppError("asset_type_unsupported", "不支持的素材类型", 415)
    mime, width, height, thumb = _verify_payload(data, declared)
    kind = kind_for_mime(mime)
    if kind is None:
        raise AppError("asset_type_unsupported", "不支持的素材类型", 415)

    asset_id = uuid.uuid4()
    try:
        storage_key = storage.save_asset(
            user.tenant_id, f"{asset_id.hex}{_MIME_EXT[mime]}", data
        )
        thumb_key = (
            storage.save_asset(user.tenant_id, f"{asset_id.hex}.thumb.jpg", thumb)
            if thumb
            else None
        )
    except (StorageError, OSError):
        raise AppError("asset_storage_failed", "素材保存失败", 500) from None

    clean_title = (
        (title or "").strip()[:200] or PurePosixPath(filename).stem[:200] or "素材"
    )
    clean_tags = normalize_tags(tags.split(",")) if tags else []
    asset = Asset(
        id=asset_id,
        tenant_id=user.tenant_id,
        kind=kind,
        title=clean_title,
        filename=filename,
        mime=mime,
        size=len(data),
        checksum=hashlib.sha256(data).hexdigest(),
        storage_key=storage_key,
        thumb_key=thumb_key,
        width=width,
        height=height,
        source="upload",
        created_by=str(user.id),
    )
    session.add(asset)
    await session.flush()
    session.add_all([AssetTag(asset_id=asset.id, tag=tag) for tag in clean_tags])
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.upload",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"kind": kind, "mime": mime, "size": len(data), "title": clean_title},
        request=request,
    )
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset, clean_tags)


@router.get("", response_model=AssetListOut)
async def list_assets(
    kind: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    sort: str = Query(default="created_desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=60),
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetListOut:
    if kind and kind not in ASSET_KINDS:
        raise AppError("invalid_kind", "素材类型不支持", 400)
    if sort not in _LIST_SORTS:
        raise AppError("invalid_sort", "排序参数不合法", 400)

    conditions = [Asset.tenant_id == user.tenant_id, Asset.deleted_at.is_(None)]
    if kind:
        conditions.append(Asset.kind == kind)
    if tag and tag.strip():
        wanted = normalize_tags([tag])
        if wanted:
            conditions.append(
                Asset.id.in_(select(AssetTag.asset_id).where(AssetTag.tag == wanted[0]))
            )
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        conditions.append(
            or_(
                Asset.title.ilike(pattern, escape="\\"),
                Asset.filename.ilike(pattern, escape="\\"),
            )
        )

    total = (
        await session.execute(select(func.count(Asset.id)).where(*conditions))
    ).scalar_one()
    order = (
        Asset.created_at.desc() if sort == "created_desc" else Asset.created_at.asc()
    )
    rows = (
        (
            await session.execute(
                select(Asset)
                .where(*conditions)
                .order_by(order, Asset.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    tags = await _tags_for(session, [row.id for row in rows])
    return AssetListOut(
        items=[_asset_out(row, tags.get(row.id, [])) for row in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


@router.get("/usage", response_model=AssetUsageOut)
async def asset_usage(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetUsageOut:
    rows = (
        await session.execute(
            select(
                Asset.kind,
                func.count(Asset.id),
                func.coalesce(func.sum(Asset.size), 0),
            )
            .where(Asset.tenant_id == user.tenant_id, Asset.deleted_at.is_(None))
            .group_by(Asset.kind)
        )
    ).all()
    return AssetUsageOut(
        total_size=sum(int(size) for _, _, size in rows),
        count=sum(int(count) for _, count, _ in rows),
        by_kind={kind: int(count) for kind, count, _ in rows},
    )


@router.patch("/{asset_id}", response_model=AssetOut)
async def update_asset(
    asset_id: str,
    payload: AssetUpdate,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetOut:
    asset = await _owned_asset(session, asset_id, user)
    if payload.title is not None and payload.title.strip():
        asset.title = payload.title.strip()[:200]
    if payload.tags is not None:
        tags = normalize_tags(payload.tags)
        await session.execute(delete(AssetTag).where(AssetTag.asset_id == asset.id))
        session.add_all([AssetTag(asset_id=asset.id, tag=tag) for tag in tags])
    else:
        tags = (await _tags_for(session, [asset.id])).get(asset.id, [])
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.update",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"title": asset.title, "tags": tags},
        request=request,
    )
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset, tags)


@router.delete("/{asset_id}", status_code=204)
async def delete_asset(
    asset_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    asset = await _owned_asset(session, asset_id, user)
    asset.deleted_at = datetime.now(UTC)
    kit = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    if kit is not None:
        if kit.logo_asset_id == asset.id:
            kit.logo_asset_id = None
        if kit.qr_asset_id == asset.id:
            kit.qr_asset_id = None
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.delete",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"kind": asset.kind, "title": asset.title},
        request=request,
    )
    await session.commit()
    return Response(status_code=204)


@router.get("/{asset_id}/usage", response_model=AssetRefUsageOut)
async def asset_ref_usage(
    asset_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetRefUsageOut:
    asset = await _owned_asset(session, asset_id, user)
    rows = (
        await session.execute(
            select(ContentAssetRef.content_id, func.max(ContentAssetRef.version))
            .where(
                ContentAssetRef.asset_id == asset.id,
                ContentAssetRef.tenant_id == user.tenant_id,
            )
            .group_by(ContentAssetRef.content_id)
        )
    ).all()
    titles: dict[uuid.UUID, str] = {}
    if rows:
        titles = dict(
            (
                await session.execute(
                    select(Content.id, Content.title).where(
                        Content.id.in_([content_id for content_id, _ in rows])
                    )
                )
            ).all()
        )
    kit = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    return AssetRefUsageOut(
        contents=[
            ContentUsageOut(
                id=str(content_id),
                title=titles.get(content_id, ""),
                version=int(version),
            )
            for content_id, version in rows
        ],
        brand_kit={
            "logo": bool(kit and kit.logo_asset_id == asset.id),
            "qr": bool(kit and kit.qr_asset_id == asset.id),
        },
    )


class PreviewRefsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refs: list[str] = Field(min_length=1, max_length=50)


class PreviewUrlsOut(BaseModel):
    urls: dict[str, str]


async def _public_asset(session: AsyncSession, asset_id: str) -> Asset:
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    row = (
        await session.execute(
            select(Asset).where(Asset.id == parsed, Asset.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row


def _file_response(
    storage: StorageBackend,
    tenant_id: str,
    storage_key: str,
    mime: str,
    *,
    cache: str,
) -> Response:
    try:
        data = storage.read_asset(tenant_id, storage_key)
    except StorageNotFound:
        raise AppError("asset_not_found", "素材文件不存在", 404) from None
    except (StorageError, OSError):
        raise AppError("asset_storage_failed", "素材读取失败", 500) from None
    return Response(
        content=data,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": cache,
        },
    )


@router.get("/files/signed")
async def signed_asset_file(
    asset: str,
    exp: int,
    sig: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    thumb: int = Query(default=0, ge=0, le=1),
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _public_asset(session, asset)
    if not verify_asset_ref(row.tenant_id, str(row.id), exp, sig):
        raise AppError("asset_signature_invalid", "素材链接无效或已过期", 403)
    use_thumb = bool(thumb and row.thumb_key)
    return _file_response(
        storage,
        row.tenant_id,
        row.thumb_key if use_thumb else row.storage_key,
        "image/jpeg" if use_thumb else row.mime,
        cache="private, max-age=900",
    )


@router.get("/{asset_id}/file")
async def asset_file(
    asset_id: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    thumb: int = Query(default=0, ge=0, le=1),
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _owned_asset(session, asset_id, user)
    use_thumb = bool(thumb and row.thumb_key)
    return _file_response(
        storage,
        row.tenant_id,
        row.thumb_key if use_thumb else row.storage_key,
        "image/jpeg" if use_thumb else row.mime,
        cache="private, max-age=300",
    )


@router.get("/{asset_id}/download")
async def download_asset(
    asset_id: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _owned_asset(session, asset_id, user)
    try:
        data = storage.read_asset(row.tenant_id, row.storage_key)
    except StorageNotFound:
        raise AppError("asset_not_found", "素材文件不存在", 404) from None
    except (StorageError, OSError):
        raise AppError("asset_storage_failed", "素材读取失败", 500) from None
    ext = _MIME_EXT.get(row.mime, "")
    header = (
        f'attachment; filename="asset{ext}"; '
        f"filename*=UTF-8''{quote(row.filename, safe='')}"
    )
    return Response(
        content=data,
        media_type=row.mime,
        headers={
            "Content-Disposition": header,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/preview-urls", response_model=PreviewUrlsOut)
async def preview_urls(
    payload: PreviewRefsIn,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PreviewUrlsOut:
    wanted: dict[uuid.UUID, str] = {}
    for ref in payload.refs:
        raw = ref.removeprefix("nm-asset:")
        try:
            parsed = uuid.UUID(raw)
        except (ValueError, TypeError):
            continue
        wanted[parsed] = ref
    if not wanted:
        return PreviewUrlsOut(urls={})
    rows = (
        (
            await session.execute(
                select(Asset).where(
                    Asset.id.in_(list(wanted)),
                    Asset.tenant_id == user.tenant_id,
                    Asset.deleted_at.is_(None),
                    Asset.kind == "image",
                )
            )
        )
        .scalars()
        .all()
    )
    return PreviewUrlsOut(
        urls={
            wanted[row.id]: build_asset_url(row.tenant_id, str(row.id)) for row in rows
        }
    )
