"""分发 API：多平台分发任务的创建、列表、进度矩阵与整批取消。"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.distribution import DistributionTarget, DistributionTask
from app.models.project import Content
from app.models.publish import PlatformAccount, PublishJob
from app.models.user import User
from app.permissions import editor_access, viewer_access
from app.publish.registry import spec_for
from app.services.audit import record_best_effort
from app.services.distribution import (
    DistributionNotFound,
    cancel_distribution,
    create_distribution,
    get_distribution,
    sync_distribution,
)

router = APIRouter(prefix="/distributions", tags=["distributions"])

# 目标数量窗口：单任务至少 1 个、至多 10 个平台账号目标
MAX_TARGETS = 10

# job 状态 → 进度矩阵阶段；"data"（数据回流）由前端结合 metrics 派生，不在此映射
JOB_STAGE: dict[str, str] = {
    "draft": "draft",
    "prechecking": "checks",
    "precheck_failed": "failed",
    "awaiting_review": "review",
    "approved": "review",
    "publishing": "published",
    "published": "published",
    "publish_failed": "failed",
    "exporting": "published",
    "exported": "published",
    "export_failed": "failed",
    "cancelled": "cancelled",
}


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str
    account_id: uuid.UUID
    mode: str = "draft"


class DistributionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_id: uuid.UUID
    targets: list[TargetIn] = Field(min_length=1, max_length=MAX_TARGETS)


class DistributionTargetOut(BaseModel):
    platform: str
    account_id: str
    job_id: str
    status: str
    error_code: str


class DistributionListItem(BaseModel):
    id: str
    content_id: str
    content_version: int
    title: str
    status: str
    summary: dict[str, int]
    created_by: str
    created_at: datetime
    targets: list[DistributionTargetOut]


class DistributionList(BaseModel):
    items: list[DistributionListItem]
    total: int


class TargetJobOut(BaseModel):
    id: str
    status: str
    stage: str
    checks: dict
    bot_state: str
    bot_screenshot: str
    error: str
    attempts: int
    scheduled_at: datetime | None
    published_at: datetime | None
    external_id: str
    external_url: str


class TargetAccountOut(BaseModel):
    id: str
    name: str


class DistributionTargetDetail(BaseModel):
    platform: str
    platform_label: str
    account_id: str
    account: TargetAccountOut | None
    job_id: str
    status: str
    stage: str
    error_code: str
    job: TargetJobOut | None


class DistributionDetail(DistributionListItem):
    targets: list[DistributionTargetDetail]


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _task_id(task_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(task_id)
    except (ValueError, TypeError):
        raise AppError("not_found", "分发任务不存在", 404) from None


def _stage(job: PublishJob | None) -> str:
    if job is None:
        return "draft"
    return JOB_STAGE.get(job.status, "checks")


def _platform_label(platform: str) -> str:
    try:
        return spec_for(platform).label
    except KeyError:
        return platform


async def _targets_of(
    session: AsyncSession, task: DistributionTask, *, tenant_id: str
) -> list[DistributionTarget]:
    return (
        (
            await session.execute(
                select(DistributionTarget)
                .where(
                    DistributionTarget.task_id == task.id,
                    DistributionTarget.tenant_id == tenant_id,
                )
                .order_by(DistributionTarget.created_at, DistributionTarget.id)
            )
        )
        .scalars()
        .all()
    )


def _target_out(target: DistributionTarget) -> DistributionTargetOut:
    return DistributionTargetOut(
        platform=target.platform,
        account_id=str(target.account_id),
        job_id=str(target.job_id),
        status=target.status,
        error_code=target.error_code or "",
    )


def _task_kwargs(task: DistributionTask) -> dict:
    return {
        "id": str(task.id),
        "content_id": str(task.content_id),
        "content_version": task.content_version,
        "title": task.title or "",
        "status": task.status,
        "summary": dict(task.summary or {}),
        "created_by": str(task.created_by),
        "created_at": _utc(task.created_at),
    }


def _list_item(
    task: DistributionTask, targets: list[DistributionTarget]
) -> DistributionListItem:
    return DistributionListItem(
        **_task_kwargs(task),
        targets=[_target_out(target) for target in targets],
    )


async def _detail(
    session: AsyncSession, task: DistributionTask, *, tenant_id: str
) -> DistributionDetail:
    """进度矩阵：每目标补齐账号信息与 job 状态链（checks→draft→审批→published/bot_state）。"""
    targets = await _targets_of(session, task, tenant_id=tenant_id)
    jobs = {
        job.id: job
        for job in (
            await session.execute(
                select(PublishJob).where(
                    PublishJob.id.in_([target.job_id for target in targets]),
                    PublishJob.tenant_id == tenant_id,
                )
            )
        ).scalars()
    }
    accounts = {
        account.id: account
        for account in (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.id.in_([target.account_id for target in targets]),
                    PlatformAccount.tenant_id == tenant_id,
                )
            )
        ).scalars()
    }

    matrix: list[DistributionTargetDetail] = []
    for target in targets:
        job = jobs.get(target.job_id)
        account = accounts.get(target.account_id)
        matrix.append(
            DistributionTargetDetail(
                platform=target.platform,
                platform_label=_platform_label(target.platform),
                account_id=str(target.account_id),
                account=(
                    TargetAccountOut(id=str(account.id), name=account.name)
                    if account is not None
                    else None
                ),
                job_id=str(target.job_id),
                status=target.status,
                stage=_stage(job),
                error_code=target.error_code or "",
                job=(
                    TargetJobOut(
                        id=str(job.id),
                        status=job.status,
                        stage=_stage(job),
                        checks=dict(job.checks or {}),
                        bot_state=job.bot_state or "",
                        bot_screenshot=job.bot_screenshot or "",
                        error=job.error or "",
                        attempts=job.attempts,
                        scheduled_at=_utc(job.scheduled_at),
                        published_at=_utc(job.published_at),
                        external_id=job.external_id or "",
                        external_url=job.external_url or "",
                    )
                    if job is not None
                    else None
                ),
            )
        )
    return DistributionDetail(
        **_task_kwargs(task),
        targets=matrix,
    )


async def _owned_task(
    session: AsyncSession, task_id: str, user: User
) -> DistributionTask:
    try:
        return await get_distribution(
            session, _task_id(task_id), tenant_id=user.tenant_id
        )
    except DistributionNotFound:
        raise AppError("not_found", "分发任务不存在", 404) from None


@router.post("", response_model=DistributionDetail, status_code=201)
async def create_distribution_task(
    payload: DistributionCreateIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DistributionDetail:
    """创建分发任务：同内容+版本+目标集合幂等复用既有任务。"""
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

    task = await create_distribution(
        session,
        tenant_id=user.tenant_id,
        content=content,
        targets=[target.model_dump() for target in payload.targets],
        user=user,
    )
    # create_distribution 已提交事务，审计走 best-effort 通道
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="distribution.create",
        actor=user,
        resource_type="distribution_task",
        resource_id=str(task.id),
        detail={
            "content_id": str(task.content_id),
            "content_version": task.content_version,
            "targets": len(payload.targets),
        },
        request=request,
    )
    return await _detail(session, task, tenant_id=user.tenant_id)


@router.get("", response_model=DistributionList)
async def list_distributions(
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DistributionList:
    base = select(DistributionTask).where(DistributionTask.tenant_id == user.tenant_id)
    if status is not None:
        base = base.where(DistributionTask.status == status)
    total = (
        await session.execute(select(func.count()).select_from(base.subquery()))
    ).scalar_one()
    tasks = (
        (
            await session.execute(
                base.order_by(DistributionTask.created_at.desc(), DistributionTask.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    items = []
    for task in tasks:
        # 读取即刷新：从各目标 job 状态回写聚合，保证列表状态可信
        synced = await sync_distribution(session, task, tenant_id=user.tenant_id)
        items.append(_list_item(synced, await _targets_of(session, synced, tenant_id=user.tenant_id)))
    return DistributionList(items=items, total=total)


@router.get("/{task_id}", response_model=DistributionDetail)
async def get_distribution_detail(
    task_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DistributionDetail:
    task = await _owned_task(session, task_id, user)
    synced = await sync_distribution(session, task, tenant_id=user.tenant_id)
    return await _detail(session, synced, tenant_id=user.tenant_id)


@router.post("/{task_id}/cancel", response_model=DistributionDetail)
async def cancel_distribution_task(
    task_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> DistributionDetail:
    """整批取消：只取消未开跑目标，开跑任务走各自失败/取消路径。"""
    task = await _owned_task(session, task_id, user)
    cancelled = await cancel_distribution(
        session, task, tenant_id=user.tenant_id, actor=user.email
    )
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="distribution.cancel",
        actor=user,
        resource_type="distribution_task",
        resource_id=str(cancelled.id),
        detail={"status": cancelled.status, "summary": dict(cancelled.summary or {})},
        request=request,
    )
    return await _detail(session, cancelled, tenant_id=user.tenant_id)
