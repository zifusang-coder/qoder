import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.projects import MediaJobOut, _enqueue_media_job, _media_job_out
from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset
from app.models.profile import Profile
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishEvent, PublishJob
from app.models.user import User
from app.permissions import admin_access, editor_access, has_role, viewer_access
from app.publish.adapters import adapter_for
from app.publish.base import Platform, PublishConfigError, PublishError
from app.publish.credentials import load_credential
from app.publish.export import MANUAL_EXPORT_PLATFORMS, ExportAdapter
from app.publish.registry import (
    CAP_AUTO,
    CAP_MANUAL,
    capability_for,
    content_kind_label,
    spec_for,
)
from app.publish.state import InvalidTransition
from app.queue import get_queue
from app.services.assets import parse_asset_refs
from app.services.audit import record, record_best_effort
from app.services.media import create_media_job
from app.services.precheck import run_precheck
from app.services.publish import (
    ContentChanged,
    JobNotFound,
    JobNotReschedulable,
    apply_action,
    apply_precheck,
    confirm_job,
    execute_job,
    export_job,
    reopen,
    reschedule,
)
from app.services.review import unresolved_counts
from app.skills.registry import SkillRegistry, get_registry
from app.storage import StorageBackend, StorageError, get_storage

router = APIRouter(prefix="/publish", tags=["publish"])
logger = logging.getLogger(__name__)

USER_ACTIONS = {"approve", "reject", "cancel", "retry"}
SYSTEM_ACTIONS = {
    "submit",
    "pass",
    "fail",
    "succeed",
    "export_done",
    "publish",
    "export",
}
INTERNAL_ACTIONS = {"reopen"}


def _require_tz(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("scheduled_at 必须包含时区")
    return value.astimezone(UTC)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_id: uuid.UUID
    platform: Platform
    account_id: uuid.UUID | None = None
    scheduled_at: datetime | None = None

    _validate_scheduled_at = field_validator("scheduled_at")(_require_tz)


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scheduled_at: datetime | None

    _validate_scheduled_at = field_validator("scheduled_at")(_require_tz)


class ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Annotated[str, StringConstraints(min_length=1, max_length=32)]
    note: Annotated[str, StringConstraints(max_length=500)] = ""


class WechatDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme_id: uuid.UUID | None = None


class CoverIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: str = Field(default="杂志简约", max_length=60)
    ratio: Literal["wechat_cover", "xhs_first", "video_cover"] = "wechat_cover"
    subtitle: str | None = Field(default=None, max_length=80)


class JobOut(BaseModel):
    id: str
    content_id: str
    content_version: int
    content_kind: str
    project_id: str
    content_title: str
    content_excerpt: str
    content_cover: str | None
    platform: str
    account_id: str | None
    account_name: str | None
    status: str
    scheduled_at: datetime | None
    published_at: datetime | None
    external_id: str
    external_url: str
    export_path: str
    bot_state: str
    bot_screenshot: str
    attempts: int
    error: str
    checks: dict
    unresolved_comments: int = 0
    created_at: datetime
    updated_at: datetime


class JobList(BaseModel):
    items: list[JobOut]
    total: int


class PrecheckOut(BaseModel):
    job: JobOut
    passed: bool
    errors: int
    warnings: int
    issues: list[dict]


EXCERPT_CHARS = 200


def _excerpt(body: str) -> str:
    return " ".join(body.split())[:EXCERPT_CHARS]


def _out(
    job: PublishJob,
    content_kind: str = "",
    *,
    project_id: str = "",
    content_title: str = "",
    content_excerpt: str = "",
    content_cover: str | None = None,
    account_name: str | None = None,
    unresolved_comments: int = 0,
) -> JobOut:
    return JobOut(
        id=str(job.id),
        content_id=str(job.content_id),
        content_version=job.content_version,
        content_kind=content_kind,
        project_id=project_id,
        content_title=content_title,
        content_excerpt=content_excerpt,
        content_cover=content_cover,
        platform=job.platform,
        account_id=str(job.account_id) if job.account_id else None,
        account_name=account_name,
        status=job.status,
        scheduled_at=_utc(job.scheduled_at),
        published_at=_utc(job.published_at),
        external_id=job.external_id,
        external_url=job.external_url,
        export_path=job.export_path,
        bot_state=job.bot_state,
        bot_screenshot=job.bot_screenshot,
        attempts=job.attempts,
        error=job.error,
        checks=job.checks or {},
        unresolved_comments=unresolved_comments,
        created_at=_utc(job.created_at),
        updated_at=_utc(job.updated_at),
    )


def _list_out(
    job: PublishJob,
    content: Content,
    version: ContentVersion | None,
    account: PlatformAccount | None,
    *,
    unresolved_comments: int = 0,
) -> JobOut:
    meta = version.meta if version is not None and isinstance(version.meta, dict) else {}
    cover = next(
        (
            meta[key]
            for key in ("cover", "preview")
            if isinstance(meta.get(key), str) and meta[key]
        ),
        None,
    )
    return _out(
        job,
        content.kind,
        project_id=str(content.project_id),
        content_title=version.title if version is not None else content.title,
        content_excerpt=_excerpt(version.body) if version is not None else "",
        content_cover=cover,
        account_name=account.name if account is not None else None,
        unresolved_comments=unresolved_comments,
    )


async def _job_out(
    session: AsyncSession, job: PublishJob, content_kind: str | None = None
) -> JobOut:
    kind = content_kind
    if kind is None:
        kind = (
            await session.execute(
                select(Content.kind).where(Content.id == job.content_id)
            )
        ).scalar_one_or_none() or ""
    counts = await unresolved_counts(session, job.tenant_id, [job.content_id])
    return _out(job, kind, unresolved_comments=counts.get(job.content_id, 0))


def _job_id(job_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(job_id)
    except (ValueError, TypeError):
        raise AppError("not_found", "发布任务不存在", 404) from None


async def _owned_job(session: AsyncSession, job_id: str, user: User) -> PublishJob:
    job = (
        await session.execute(
            select(PublishJob).where(
                PublishJob.id == _job_id(job_id),
                PublishJob.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise AppError("not_found", "发布任务不存在", 404)
    return job


async def _find_job_by_key(
    session: AsyncSession, tenant_id: str, idempotency_key: str
) -> PublishJob | None:
    return (
        await session.execute(
            select(PublishJob)
            .where(
                PublishJob.tenant_id == tenant_id,
                PublishJob.idempotency_key == idempotency_key,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _replay_existing(
    session: AsyncSession,
    existing: PublishJob,
    payload: JobIn,
    user: User,
    response: Response,
) -> JobOut:
    tenant_id = user.tenant_id
    actor = user.email
    can_manage_schedule = has_role(user, "admin")
    for attempt in range(2):
        key = existing.idempotency_key
        try:
            if existing.status == "cancelled":
                if not can_manage_schedule:
                    raise AppError("forbidden", "权限不足", 403)
                job = await reopen(
                    session,
                    existing.id,
                    tenant_id=tenant_id,
                    actor=actor,
                    scheduled_at=payload.scheduled_at,
                )
            elif payload.scheduled_at is not None and _utc(
                payload.scheduled_at
            ) != _utc(existing.scheduled_at):
                if not can_manage_schedule:
                    raise AppError("forbidden", "权限不足", 403)
                job = await reschedule(
                    session,
                    existing.id,
                    payload.scheduled_at,
                    tenant_id=tenant_id,
                )
            else:
                job = existing
        except InvalidTransition:
            await session.rollback()
            existing = await _find_job_by_key(session, tenant_id, key)
            if existing is None:
                raise AppError("not_found", "发布任务不存在", 404) from None
            if attempt == 0:
                continue
            raise AppError(
                "invalid_transition", "发布任务状态已变化，请重试", 409
            ) from None
        except JobNotFound:
            raise AppError("not_found", "发布任务不存在", 404) from None
        except JobNotReschedulable as exc:
            raise AppError("job_not_reschedulable", str(exc), 409) from exc
        response.status_code = 200
        return await _job_out(session, job)
    raise AppError("invalid_transition", "发布任务状态已变化，请重试", 409)


@router.get("/jobs", response_model=JobList)
async def list_jobs(
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobList:
    base = select(PublishJob).where(PublishJob.tenant_id == user.tenant_id)
    if status is not None:
        base = base.where(PublishJob.status == status)
    total = (
        await session.execute(select(func.count()).select_from(base.subquery()))
    ).scalar_one()
    stmt = (
        select(PublishJob, Content, ContentVersion, PlatformAccount)
        .join(
            Content,
            (Content.id == PublishJob.content_id)
            & (Content.tenant_id == PublishJob.tenant_id),
        )
        .outerjoin(
            ContentVersion,
            (ContentVersion.content_id == PublishJob.content_id)
            & (ContentVersion.version == PublishJob.content_version)
            & (ContentVersion.tenant_id == PublishJob.tenant_id),
        )
        .outerjoin(
            PlatformAccount,
            (PlatformAccount.id == PublishJob.account_id)
            & (PlatformAccount.tenant_id == PublishJob.tenant_id),
        )
        .where(PublishJob.tenant_id == user.tenant_id)
    )
    if status is not None:
        stmt = stmt.where(PublishJob.status == status)
    stmt = (
        stmt.order_by(PublishJob.created_at.desc(), PublishJob.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(stmt)).all()
    counts = await unresolved_counts(
        session, user.tenant_id, [row[1].id for row in rows]
    )
    return JobList(
        items=[
            _list_out(*row, unresolved_comments=counts.get(row[1].id, 0))
            for row in rows
        ],
        total=total,
    )


@router.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(
    payload: JobIn,
    response: Response,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    content = (
        await session.execute(
            select(Content).where(
                Content.id == payload.content_id,
                Content.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)

    idempotency_key = (
        f"{content.id}:{content.current_version}:"
        f"{payload.platform}:{payload.account_id or '-'}"
    )
    existing = await _find_job_by_key(session, user.tenant_id, idempotency_key)
    if existing is not None:
        return await _replay_existing(session, existing, payload, user, response)

    if content.current_version < 1:
        raise AppError("empty_content", "内容还没有可发布的版本", 409)

    version = (
        await session.execute(
            select(ContentVersion).where(
                ContentVersion.content_id == content.id,
                ContentVersion.version == content.current_version,
                ContentVersion.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if version is None or not version.body.strip():
        raise AppError("empty_content", "当前版本正文为空，无法发布", 409)

    if content.platform != payload.platform:
        raise AppError("platform_mismatch", "内容平台与发布平台不一致", 409)

    spec = spec_for(payload.platform)
    capability = capability_for(payload.platform, content.kind)
    if content.kind not in spec.content_capabilities:
        raise AppError(
            "platform_content_mismatch",
            f"{spec.label}不支持{content_kind_label(content.kind)}内容",
            409,
        )

    account = None
    if payload.account_id is not None:
        account = (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.id == payload.account_id,
                    PlatformAccount.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if account is None:
            raise AppError("not_found", "账号不存在", 404)
        if account.platform != payload.platform:
            raise AppError(
                "account_platform_mismatch", "账号平台与发布平台不一致", 409
            )
        if account.status != "active":
            raise AppError("account_inactive", "账号已停用", 409)

    if capability == CAP_AUTO and account is None:
        raise AppError("account_missing", "请先选择并授权发布账号", 409)

    job = PublishJob(
        tenant_id=user.tenant_id,
        content_id=content.id,
        content_version=content.current_version,
        platform=payload.platform,
        account_id=account.id if account is not None else None,
        status="draft",
        idempotency_key=idempotency_key,
        scheduled_at=payload.scheduled_at,
    )
    session.add(job)
    try:
        await session.flush()
        session.add(
            PublishEvent(
                tenant_id=user.tenant_id,
                job_id=job.id,
                from_status="created",
                to_status="draft",
                action="create",
                actor=user.email,
            )
        )
        await record(
            session,
            tenant_id=user.tenant_id,
            action="publish.create",
            actor=user,
            resource_type="publish_job",
            resource_id=str(job.id),
            detail={"platform": job.platform},
            request=request,
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await _find_job_by_key(session, user.tenant_id, idempotency_key)
        if existing is None:
            raise
        return await _replay_existing(session, existing, payload, user, response)
    await session.refresh(job)
    counts = await unresolved_counts(session, user.tenant_id, [content.id])
    return _out(
        job, content.kind, unresolved_comments=counts.get(content.id, 0)
    )


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(
    job_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    return await _job_out(session, await _owned_job(session, job_id, user))


@router.post("/jobs/{job_id}/precheck", response_model=PrecheckOut)
async def precheck_job(
    job_id: str,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PrecheckOut:
    job = await _owned_job(session, job_id, user)
    if job.status not in {"draft", "precheck_failed", "prechecking"}:
        raise AppError(
            "invalid_state",
            "只有草稿、检查未通过或检查中的任务可以执行检查",
            409,
        )

    content = (
        await session.execute(
            select(Content).where(
                Content.id == job.content_id,
                Content.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)

    version = (
        await session.execute(
            select(ContentVersion).where(
                ContentVersion.content_id == content.id,
                ContentVersion.version == job.content_version,
                ContentVersion.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise AppError("empty_content", "发布版本不存在", 409)

    project = (
        await session.execute(
            select(Project).where(
                Project.id == content.project_id,
                Project.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise AppError("not_found", "项目不存在", 404)

    taboos: list[str] = []
    if project.profile_id is not None:
        profile = (
            await session.execute(
                select(Profile).where(
                    Profile.id == project.profile_id,
                    Profile.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if profile is not None:
            taboos = profile.taboos or []

    report = run_precheck(
        version.body,
        title=version.title,
        platform=job.platform,
        taboos=taboos,
        content_status=content.status,
    )

    try:
        job = await apply_precheck(
            session,
            job.id,
            report,
            tenant_id=user.tenant_id,
            actor=user.email,
        )
    except InvalidTransition as exc:
        raise AppError(
            "invalid_state", "发布任务状态已变化，请刷新后重试", 409
        ) from exc
    except JobNotFound as exc:
        raise AppError("not_found", "发布任务不存在", 404) from exc

    return PrecheckOut(job=_out(job, content.kind), **report)


@router.post("/jobs/{job_id}/execute", response_model=JobOut)
async def execute_publish(
    job_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage),  # noqa: B008
) -> JobOut:
    job = await _owned_job(session, job_id, user)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == job.content_id,
                Content.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)

    try:
        spec = spec_for(job.platform)
        capability = capability_for(job.platform, content.kind)
    except KeyError:
        raise AppError(
            "platform_not_available", "未知平台，暂不支持自动发布", 409
        ) from None

    if capability == CAP_MANUAL:
        raise AppError("manual_export_required", "该平台请使用导出流程", 409)
    if capability != CAP_AUTO:
        raise AppError(
            "platform_not_available",
            spec.note or f"{spec.label}暂不支持自动发布",
            409,
        )

    try:
        adapter = adapter_for(job.platform)
    except PublishConfigError as exc:
        raise AppError("platform_not_available", str(exc), 409) from exc

    try:
        job = await execute_job(
            session,
            job.id,
            adapter,
            tenant_id=user.tenant_id,
            actor=user.email,
            storage=storage,
        )
    except InvalidTransition as exc:
        raise AppError(
            "invalid_state", "发布任务状态已变化，请刷新后重试", 409
        ) from exc
    except ContentChanged as exc:
        raise AppError("content_changed", str(exc), 409) from exc
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from exc
    except PublishError as exc:
        raise AppError("publish_failed", str(exc), 502) from exc
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.execute",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        request=request,
    )
    return _out(job, content.kind)


@router.post("/jobs/{job_id}/confirm", response_model=JobOut)
async def confirm_publish(
    job_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    """人工确认浏览器平台草稿：调 bot confirm 并回写外部链接与状态。"""
    try:
        job = await confirm_job(
            session,
            _job_id(job_id),
            tenant_id=user.tenant_id,
            actor=user.email,
        )
    except JobNotFound as exc:
        raise AppError("not_found", "发布任务不存在", 404) from exc
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.bot_confirm",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={"state": job.bot_state},
        request=request,
    )
    return await _job_out(session, job)


@router.post("/jobs/{job_id}/export", response_model=JobOut)
async def export_publish(
    job_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage),  # noqa: B008
) -> JobOut:
    job = await _owned_job(session, job_id, user)
    if job.platform not in MANUAL_EXPORT_PLATFORMS:
        raise AppError("export_unsupported", "该平台不支持手动导出，请使用自动发布", 409)

    try:
        job = await export_job(
            session,
            job.id,
            ExportAdapter(storage),
            tenant_id=user.tenant_id,
            actor=user.email,
        )
    except JobNotFound as exc:
        raise AppError("not_found", str(exc), 404) from exc
    except InvalidTransition as exc:
        raise AppError(
            "invalid_state", "发布任务状态已变化，请刷新后重试", 409
        ) from exc
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.export",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={"platform": job.platform},
        request=request,
    )
    return await _job_out(session, job)


@router.patch("/jobs/{job_id}/schedule", response_model=JobOut)
async def schedule_job(
    job_id: str,
    payload: ScheduleIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    parsed = _job_id(job_id)
    try:
        job = await reschedule(
            session, parsed, payload.scheduled_at, tenant_id=user.tenant_id
        )
    except JobNotFound as exc:
        raise AppError("not_found", str(exc), 404) from exc
    except JobNotReschedulable as exc:
        raise AppError("job_not_reschedulable", str(exc), 409) from exc
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.schedule",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={
            "scheduled_at": (
                payload.scheduled_at.isoformat()
                if payload.scheduled_at is not None
                else ""
            )
        },
        request=request,
    )
    return await _job_out(session, job)


@router.post("/jobs/{job_id}/actions", response_model=JobOut)
async def act_on_job(
    job_id: str,
    payload: ActionIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> JobOut:
    if payload.action not in USER_ACTIONS | SYSTEM_ACTIONS | INTERNAL_ACTIONS:
        raise AppError("unknown_action", "未知动作", 422)

    if payload.action in SYSTEM_ACTIONS | INTERNAL_ACTIONS:
        raise AppError("action_forbidden", "该动作不能通过此接口执行", 403)

    parsed = _job_id(job_id)
    try:
        job = await apply_action(
            session,
            parsed,
            payload.action,
            tenant_id=user.tenant_id,
            actor=user.email,
            note=payload.note,
        )
    except JobNotFound as exc:
        raise AppError("not_found", str(exc), 404) from exc
    except InvalidTransition as exc:
        raise AppError("invalid_transition", str(exc), 409) from exc
    except ContentChanged as exc:
        raise AppError("content_changed", str(exc), 409) from exc
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.action",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={"action": payload.action},
        request=request,
    )
    return await _job_out(session, job)


@router.post("/jobs/{job_id}/wechat-draft", response_model=JobOut)
async def create_wechat_draft(
    job_id: str,
    payload: WechatDraftIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage),  # noqa: B008
) -> JobOut:
    import httpx

    from app.models.wechat import WechatTheme
    from app.publish.wechat import WeChatMPAdapter
    from app.services.wechat_media import replace_body_images, upload_image
    from app.services.wechat_metrics import WechatMetricsError, stable_access_token
    from app.services.wechat_render import render_wechat_html

    job = await _owned_job(session, job_id, user)
    if job.platform != "wechat":
        raise AppError("platform_mismatch", "仅公众号任务支持一键草稿", 409)
    version = (
        await session.execute(
            select(ContentVersion).where(
                ContentVersion.content_id == job.content_id,
                ContentVersion.version == job.content_version,
                ContentVersion.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if version is None or not version.body.strip():
        raise AppError("empty_content", "发布版本不存在或正文为空", 409)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == job.content_id, Content.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)

    tokens: dict = {}
    if payload.theme_id is not None:
        theme = (
            await session.execute(
                select(WechatTheme).where(
                    WechatTheme.id == payload.theme_id,
                    WechatTheme.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if theme is None:
            raise AppError("not_found", "主题不存在", 404)
        tokens = theme.tokens if isinstance(theme.tokens, dict) else {}

    if job.account_id is None:
        raise AppError("account_missing", "请先选择并授权发布账号", 409)
    account = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == job.account_id,
                PlatformAccount.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if account is None or account.status != "active":
        raise AppError("account_inactive", "账号已停用", 409)

    # 二维码取品牌套件 qr_asset_id，上传微信图床后注入渲染器；
    # 任一步失败只省略二维码，不阻塞草稿。
    qr_url = ""
    if tokens.get("showQr") == "on":
        from app.models.asset import BrandKit

        kit = (
            await session.execute(
                select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
            )
        ).scalar_one_or_none()
        if kit is not None and kit.qr_asset_id is not None:
            qr_asset = (
                await session.execute(
                    select(Asset).where(
                        Asset.id == kit.qr_asset_id,
                        Asset.tenant_id == user.tenant_id,
                        Asset.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if qr_asset is not None:
                try:
                    qr_bytes = storage.read_asset(user.tenant_id, qr_asset.storage_key)
                    qr_creds = load_credential(
                        account, ("app_id", "app_secret"), label="公众号"
                    )
                    async with httpx.AsyncClient() as qr_client:
                        qr_token = await stable_access_token(qr_client, qr_creds)
                        qr_url = (
                            await upload_image(
                                qr_client, qr_token, filename="qr.png", data=qr_bytes
                            )
                        )["url"]
                except Exception as exc:  # noqa: BLE001 - 装饰失败不阻塞草稿
                    # 只记录异常类型：绝不落 token/secret/完整 URL 查询串
                    logger.warning("wechat qr upload skipped (%s)", type(exc).__name__)
                    qr_url = ""

    html = render_wechat_html(version.body, tokens, qr_url=qr_url)
    cover_path = version.meta.get("cover") if isinstance(version.meta, dict) else None

    asset_bytes: dict[str, bytes] = {}
    for asset_id in parse_asset_refs(version.body):
        asset = (
            await session.execute(
                select(Asset).where(
                    Asset.id == uuid.UUID(asset_id),
                    Asset.tenant_id == user.tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if asset is None:
            continue
        try:
            asset_bytes[f"nm-asset:{asset_id}"] = storage.read_asset(
                user.tenant_id, asset.storage_key
            )
        except (StorageError, OSError):
            continue

    adapter = WeChatMPAdapter()
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
        async with httpx.AsyncClient() as client:
            try:
                token = await stable_access_token(client, creds)
            except WechatMetricsError as exc:
                raise AppError(
                    "publish_failed",
                    "公众号 access_token 获取失败，请检查账号凭据与公众号 IP 白名单",
                    502,
                ) from exc
            html, failed = await replace_body_images(
                client,
                token,
                storage,
                str(content.project_id),
                html,
                asset_bytes=asset_bytes,
            )
            if isinstance(cover_path, str) and cover_path:
                data = storage.read_bytes(str(content.project_id), cover_path)
                uploaded = await upload_image(
                    client, token, filename="cover.png", data=data
                )
                thumb_media_id = uploaded["media_id"]
            else:
                meta = account.meta if isinstance(account.meta, dict) else {}
                thumb = meta.get("thumb_media_id")
                if not isinstance(thumb, str) or not thumb.strip():
                    raise PublishConfigError(
                        "公众号草稿需要封面图，请上传封面或配置 thumb_media_id"
                    )
                thumb_media_id = thumb.strip()
        media_id = await adapter.create_draft(
            creds=creds,
            title=version.title,
            html_body=html,
            thumb_media_id=thumb_media_id,
            account=account,
        )
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from exc
    except PublishError as exc:
        raise AppError("publish_failed", str(exc), 502) from exc

    job.external_id = media_id
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.wechat.draft",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={
            "theme": str(payload.theme_id) if payload.theme_id else "builtin",
            "unreplaced": len(failed),
        },
        request=request,
    )
    await session.refresh(job)
    return _out(job, content.kind)


@router.post("/jobs/{job_id}/cover", response_model=MediaJobOut, status_code=202)
async def create_job_cover(
    job_id: str,
    payload: CoverIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    registry: SkillRegistry = Depends(get_registry),  # noqa: B008
    queue: ArqRedis | None = Depends(get_queue),  # noqa: B008
) -> MediaJobOut:
    """为发布任务关联内容生成 AI 封面，成功后回链到内容当前版本。"""
    job = await _owned_job(session, job_id, user)
    if job.content_id is None:
        raise AppError("content_missing", "发布任务未关联内容", 400)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == job.content_id, Content.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)
    project = (
        await session.execute(
            select(Project).where(
                Project.id == content.project_id, Project.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise AppError("not_found", "项目不存在", 404)

    media_job = await create_media_job(
        session=session,
        registry=registry,
        tenant_id=user.tenant_id,
        project=project,
        skill_id="cover-image",
        payload={
            # Content 标题上限 300，cover-image manifest 的 title maxLength 为 60
            "title": (content.title or "")[:60],
            "subtitle": payload.subtitle,
            "style": payload.style,
            "ratio": payload.ratio,
            "link_content_id": str(job.content_id),
        },
        created_by=user.id,
    )
    await _enqueue_media_job(queue, session, media_job)
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="media.create",
        actor=user,
        resource_type="media_job",
        resource_id=str(media_job.id),
        detail={"job_id": str(job.id), "content_id": str(job.content_id)},
        request=request,
    )
    return _media_job_out(media_job)
