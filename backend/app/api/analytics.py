import uuid
from datetime import UTC, date, datetime
from typing import Annotated

import jsonschema
from fastapi import APIRouter, Depends, File, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.analytics import AnalyticsImportProfile, AnalyticsUnmatchedArticle
from app.models.project import Content, Project
from app.models.publish import PlatformAccount
from app.models.user import User
from app.permissions import admin_access, editor_access, viewer_access
from app.services.analytics import (
    import_csv,
    latest_snapshots,
    preview_csv,
    validate_mappings,
)
from app.services.analytics_insights import collect_insights
from app.services.audit import record_best_effort
from app.services.postmortem import generate_postmortem
from app.services.wechat_metrics import (
    WechatMetricsError,
    assign_unmatched,
    map_wechat_error,
    refresh_account_metrics,
)
from app.skills.manifest import ManifestError
from app.skills.registry import SkillRegistry, get_registry
from app.skills.runner import ScriptError

router = APIRouter(prefix="/analytics", tags=["analytics"])

MAX_CSV_BYTES = 5 * 1024 * 1024
# multipart 边界与表单字段的容差，超过该声明长度直接拒绝
CONTENT_LENGTH_SLACK = 1024 * 1024


class ImportResult(BaseModel):
    upserted: int
    errors: list[str]


class ImportPreviewOut(BaseModel):
    rows_total: int
    rows_valid: int
    rows_invalid: int
    errors: list[str]
    sample: list[dict[str, str]]


class OverviewItem(BaseModel):
    content_id: str
    title: str
    platform: str
    has_data: bool
    captured_at: date | None = None
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0
    followers_delta: int = 0


class OverviewTotals(BaseModel):
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0
    followers_delta: int = 0


class OverviewOut(BaseModel):
    items: list[OverviewItem]
    totals: OverviewTotals
    engagement_rate: float


class ChannelInsight(BaseModel):
    platform: str
    contents: int
    views: int
    interactions: int
    engagement_rate: float


class ContentInsight(BaseModel):
    content_id: str
    title: str
    platform: str
    views: int
    interactions: int
    engagement_rate: float


class TimeBucket(BaseModel):
    weekday: int
    hour: int
    samples: int
    avg_views: int
    avg_interactions: float
    engagement_rate: float


class BestSlot(BaseModel):
    weekday: int | None = None
    hour: int
    samples: int
    avg_views: int
    avg_interactions: float
    source: str


class InsightsOut(BaseModel):
    channels: list[ChannelInsight]
    contents: list[ContentInsight]
    time_buckets: list[TimeBucket]
    best_slots: list[BestSlot]
    has_time_data: bool
    published_contents: int


class PostmortemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ] = "postmortem"


class PostmortemOut(BaseModel):
    report: dict
    memory_ids: list[str]
    run_id: str


class ImportProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=50)
    platform: str = Field(min_length=1, max_length=32)
    mappings: dict[str, str]
    is_default: bool = False


class ImportProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=50)
    platform: str | None = Field(default=None, min_length=1, max_length=32)
    mappings: dict[str, str] | None = None
    is_default: bool | None = None


class ImportProfileOut(BaseModel):
    id: str
    name: str
    platform: str
    mappings: dict[str, str]
    is_default: bool
    created_at: datetime | None


async def _read_csv(request: Request, file: UploadFile) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = 0
        if declared_size > MAX_CSV_BYTES + CONTENT_LENGTH_SLACK:
            raise AppError("file_too_large", "CSV 超过 5MB", 413)

    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_CSV_BYTES:
            raise AppError("file_too_large", "CSV 超过 5MB", 413)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/import", response_model=ImportResult)
async def import_analytics(
    request: Request,
    file: Annotated[UploadFile, File()],
    profile_id: uuid.UUID | None = None,
    dry_run: bool = False,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportResult:
    profile = (
        await _owned_profile(session, profile_id, user.tenant_id)
        if profile_id is not None
        else None
    )
    data = await _read_csv(request, file)
    upserted, errors = await import_csv(
        session, user, data, profile=profile, dry_run=dry_run
    )
    return ImportResult(upserted=upserted, errors=errors)


@router.post("/import/preview", response_model=ImportPreviewOut)
async def preview_import(
    request: Request,
    file: Annotated[UploadFile, File()],
    profile_id: uuid.UUID | None = None,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportPreviewOut:
    profile = (
        await _owned_profile(session, profile_id, user.tenant_id)
        if profile_id is not None
        else None
    )
    data = await _read_csv(request, file)
    parsed = await preview_csv(session, user.tenant_id, data, profile=profile)
    return ImportPreviewOut(
        rows_total=parsed.rows_total,
        rows_valid=parsed.rows_valid,
        rows_invalid=parsed.rows_total - parsed.rows_valid,
        errors=parsed.errors,
        sample=parsed.sample,
    )


async def _require_project(
    session: AsyncSession, tenant_id: str, project_id: uuid.UUID
) -> Project:
    project = (
        await session.execute(
            select(Project).where(
                Project.id == project_id,
                Project.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise AppError("not_found", "项目不存在", 404)
    return project


def _profile_out(row: AnalyticsImportProfile) -> ImportProfileOut:
    return ImportProfileOut(
        id=str(row.id),
        name=row.name,
        platform=row.platform,
        mappings={str(key): str(value) for key, value in (row.mappings or {}).items()},
        is_default=row.is_default,
        created_at=row.created_at,
    )


async def _owned_profile(
    session: AsyncSession, profile_id: uuid.UUID, tenant_id: str
) -> AnalyticsImportProfile:
    row = (
        await session.execute(
            select(AnalyticsImportProfile).where(
                AnalyticsImportProfile.id == profile_id,
                AnalyticsImportProfile.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("not_found", "导入模板不存在", 404)
    return row


async def _clear_default(
    session: AsyncSession,
    tenant_id: str,
    platform: str,
    keep_id: uuid.UUID | None = None,
) -> None:
    stmt = (
        update(AnalyticsImportProfile)
        .where(
            AnalyticsImportProfile.tenant_id == tenant_id,
            AnalyticsImportProfile.platform == platform,
            AnalyticsImportProfile.is_default.is_(True),
        )
        .values(is_default=False)
        .execution_options(synchronize_session=False)
    )
    if keep_id is not None:
        stmt = stmt.where(AnalyticsImportProfile.id != keep_id)
    await session.execute(stmt)


@router.get("/import-profiles", response_model=list[ImportProfileOut])
async def list_import_profiles(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ImportProfileOut]:
    rows = (
        await session.execute(
            select(AnalyticsImportProfile)
            .where(AnalyticsImportProfile.tenant_id == user.tenant_id)
            .order_by(
                AnalyticsImportProfile.created_at.desc(),
                AnalyticsImportProfile.id.desc(),
            )
        )
    ).scalars().all()
    return [_profile_out(row) for row in rows]


@router.post("/import-profiles", response_model=ImportProfileOut, status_code=201)
async def create_import_profile(
    payload: ImportProfileIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportProfileOut:
    validate_mappings(payload.mappings)
    platform = payload.platform.strip()
    row = AnalyticsImportProfile(
        tenant_id=user.tenant_id,
        name=payload.name.strip(),
        platform=platform,
        mappings=payload.mappings,
        is_default=payload.is_default,
    )
    if payload.is_default:
        await _clear_default(session, user.tenant_id, platform)
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError(
            "import_profile_conflict", "模板名称重复或默认模板冲突", 409
        ) from None
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.create",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(row.id),
        detail={"name": row.name, "platform": row.platform},
        request=request,
    )
    await session.refresh(row)
    return _profile_out(row)


@router.patch("/import-profiles/{profile_id}", response_model=ImportProfileOut)
async def update_import_profile(
    profile_id: uuid.UUID,
    payload: ImportProfilePatch,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportProfileOut:
    row = await _owned_profile(session, profile_id, user.tenant_id)
    target_platform = (
        payload.platform.strip() if payload.platform is not None else row.platform
    )
    target_default = (
        payload.is_default if payload.is_default is not None else row.is_default
    )
    if payload.mappings is not None:
        validate_mappings(payload.mappings)
    if target_default:
        await _clear_default(
            session, user.tenant_id, target_platform, keep_id=row.id
        )
    if payload.mappings is not None:
        row.mappings = payload.mappings
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.platform is not None:
        row.platform = payload.platform.strip()
    if payload.is_default is not None:
        row.is_default = payload.is_default
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError(
            "import_profile_conflict", "模板名称重复或默认模板冲突", 409
        ) from None
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.update",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(row.id),
        detail={"name": row.name, "platform": row.platform},
        request=request,
    )
    await session.refresh(row)
    return _profile_out(row)


@router.delete("/import-profiles/{profile_id}", status_code=204)
async def delete_import_profile(
    profile_id: uuid.UUID,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    row = await _owned_profile(session, profile_id, user.tenant_id)
    name = row.name
    platform = row.platform
    await session.delete(row)
    await session.flush()
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.delete",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(profile_id),
        detail={"name": name, "platform": platform},
        request=request,
    )


@router.get("/overview", response_model=OverviewOut)
async def get_overview(
    project_id: uuid.UUID,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> OverviewOut:
    project = await _require_project(session, user.tenant_id, project_id)

    contents = (
        await session.execute(
            select(Content)
            .where(
                Content.project_id == project.id,
                Content.tenant_id == user.tenant_id,
            )
            .order_by(Content.created_at, Content.id)
        )
    ).scalars().all()

    latest = await latest_snapshots(
        session, user.tenant_id, [content.id for content in contents]
    )

    items: list[OverviewItem] = []
    totals = OverviewTotals()
    for content in contents:
        snapshot = latest.get(content.id)
        item = OverviewItem(
            content_id=str(content.id),
            title=content.title,
            platform=content.platform,
            has_data=snapshot is not None,
        )
        if snapshot is not None:
            item.captured_at = snapshot.captured_at
            item.views = snapshot.views
            item.likes = snapshot.likes
            item.comments = snapshot.comments
            item.shares = snapshot.shares
            item.saves = snapshot.saves
            item.followers_delta = snapshot.followers_delta
            totals.views += snapshot.views
            totals.likes += snapshot.likes
            totals.comments += snapshot.comments
            totals.shares += snapshot.shares
            totals.saves += snapshot.saves
            totals.followers_delta += snapshot.followers_delta
        items.append(item)

    interactions = (
        totals.likes + totals.comments + totals.shares + totals.saves
    )
    engagement_rate = (
        round(interactions / totals.views, 4) if totals.views > 0 else 0.0
    )
    return OverviewOut(
        items=items, totals=totals, engagement_rate=engagement_rate
    )


@router.get("/insights", response_model=InsightsOut)
async def get_insights(
    project_id: uuid.UUID,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> InsightsOut:
    project = await _require_project(session, user.tenant_id, project_id)
    data = await collect_insights(session, user.tenant_id, project.id)
    return InsightsOut(**data)


@router.post("/contents/{content_id}/postmortem", response_model=PostmortemOut)
async def postmortem(
    content_id: uuid.UUID,
    payload: PostmortemIn,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    registry: SkillRegistry = Depends(get_registry),  # noqa: B008
) -> PostmortemOut:
    try:
        result = await generate_postmortem(
            session=session,
            registry=registry,
            tenant_id=user.tenant_id,
            content_id=content_id,
            skill_id=payload.skill_id,
            created_by=user.id,
        )
    except ManifestError as exc:
        raise AppError("not_found", str(exc), 404) from exc
    except jsonschema.ValidationError as exc:
        raise AppError(
            "skill_inputs_invalid", "技能输入参数校验失败", 422
        ) from exc
    except ScriptError as exc:
        raise AppError("skill_script_failed", "后处理脚本执行失败", 500) from exc
    except ValueError as exc:
        raise AppError(
            "skill_output_invalid",
            "模型输出格式异常",
            502,
        ) from exc
    return PostmortemOut(**result)


class UnmatchedOut(BaseModel):
    id: str
    platform: str
    title: str
    published_at: date
    metrics: dict
    account_id: str | None = None
    resolved_at: datetime | None = None
    resolved_content_id: str | None = None
    created_at: datetime | None = None


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_id: uuid.UUID


def _unmatched_out(row: AnalyticsUnmatchedArticle) -> UnmatchedOut:
    return UnmatchedOut(
        id=str(row.id),
        platform=row.platform,
        title=row.title,
        published_at=row.published_at,
        metrics=row.metrics or {},
        account_id=str(row.account_id) if row.account_id else None,
        resolved_at=row.resolved_at,
        resolved_content_id=(
            str(row.resolved_content_id) if row.resolved_content_id else None
        ),
        created_at=row.created_at,
    )


@router.get("/unmatched", response_model=list[UnmatchedOut])
async def list_unmatched(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[UnmatchedOut]:
    rows = (
        await session.execute(
            select(AnalyticsUnmatchedArticle)
            .where(
                AnalyticsUnmatchedArticle.tenant_id == user.tenant_id,
                AnalyticsUnmatchedArticle.resolved_at.is_(None),
            )
            .order_by(
                AnalyticsUnmatchedArticle.published_at.desc(),
                AnalyticsUnmatchedArticle.id,
            )
            .limit(100)
        )
    ).scalars().all()
    return [_unmatched_out(row) for row in rows]


@router.post("/unmatched/{unmatched_id}/assign", response_model=UnmatchedOut)
async def assign_unmatched_article(
    unmatched_id: uuid.UUID,
    payload: AssignIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> UnmatchedOut:
    row = await assign_unmatched(
        session,
        tenant_id=user.tenant_id,
        unmatched_id=unmatched_id,
        content_id=payload.content_id,
        resolved_by=user.email,
    )
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.metrics.assign",
        actor=user,
        resource_type="analytics_unmatched_article",
        resource_id=str(row.id),
        detail={"content_id": str(payload.content_id)},
        request=request,
    )
    return _unmatched_out(row)


class RefreshIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: uuid.UUID | None = None


class RefreshResult(BaseModel):
    account_id: str
    ok: bool
    fetched: int = 0
    matched: int = 0
    unmatched: int = 0
    denied: bool = False
    error_code: str | None = None


async def _clear_metrics_failure(session: AsyncSession, account: PlatformAccount) -> None:
    """手动刷新成功后清除失败标记；按主键重载避免覆盖本次回收写入的 meta。"""
    row = await session.get(PlatformAccount, account.id)
    if row is None:
        return
    meta = dict(row.meta) if isinstance(row.meta, dict) else {}
    if meta.pop("metrics_last_error", None) is not None:
        row.meta = meta
        await session.commit()


@router.post("/refresh", response_model=list[RefreshResult])
async def refresh_metrics(
    request: Request,
    payload: RefreshIn | None = None,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[RefreshResult]:
    """手动触发公众号指标回收；空 body 刷新本租户全部活跃公众号账号。

    指定账号失败直接抛出映射后的错误（409/429/502）；批量刷新时单账号
    失败只体现在该账号结果里，不阻断其余账号。
    """
    account_id = payload.account_id if payload is not None else None
    query = select(PlatformAccount).where(
        PlatformAccount.tenant_id == user.tenant_id,
        PlatformAccount.platform == "wechat",
        PlatformAccount.status == "active",
    )
    if account_id is not None:
        query = query.where(PlatformAccount.id == account_id)
    accounts = (await session.execute(query)).scalars().all()
    if account_id is not None and not accounts:
        raise AppError("account_not_found", "公众号账号不存在", 404)
    results: list[RefreshResult] = []
    now = datetime.now(UTC)
    # 循环前快照 ID：中途 rollback 会让会话内实例全部过期，
    # 之后一律按主键重载，绝不再触碰快照里的 ORM 实例，避免同步懒加载
    # 抛 MissingGreenlet 导致整批 500。
    targets = [(str(account.id), account.id) for account in accounts]
    for target_id, target_key in targets:
        account = await session.get(PlatformAccount, target_key)
        if account is None:
            results.append(
                RefreshResult(
                    account_id=target_id,
                    ok=False,
                    error_code="wechat_metrics_failed",
                )
            )
            continue
        try:
            data = await refresh_account_metrics(session, account, now=now)
        except WechatMetricsError as exc:
            mapped = map_wechat_error(exc)
            if account_id is not None:
                raise mapped from None
            # 业务错误发生在任何写入之前，不回滚：避免把调用方会话中
            # 已加载的账号对象整体过期。
            results.append(
                RefreshResult(
                    account_id=target_id, ok=False, error_code=mapped.code
                )
            )
            continue
        except Exception:  # noqa: BLE001 - 单账号失败不阻断整批刷新
            # 回滚丢弃该账号未完成的写入；会话内实例随之过期，
            # 下一轮循环会按主键重载账号后再调用。失败结果只给通用
            # 错误码，不透传原始异常文本（避免泄露内部细节）。
            await session.rollback()
            if account_id is not None:
                raise AppError(
                    "wechat_metrics_failed", "公众号数据回收失败，请稍后重试", 502
                ) from None
            results.append(
                RefreshResult(
                    account_id=target_id,
                    ok=False,
                    error_code="wechat_metrics_failed",
                )
            )
            continue
        await _clear_metrics_failure(session, account)
        results.append(
            RefreshResult(
                account_id=target_id,
                ok=True,
                fetched=data["fetched"],
                matched=data["matched"],
                unmatched=data["unmatched"],
                denied=data["denied"],
            )
        )
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.refresh",
        actor=user,
        resource_type="analytics",
        resource_id=str(account_id or "all"),
        detail={
            "account_id": str(account_id) if account_id is not None else None,
            "all": account_id is None,
        },
        request=request,
    )
    return results
