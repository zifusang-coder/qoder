"""分发域服务测试：多目标建任务、幂等复用、聚合状态、取消语义与双租户隔离。"""

import uuid

import pytest
from sqlalchemy import func, select

from app.config import DEFAULT_TENANT_ID
from app.errors import AppError
from app.models.distribution import DistributionTarget, DistributionTask
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishEvent, PublishJob
from app.models.settings import SystemSetting
from app.models.user import User
from app.services.distribution import (
    aggregate_status,
    cancel_distribution,
    create_distribution,
    sync_distribution,
)
from app.services.publish import apply_action, get_publish_daily_limit

TO_PUBLISHED = ("submit", "pass", "approve", "publish", "succeed")
TO_FAILED = ("submit", "pass", "approve", "publish", "fail")
TO_PRECHECK_FAILED = ("submit", "fail")


def _user(tenant_id=DEFAULT_TENANT_ID):
    return User(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        email="editor@local",
        password_hash="x",
        display_name="Editor",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )


async def _content(db_session, tenant_id=DEFAULT_TENANT_ID, *, kind="video", platform="douyin"):
    project = Project(tenant_id=tenant_id, title=f"分发-{uuid.uuid4().hex[:8]}")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=tenant_id,
        project_id=project.id,
        platform=platform,
        kind=kind,
        title="视频标题",
        current_version=1,
    )
    db_session.add(content)
    await db_session.flush()
    db_session.add(
        ContentVersion(
            tenant_id=tenant_id,
            content_id=content.id,
            version=1,
            title="视频标题",
            body="正文内容",
        )
    )
    await db_session.commit()
    return content


async def _account(db_session, tenant_id=DEFAULT_TENANT_ID, *, platform="douyin"):
    account = PlatformAccount(
        tenant_id=tenant_id,
        platform=platform,
        name=f"号-{uuid.uuid4().hex[:6]}",
        credential_enc="",
        status="active",
        meta={},
    )
    db_session.add(account)
    await db_session.commit()
    return account


async def _target_payloads(db_session, tenant_id=DEFAULT_TENANT_ID, platforms=("douyin", "kuaishou")):
    payloads = []
    for platform in platforms:
        account = await _account(db_session, tenant_id, platform=platform)
        payloads.append(
            {"platform": platform, "account_id": account.id, "mode": "draft"}
        )
    return payloads


async def _targets_of(db_session, task):
    return (
        (
            await db_session.execute(
                select(DistributionTarget).where(DistributionTarget.task_id == task.id)
            )
        )
        .scalars()
        .all()
    )


async def _job_count(db_session, content, tenant_id=DEFAULT_TENANT_ID):
    return (
        await db_session.execute(
            select(func.count())
            .select_from(PublishJob)
            .where(
                PublishJob.tenant_id == tenant_id,
                PublishJob.content_id == content.id,
            )
        )
    ).scalar_one()


async def _drive(db_session, job_id, actions, *, fields=None):
    for action in actions:
        await apply_action(
            db_session,
            job_id,
            action,
            tenant_id=DEFAULT_TENANT_ID,
            actor="tester",
            fields=fields or {},
        )


async def _task_with_two_targets(db_session):
    content = await _content(db_session)
    payloads = await _target_payloads(db_session, DEFAULT_TENANT_ID, ("douyin", "kuaishou"))
    task = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=payloads,
        user=_user(),
    )
    return task


# ---------- create_distribution ----------


async def test_create_distribution_creates_jobs_and_targets(db_session):
    content = await _content(db_session)
    payloads = await _target_payloads(
        db_session, DEFAULT_TENANT_ID, ("douyin", "kuaishou", "bilibili")
    )

    task = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=payloads,
        user=_user(),
    )

    assert task.tenant_id == DEFAULT_TENANT_ID
    assert task.content_id == content.id
    assert task.content_version == 1
    assert task.title == "视频标题"
    assert task.status == "draft"
    assert task.summary == {"draft": 3}
    assert task.created_by is not None

    targets = await _targets_of(db_session, task)
    assert len(targets) == 3
    assert {t.platform for t in targets} == {"douyin", "kuaishou", "bilibili"}
    assert all(t.status == "draft" for t in targets)
    assert all(t.error_code == "" for t in targets)

    # 分发的核心放宽：content.platform=douyin，但允许 kuaishou/bilibili 目标
    assert await _job_count(db_session, content) == 3
    jobs = (
        (
            await db_session.execute(
                select(PublishJob).where(PublishJob.content_id == content.id)
            )
        )
        .scalars()
        .all()
    )
    assert {job.platform for job in jobs} == {"douyin", "kuaishou", "bilibili"}
    assert all(job.status == "draft" for job in jobs)

    events = (
        await db_session.execute(
            select(PublishEvent).where(PublishEvent.action == "create")
        )
    ).scalars().all()
    assert len(events) == 3


async def test_create_distribution_idempotent_reuses_jobs(db_session):
    content = await _content(db_session)
    payloads = await _target_payloads(db_session, DEFAULT_TENANT_ID, ("douyin", "kuaishou"))

    first = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=payloads,
        user=_user(),
    )
    assert await _job_count(db_session, content) == 2

    second = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=[dict(item) for item in payloads],
        user=_user(),
    )

    assert second.id == first.id
    assert await _job_count(db_session, content) == 2
    assert len(await _targets_of(db_session, second)) == 2


async def test_create_distribution_reuses_existing_publish_job(db_session):
    content = await _content(db_session)
    account = await _account(db_session)
    key = f"{content.id}:1:douyin:{account.id}"
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        content_version=1,
        platform="douyin",
        account_id=account.id,
        status="draft",
        idempotency_key=key,
    )
    db_session.add(job)
    await db_session.commit()

    task = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=[{"platform": "douyin", "account_id": account.id}],
        user=_user(),
    )

    assert await _job_count(db_session, content) == 1
    targets = await _targets_of(db_session, task)
    assert len(targets) == 1
    assert targets[0].job_id == job.id


async def test_create_distribution_rejects_kind_mismatch(db_session):
    content = await _content(db_session, kind="video")
    account = await _account(db_session, platform="zhihu")

    with pytest.raises(AppError) as excinfo:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[{"platform": "zhihu", "account_id": account.id}],
            user=_user(),
        )
    assert excinfo.value.code == "platform_content_mismatch"


async def test_create_distribution_rejects_account_platform_mismatch(db_session):
    content = await _content(db_session)
    account = await _account(db_session, platform="douyin")

    with pytest.raises(AppError) as excinfo:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[{"platform": "kuaishou", "account_id": account.id}],
            user=_user(),
        )
    assert excinfo.value.code == "account_platform_mismatch"


async def test_create_distribution_rejects_inactive_account(db_session):
    content = await _content(db_session)
    account = await _account(db_session, platform="douyin")
    account.status = "disabled"
    await db_session.commit()

    with pytest.raises(AppError) as excinfo:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[{"platform": "douyin", "account_id": account.id}],
            user=_user(),
        )
    assert excinfo.value.code == "account_inactive"


async def test_create_distribution_rejects_missing_version(db_session):
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="空内容")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform="douyin",
        kind="video",
        title="空",
        current_version=1,
    )
    db_session.add(content)
    await db_session.commit()

    with pytest.raises(AppError) as excinfo:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[{"platform": "douyin", "account_id": uuid.uuid4()}],
            user=_user(),
        )
    assert excinfo.value.code == "empty_content"


async def test_create_distribution_rejects_unknown_platform(db_session):
    content = await _content(db_session)

    with pytest.raises(AppError) as excinfo:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[{"platform": "nope", "account_id": uuid.uuid4()}],
            user=_user(),
        )
    assert excinfo.value.code == "unknown_platform"


async def test_create_distribution_rejects_empty_and_duplicate_targets(db_session):
    content = await _content(db_session)

    with pytest.raises(AppError) as empty:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=[],
            user=_user(),
        )
    assert empty.value.code == "invalid_targets"

    payloads = await _target_payloads(db_session, DEFAULT_TENANT_ID, ("douyin",))
    duplicate = [dict(payloads[0]), dict(payloads[0])]
    with pytest.raises(AppError) as dup:
        await create_distribution(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            content=content,
            targets=duplicate,
            user=_user(),
        )
    assert dup.value.code == "duplicate_targets"


# ---------- aggregate_status ----------


@pytest.mark.parametrize(
    "statuses,expected",
    [
        ((), "draft"),
        (("draft",), "draft"),
        (("draft", "draft"), "draft"),
        (("running",), "running"),
        (("draft", "running"), "running"),
        (("published", "draft"), "running"),
        (("published", "published"), "succeeded"),
        (("failed", "published"), "partial"),
        (("failed", "failed"), "failed"),
        (("cancelled", "cancelled"), "cancelled"),
        (("cancelled", "draft"), "running"),
        (("precheck_failed", "draft"), "partial"),
        (("precheck_failed", "precheck_failed"), "failed"),
    ],
)
def test_aggregate_status(statuses, expected):
    assert aggregate_status(statuses) == expected


# ---------- sync_distribution ----------


async def test_sync_all_draft_keeps_draft(db_session):
    task = await _task_with_two_targets(db_session)

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "draft"
    assert synced.summary == {"draft": 2}
    assert all(t.status == "draft" for t in await _targets_of(db_session, task))


async def test_sync_any_started_marks_running(db_session):
    task = await _task_with_two_targets(db_session)
    targets = await _targets_of(db_session, task)
    await _drive(db_session, targets[0].job_id, ("submit",))

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    statuses = {t.platform: t.status for t in await _targets_of(db_session, task)}
    assert statuses == {"douyin": "running", "kuaishou": "draft"}
    assert synced.status == "running"
    assert synced.summary == {"running": 1, "draft": 1}


async def test_sync_all_published_succeeded(db_session):
    task = await _task_with_two_targets(db_session)
    for target in await _targets_of(db_session, task):
        await _drive(db_session, target.job_id, TO_PUBLISHED)

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "succeeded"
    assert synced.summary == {"published": 2}
    assert all(
        t.status == "published" for t in await _targets_of(db_session, task)
    )


async def test_sync_one_failed_marks_partial_with_error_code(db_session):
    task = await _task_with_two_targets(db_session)
    targets = await _targets_of(db_session, task)
    await _drive(db_session, targets[0].job_id, TO_PUBLISHED)
    await _drive(
        db_session,
        targets[1].job_id,
        TO_FAILED,
        fields={"error": "e" * 80},
    )

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "partial"
    assert synced.summary == {"published": 1, "failed": 1}
    after = await _targets_of(db_session, task)
    by_platform = {t.platform: t for t in after}
    assert by_platform["douyin"].status == "published"
    assert by_platform["douyin"].error_code == ""
    assert by_platform["kuaishou"].status == "failed"
    # error_code 截断到列宽 64
    assert by_platform["kuaishou"].error_code == "e" * 64


async def test_sync_all_failed_marks_failed(db_session):
    task = await _task_with_two_targets(db_session)
    for target in await _targets_of(db_session, task):
        await _drive(db_session, target.job_id, TO_FAILED)

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "failed"
    assert synced.summary == {"failed": 2}


async def test_sync_all_cancelled_marks_cancelled(db_session):
    task = await _task_with_two_targets(db_session)
    for target in await _targets_of(db_session, task):
        await _drive(db_session, target.job_id, ("cancel",))

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "cancelled"
    assert synced.summary == {"cancelled": 2}


async def test_sync_precheck_failed_target_and_clears_error_code(db_session):
    task = await _task_with_two_targets(db_session)
    targets = await _targets_of(db_session, task)
    await _drive(
        db_session,
        targets[0].job_id,
        TO_PRECHECK_FAILED,
        fields={"error": "检查未通过"},
    )
    await _drive(db_session, targets[1].job_id, TO_PUBLISHED)

    synced = await sync_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID
    )

    assert synced.status == "partial"
    after = {t.platform: t for t in await _targets_of(db_session, task)}
    assert after["douyin"].status == "precheck_failed"
    assert after["douyin"].error_code == "检查未通过"


# ---------- cancel_distribution ----------


async def test_cancel_distribution_only_cancels_unstarted(db_session):
    content = await _content(db_session)
    payloads = await _target_payloads(
        db_session, DEFAULT_TENANT_ID, ("douyin", "kuaishou", "bilibili")
    )
    task = await create_distribution(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        content=content,
        targets=payloads,
        user=_user(),
    )
    targets = {t.platform: t for t in await _targets_of(db_session, task)}
    # douyin 已开跑（approved）；kuaishou 检查失败；bilibili 仍是草稿
    await _drive(db_session, targets["douyin"].job_id, ("submit", "pass", "approve"))
    await _drive(
        db_session, targets["kuaishou"].job_id, TO_PRECHECK_FAILED
    )

    cancelled = await cancel_distribution(
        db_session, task, tenant_id=DEFAULT_TENANT_ID, actor="tester"
    )

    jobs = {
        job.platform: job
        for job in (
            (
                await db_session.execute(
                    select(PublishJob).where(PublishJob.content_id == content.id)
                )
            )
            .scalars()
            .all()
        )
    }
    assert jobs["douyin"].status == "approved"
    assert jobs["kuaishou"].status == "cancelled"
    assert jobs["bilibili"].status == "cancelled"

    after = {t.platform: t for t in await _targets_of(db_session, task)}
    assert after["douyin"].status == "running"
    assert after["kuaishou"].status == "cancelled"
    assert after["bilibili"].status == "cancelled"
    assert cancelled.status == "running"
    assert cancelled.summary == {"running": 1, "cancelled": 2}


# ---------- 双租户隔离 ----------


async def test_distribution_tenant_isolation(db_session, tenant_factory):
    tenant_a = await tenant_factory()
    tenant_b = await tenant_factory()

    content_a = await _content(db_session, tenant_a.id)
    payloads_a = await _target_payloads(
        db_session, tenant_a.id, ("douyin", "kuaishou")
    )
    task_a = await create_distribution(
        db_session,
        tenant_id=tenant_a.id,
        content=content_a,
        targets=payloads_a,
        user=_user(tenant_a.id),
    )

    content_b = await _content(db_session, tenant_b.id)
    payloads_b = await _target_payloads(
        db_session, tenant_b.id, ("douyin", "kuaishou")
    )
    task_b = await create_distribution(
        db_session,
        tenant_id=tenant_b.id,
        content=content_b,
        targets=payloads_b,
        user=_user(tenant_b.id),
    )

    tasks_a = (
        (
            await db_session.execute(
                select(DistributionTask).where(
                    DistributionTask.tenant_id == tenant_a.id
                )
            )
        )
        .scalars()
        .all()
    )
    tasks_b = (
        (
            await db_session.execute(
                select(DistributionTask).where(
                    DistributionTask.tenant_id == tenant_b.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert [t.id for t in tasks_a] == [task_a.id]
    assert [t.id for t in tasks_b] == [task_b.id]
    assert await _job_count(db_session, content_a, tenant_a.id) == 2
    assert await _job_count(db_session, content_b, tenant_b.id) == 2
    # 租户间不共享 job 行
    jobs_a = {
        job.id
        for job in (
            (
                await db_session.execute(
                    select(PublishJob).where(PublishJob.tenant_id == tenant_a.id)
                )
            )
            .scalars()
            .all()
        )
    }
    jobs_b = {
        job.id
        for job in (
            (
                await db_session.execute(
                    select(PublishJob).where(PublishJob.tenant_id == tenant_b.id)
                )
            )
            .scalars()
            .all()
        )
    }
    assert jobs_a and jobs_b and jobs_a.isdisjoint(jobs_b)

    # A 租户取消不影响 B 租户的任务状态
    await cancel_distribution(
        db_session, task_a, tenant_id=tenant_a.id, actor="tester"
    )
    assert task_a.status == "cancelled"
    assert task_b.status == "draft"


# ---------- publish_daily_limit 设置 ----------


async def test_daily_limit_defaults_to_five(db_session, tenant_factory):
    tenant = await tenant_factory()

    assert await get_publish_daily_limit(db_session, tenant.id) == 5


async def test_daily_limit_reads_tenant_setting(db_session, tenant_factory):
    tenant_a = await tenant_factory()
    tenant_b = await tenant_factory()
    db_session.add(
        SystemSetting(
            tenant_id=tenant_a.id, key="publish_daily_limit", value="2"
        )
    )
    await db_session.commit()

    assert await get_publish_daily_limit(db_session, tenant_a.id) == 2
    assert await get_publish_daily_limit(db_session, tenant_b.id) == 5


async def test_daily_limit_invalid_value_falls_back(db_session, tenant_factory):
    tenant = await tenant_factory()
    db_session.add(
        SystemSetting(
            tenant_id=tenant.id, key="publish_daily_limit", value="abc"
        )
    )
    await db_session.commit()

    assert await get_publish_daily_limit(db_session, tenant.id) == 5
