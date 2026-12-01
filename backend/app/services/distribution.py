"""多平台分发服务：一份内容版本编排到 N 个平台账号并聚合进度。"""

import logging
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models.distribution import DistributionTarget, DistributionTask
from app.models.project import Content, ContentVersion
from app.models.publish import PlatformAccount, PublishEvent, PublishJob
from app.models.user import User
from app.publish.registry import content_kind_label, spec_for
from app.publish.state import InvalidTransition
from app.services.publish import apply_action

logger = logging.getLogger(__name__)

# 目标状态词表：镜像 job 生命周期所需的最小集合
TARGET_DRAFT = "draft"
TARGET_PRECHECK_FAILED = "precheck_failed"
TARGET_RUNNING = "running"
TARGET_PUBLISHED = "published"
TARGET_FAILED = "failed"
TARGET_CANCELLED = "cancelled"

# 任务级聚合状态
TASK_DRAFT = "draft"
TASK_RUNNING = "running"
TASK_SUCCEEDED = "succeeded"
TASK_PARTIAL = "partial"
TASK_FAILED = "failed"
TASK_CANCELLED = "cancelled"

# summary 的键顺序稳定，便于前端展示与断言
TARGET_STATUS_ORDER = (
    TARGET_PUBLISHED,
    TARGET_FAILED,
    TARGET_RUNNING,
    TARGET_PRECHECK_FAILED,
    TARGET_CANCELLED,
    TARGET_DRAFT,
)

# job 状态 → 目标状态；exported 视作完成（手动导出通道的终态）
JOB_TARGET_STATUS: dict[str, str] = {
    "draft": TARGET_DRAFT,
    "prechecking": TARGET_RUNNING,
    "precheck_failed": TARGET_PRECHECK_FAILED,
    "awaiting_review": TARGET_RUNNING,
    "approved": TARGET_RUNNING,
    "publishing": TARGET_RUNNING,
    "published": TARGET_PUBLISHED,
    "publish_failed": TARGET_FAILED,
    "exporting": TARGET_RUNNING,
    "exported": TARGET_PUBLISHED,
    "export_failed": TARGET_FAILED,
    "cancelled": TARGET_CANCELLED,
}

# 未开跑的目标允许整批取消；开跑后的 job 只能走各自的失败/取消路径
CANCELLABLE_TARGET_STATUSES = {TARGET_DRAFT, TARGET_PRECHECK_FAILED}
CANCELLABLE_JOB_STATUSES = {"draft", "precheck_failed"}
FAILED_TARGET_STATUSES = {TARGET_FAILED, TARGET_PRECHECK_FAILED}
ALLOWED_MODES = {"draft", "confirm"}


class DistributionNotFound(LookupError):
    pass


def aggregate_status(statuses: Iterable[str]) -> str:
    """按目标状态集合推导任务聚合状态（规则见批次4计划 Task 6 裁决）。"""
    values = list(statuses)
    if not values:
        return TASK_DRAFT
    # precheck_failed 视作失败态：否则全部检查未通过的任务会永远停在 running
    if all(status in FAILED_TARGET_STATUSES for status in values):
        return TASK_FAILED
    if any(status in FAILED_TARGET_STATUSES for status in values):
        return TASK_PARTIAL
    if all(status == TARGET_PUBLISHED for status in values):
        return TASK_SUCCEEDED
    if all(status == TARGET_CANCELLED for status in values):
        return TASK_CANCELLED
    if any(status != TARGET_DRAFT for status in values):
        return TASK_RUNNING
    return TASK_DRAFT


def _status_counts(statuses: Iterable[str]) -> dict[str, int]:
    values = list(statuses)
    return {
        status: values.count(status)
        for status in TARGET_STATUS_ORDER
        if values.count(status)
    }


def _normalize_targets(targets) -> list[dict]:
    if not isinstance(targets, (list, tuple)) or not targets:
        raise AppError("invalid_targets", "分发目标不能为空", 422)
    seen: set[tuple[str, str]] = set()
    normalized = []
    for item in targets:
        if not isinstance(item, dict):
            raise AppError("invalid_targets", "分发目标格式不正确", 422)
        platform = item.get("platform")
        account_id = item.get("account_id")
        mode = item.get("mode", "draft")
        if not isinstance(platform, str) or not platform:
            raise AppError("invalid_targets", "分发目标必须包含 platform", 422)
        if account_id is None:
            raise AppError("invalid_targets", "分发目标必须包含 account_id", 422)
        if not isinstance(mode, str) or mode not in ALLOWED_MODES:
            raise AppError("invalid_mode", "mode 仅支持 draft 或 confirm", 422)
        if isinstance(account_id, str):
            try:
                account_id = uuid.UUID(account_id)
            except ValueError:
                raise AppError("invalid_targets", "account_id 格式不正确", 422) from None
        if not isinstance(account_id, uuid.UUID):
            raise AppError("invalid_targets", "account_id 格式不正确", 422)
        key = (platform, str(account_id))
        if key in seen:
            raise AppError("duplicate_targets", "分发目标重复", 422)
        seen.add(key)
        normalized.append({"platform": platform, "account_id": account_id, "mode": mode})
    return normalized


async def _find_matching_task(
    session: AsyncSession,
    tenant_id: str,
    content: Content,
    target_keys: set[tuple[str, str]],
) -> DistributionTask | None:
    tasks = (
        await session.execute(
            select(DistributionTask)
            .where(
                DistributionTask.tenant_id == tenant_id,
                DistributionTask.content_id == content.id,
                DistributionTask.content_version == content.current_version,
            )
            .order_by(DistributionTask.created_at.desc(), DistributionTask.id.desc())
        )
    ).scalars().all()
    for task in tasks:
        rows = (
            await session.execute(
                select(DistributionTarget.platform, DistributionTarget.account_id).where(
                    DistributionTarget.task_id == task.id
                )
            )
        ).all()
        keys = {(platform, str(account_id)) for platform, account_id in rows}
        if keys == target_keys:
            return task
    return None


async def create_distribution(
    session: AsyncSession,
    *,
    tenant_id: str,
    content: Content,
    targets: list[dict],
    user: User,
) -> DistributionTask:
    """按目标平台校验后复用/创建 publish job，并聚合成分发任务。

    与 create_job 的差异：不要求 content.platform 与目标平台相等，
    只要求 content.kind ∈ spec.content_capabilities（多平台分发即为此）。
    """
    normalized = _normalize_targets(targets)

    if content.current_version < 1:
        raise AppError("empty_content", "内容还没有可发布的版本", 409)
    version = (
        await session.execute(
            select(ContentVersion).where(
                ContentVersion.content_id == content.id,
                ContentVersion.version == content.current_version,
                ContentVersion.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if version is None or not version.body.strip():
        raise AppError("empty_content", "当前版本正文为空，无法发布", 409)

    job_for: dict[tuple[str, str], PublishJob] = {}
    for item in normalized:
        platform = item["platform"]
        account_id = item["account_id"]
        try:
            spec = spec_for(platform)
        except KeyError:
            raise AppError("unknown_platform", "未知平台，暂不支持分发", 422) from None
        if content.kind not in spec.content_capabilities:
            raise AppError(
                "platform_content_mismatch",
                f"{spec.label}不支持{content_kind_label(content.kind)}内容",
                409,
            )
        account = (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.id == account_id,
                    PlatformAccount.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if account is None:
            raise AppError("not_found", "账号不存在", 404)
        if account.platform != platform:
            raise AppError("account_platform_mismatch", "账号平台与发布平台不一致", 409)
        if account.status != "active":
            raise AppError("account_inactive", "账号已停用", 409)

        idempotency_key = (
            f"{content.id}:{content.current_version}:{platform}:{account.id}"
        )
        existing_job = (
            await session.execute(
                select(PublishJob).where(
                    PublishJob.tenant_id == tenant_id,
                    PublishJob.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing_job is not None:
            job_for[(platform, str(account.id))] = existing_job
            continue
        job = PublishJob(
            tenant_id=tenant_id,
            content_id=content.id,
            content_version=content.current_version,
            platform=platform,
            account_id=account.id,
            status="draft",
            idempotency_key=idempotency_key,
        )
        session.add(job)
        await session.flush()
        session.add(
            PublishEvent(
                tenant_id=tenant_id,
                job_id=job.id,
                from_status="created",
                to_status="draft",
                action="create",
                actor=user.email,
            )
        )
        job_for[(platform, str(account.id))] = job

    target_keys = {(item["platform"], str(item["account_id"])) for item in normalized}
    existing_task = await _find_matching_task(session, tenant_id, content, target_keys)
    if existing_task is not None:
        # 幂等重放：同内容+版本+目标集合命中既有任务，不重复建任务也不重复建 job
        return existing_task

    task = DistributionTask(
        tenant_id=tenant_id,
        content_id=content.id,
        content_version=content.current_version,
        title=(version.title or content.title or "")[:200],
        status=TASK_DRAFT,
        created_by=user.id,
        summary={},
    )
    session.add(task)
    await session.flush()
    target_statuses = []
    for item in normalized:
        job = job_for[(item["platform"], str(item["account_id"]))]
        session.add(
            DistributionTarget(
                tenant_id=tenant_id,
                task_id=task.id,
                platform=item["platform"],
                account_id=item["account_id"],
                job_id=job.id,
                status=TARGET_DRAFT,
                error_code="",
            )
        )
        target_statuses.append(TARGET_DRAFT)
    task.status = aggregate_status(target_statuses)
    task.summary = _status_counts(target_statuses)
    try:
        await session.commit()
    except IntegrityError:
        # 并发重复创建触发唯一约束时按幂等语义重放（create_job 同款兜底）
        await session.rollback()
        retry = await _find_matching_task(session, tenant_id, content, target_keys)
        if retry is not None:
            return retry
        raise AppError("distribution_conflict", "分发任务创建冲突，请重试", 409) from None
    await session.refresh(task)
    return task


async def get_distribution(
    session: AsyncSession, task_id: uuid.UUID, *, tenant_id: str
) -> DistributionTask:
    task = (
        await session.execute(
            select(DistributionTask).where(
                DistributionTask.id == task_id,
                DistributionTask.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if task is None:
        raise DistributionNotFound("分发任务不存在")
    return task


async def sync_distribution(
    session: AsyncSession, task: DistributionTask, *, tenant_id: str
) -> DistributionTask:
    """从各目标 job 的当前状态回写 target 状态与任务聚合。"""
    if task.tenant_id != tenant_id:
        raise DistributionNotFound("分发任务不存在")
    targets = (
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
    statuses = []
    for target in targets:
        job = jobs.get(target.job_id)
        if job is None:
            # job 行意外缺失时保留现状，聚合按既有目标状态
            statuses.append(target.status)
            continue
        target.status = JOB_TARGET_STATUS.get(job.status, TARGET_RUNNING)
        if target.status in FAILED_TARGET_STATUSES and job.error:
            # error_code 截断到列宽 64
            target.error_code = str(job.error)[:64]
        else:
            target.error_code = ""
        statuses.append(target.status)
    task.status = aggregate_status(statuses)
    task.summary = _status_counts(statuses)
    await session.commit()
    await session.refresh(task)
    return task


async def cancel_distribution(
    session: AsyncSession, task: DistributionTask, *, tenant_id: str, actor: str
) -> DistributionTask:
    """整批取消：只取消未开跑（draft/precheck_failed）的目标，其余不动。"""
    if task.tenant_id != tenant_id:
        raise DistributionNotFound("分发任务不存在")
    targets = (
        (
            await session.execute(
                select(DistributionTarget).where(
                    DistributionTarget.task_id == task.id,
                    DistributionTarget.tenant_id == tenant_id,
                )
            )
        )
        .scalars()
        .all()
    )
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
    for target in targets:
        if target.status not in CANCELLABLE_TARGET_STATUSES:
            continue
        job = jobs.get(target.job_id)
        # 目标状态快照可能落后于 job；以 job 实际状态为准，避免误取消已开跑的任务
        if job is None or job.status not in CANCELLABLE_JOB_STATUSES:
            continue
        try:
            await apply_action(
                session,
                target.job_id,
                "cancel",
                tenant_id=tenant_id,
                actor=actor,
                note="分发整批取消",
            )
        except InvalidTransition:
            await session.rollback()
            logger.warning("分发取消跳过目标 job=%s", target.job_id)
    return await sync_distribution(session, task, tenant_id=tenant_id)
