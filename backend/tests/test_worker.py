import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
import respx
from httpx import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401  # 先注册全部模型，create_all 才能建全表
from app.config import DEFAULT_TENANT_ID, get_settings
from app.errors import AppError
from app.models.audit import AuditLog
from app.models.base import Base
from app.models.media import MediaJob
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishEvent, PublishJob
from app.models.tenant import Tenant
from app.models.wechat import WechatArticle
from app.publish.base import PublishError, PublishResult
from app.publish.state import InvalidTransition
from app.security import encrypt_secret
from app.services.media import run_media_job
from app.services.publish import MAX_PUBLISH_ATTEMPTS, execute_job
from app.services.wechat_comments import LIST_URL
from app.services.wechat_metrics import TOKEN_URL
from app.skills.registry import get_registry
from app.storage import LocalStorage, get_storage
from app.worker import (
    MAX_BATCH_SIZE,
    STALE_PUBLISH_MESSAGE,
    WorkerSettings,
    archive_audit_logs,
    backup_freshness_check,
    fire_due_workflow_schedules,
    list_due_jobs,
    process_media_job,
    publish_due_jobs,
    reconcile_agent_runs,
    reconcile_stale_publishing,
    reconcile_workflow_runs,
    refresh_metrics_job,
    refresh_trends_job,
    run_agent_job,
    run_workflow_job,
    sync_wechat_comments_job,
)

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"
MISSING_ACCOUNT_MESSAGE = "请先选择并授权发布账号"
CONTENT_CHANGED_MESSAGE = "内容已更新，请基于最新版本重新创建发布任务"


@pytest_asyncio.fixture
async def worker_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                Tenant(
                    id=DEFAULT_TENANT_ID,
                    name="默认租户",
                    slug="default",
                    status="active",
                ),
                Tenant(
                    id=OTHER_TENANT,
                    name="其他租户",
                    slug="other",
                    status="active",
                ),
            ]
        )
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def _seed_content(
    session,
    *,
    tenant_id=DEFAULT_TENANT_ID,
    platform="wechat",
    kind="article",
    title="定时内容",
    body="正文",
):
    project = Project(tenant_id=tenant_id, title=f"项目-{uuid.uuid4().hex[:8]}")
    session.add(project)
    await session.flush()
    content = Content(
        tenant_id=tenant_id,
        project_id=project.id,
        platform=platform,
        kind=kind,
        title=title,
        current_version=1,
    )
    session.add(content)
    await session.flush()
    session.add(
        ContentVersion(
            tenant_id=tenant_id,
            content_id=content.id,
            version=1,
            title=title,
            body=body,
        )
    )
    await session.commit()
    return content


async def _seed_account(
    session,
    *,
    tenant_id=DEFAULT_TENANT_ID,
    platform="wechat",
    status="active",
):
    account = PlatformAccount(
        tenant_id=tenant_id,
        platform=platform,
        name=f"账号-{uuid.uuid4().hex[:8]}",
        status=status,
    )
    session.add(account)
    await session.commit()
    return account


def _job(
    content,
    *,
    key,
    status,
    scheduled_at,
    tenant_id=None,
    content_version=1,
    **extra,
):
    return PublishJob(
        tenant_id=tenant_id or content.tenant_id,
        content_id=content.id,
        content_version=content_version,
        platform=content.platform,
        status=status,
        idempotency_key=key,
        scheduled_at=scheduled_at,
        **extra,
    )


async def _job_state(factory, job_id):
    """用全新会话读取已提交状态，避免共享会话掩盖事务边界。"""
    async with factory() as session:
        job = (
            await session.execute(select(PublishJob).where(PublishJob.id == job_id))
        ).scalar_one()
        events = (
            await session.execute(
                select(PublishEvent).where(PublishEvent.job_id == job_id)
            )
        ).scalars().all()
        return {
            "status": job.status,
            "attempts": job.attempts,
            "error": job.error,
            "tenant_id": job.tenant_id,
            "external_id": job.external_id,
            "events": [
                (
                    event.action,
                    event.from_status,
                    event.to_status,
                    event.actor,
                    event.tenant_id,
                )
                for event in events
            ],
        }


async def test_list_due_jobs_only_auto_publish_pairs_and_due(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        wechat = await _seed_content(session, platform="wechat")
        douyin = await _seed_content(
            session, platform="douyin", kind="video", title="抖音视频"
        )
        toutiao_video = await _seed_content(
            session, platform="toutiao", kind="video", title="头条视频"
        )
        toutiao_article = await _seed_content(
            session, platform="toutiao", kind="article", title="头条图文"
        )
        xiaohongshu = await _seed_content(
            session, platform="xiaohongshu", kind="note", title="小红书"
        )
        kuaishou_note = await _seed_content(
            session, platform="kuaishou", kind="note", title="快手笔记"
        )
        baijiahao = await _seed_content(
            session, platform="baijiahao", kind="article", title="百家号"
        )
        bilibili = await _seed_content(
            session, platform="bilibili", kind="video", title="B站"
        )
        session.add_all(
            [
                _job(
                    wechat,
                    key="wechat-due",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=1),
                ),
                _job(
                    douyin,
                    key="douyin-due",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=2),
                ),
                _job(
                    toutiao_video,
                    key="toutiao-video-due",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=3),
                ),
                _job(
                    toutiao_article,
                    key="toutiao-article-pending",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=4),
                ),
                _job(
                    xiaohongshu,
                    key="xiaohongshu-due",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=5),
                ),
                _job(
                    kuaishou_note,
                    key="kuaishou-note-manual",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=5, seconds=30),
                ),
                _job(
                    baijiahao,
                    key="baijiahao-pending",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=6),
                ),
                _job(
                    bilibili,
                    key="bilibili-due",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=7),
                ),
                _job(
                    wechat,
                    key="wechat-future",
                    status="approved",
                    scheduled_at=now + timedelta(hours=1),
                ),
                _job(
                    wechat,
                    key="wechat-draft",
                    status="draft",
                    scheduled_at=now - timedelta(minutes=8),
                ),
                _job(
                    wechat,
                    key="wechat-no-schedule",
                    status="approved",
                    scheduled_at=None,
                ),
            ]
        )
        await session.commit()

        due = await list_due_jobs(session, now)

    # 只有「平台 + 内容类型」可自动发布的任务进入扫描，按 scheduled_at 升序；
    # 小红书笔记与 B站视频已切换为浏览器机器人自动发布
    assert [job.idempotency_key for job in due] == [
        "bilibili-due",
        "xiaohongshu-due",
        "toutiao-video-due",
        "douyin-due",
        "wechat-due",
    ]


async def test_list_due_jobs_respects_batch_limit(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        session.add_all(
            [
                _job(
                    content,
                    key=f"limit-{index}",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=index + 1),
                )
                for index in range(MAX_BATCH_SIZE + 3)
            ]
        )
        await session.commit()

        due = await list_due_jobs(session, now)

    assert len(due) == MAX_BATCH_SIZE
    # 按 scheduled_at 升序只取最早的 10 个（limit-12 最早）
    assert [job.idempotency_key for job in due] == [
        f"limit-{index}" for index in range(MAX_BATCH_SIZE + 2, 2, -1)
    ]


@pytest.mark.parametrize(
    ("job_count", "expect_truncated"),
    [(MAX_BATCH_SIZE, False), (MAX_BATCH_SIZE + 1, True)],
)
async def test_publish_due_jobs_batch_truncation(
    worker_factory, caplog, job_count, expect_truncated
):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        jobs = [
            _job(
                content,
                key=f"batch-{index}",
                status="approved",
                scheduled_at=now - timedelta(minutes=index + 1),
                account_id=account.id,
            )
            for index in range(job_count)
        ]
        session.add_all(jobs)
        await session.commit()
        job_ids = [job.id for job in jobs]

    adapter = FakeAdapter()
    with caplog.at_level(logging.WARNING, logger="app.worker"):
        executed = await publish_due_jobs(
            session_factory=worker_factory,
            adapter_resolver=lambda _platform: adapter,
            now=now,
        )

    expected = min(job_count, MAX_BATCH_SIZE)
    assert executed == expected
    assert adapter.calls == expected

    truncation_warnings = [
        record for record in caplog.records if "单批上限" in record.getMessage()
    ]
    assert bool(truncation_warnings) is expect_truncated

    states = [await _job_state(worker_factory, job_id) for job_id in job_ids]
    assert [state["status"] for state in states].count("published") == expected
    if expect_truncated:
        # index 0 的 scheduled_at 最晚，属于第 11 个任务，留到下一次扫描
        assert states[0]["status"] == "approved"
        assert states[0]["events"] == []


async def test_reconcile_stale_publishing_only_stale(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        stale = _job(
            content,
            key="stale",
            status="publishing",
            scheduled_at=now - timedelta(minutes=5),
            attempts=2,
            error="发布请求已提交，等待平台确认",
            updated_at=now - timedelta(seconds=1000),
        )
        fresh = _job(
            content,
            key="fresh",
            status="publishing",
            scheduled_at=now - timedelta(minutes=4),
            updated_at=now,
        )
        published = _job(
            content,
            key="published",
            status="published",
            scheduled_at=now - timedelta(minutes=3),
            updated_at=now - timedelta(seconds=1000),
        )
        session.add_all([stale, fresh, published])
        await session.commit()
        stale_id, fresh_id, published_id = stale.id, fresh.id, published.id

        assert await reconcile_stale_publishing(session, now) == 1

    stale_state = await _job_state(worker_factory, stale_id)
    assert stale_state["status"] == "publish_failed"
    assert stale_state["error"] == STALE_PUBLISH_MESSAGE
    assert stale_state["attempts"] == 2
    assert stale_state["events"] == [
        ("fail", "publishing", "publish_failed", "scheduler", DEFAULT_TENANT_ID)
    ]

    assert (await _job_state(worker_factory, fresh_id))["status"] == "publishing"
    assert (await _job_state(worker_factory, published_id))["status"] == "published"


async def test_reconcile_stale_publishing_skips_concurrent_transition(
    worker_factory, monkeypatch, caplog
):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        stale = _job(
            content,
            key="raced",
            status="publishing",
            scheduled_at=now - timedelta(minutes=5),
            updated_at=now - timedelta(seconds=1000),
        )
        session.add(stale)
        await session.commit()
        stale_id = stale.id

    async def already_published(*_args, **_kwargs):
        # 模拟 SELECT 之后另一执行者已把任务推进到 published
        raise InvalidTransition("状态 published 不允许动作 fail")

    monkeypatch.setattr("app.worker.apply_action", already_published)
    with caplog.at_level(logging.ERROR, logger="app.worker"):
        async with worker_factory() as session:
            assert await reconcile_stale_publishing(session, now) == 0

    # 竞态属于正常路径，不应记录异常堆栈
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == []

    state = await _job_state(worker_factory, stale_id)
    assert state["status"] == "publishing"
    assert state["events"] == []


async def test_publish_due_jobs_reconciles_stale_before_scan(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        stale = _job(
            content,
            key="stale-in-scan",
            status="publishing",
            scheduled_at=now - timedelta(minutes=5),
            attempts=2,
            error="发布请求已提交，等待平台确认",
            updated_at=now - timedelta(seconds=1000),
        )
        due = _job(
            content,
            key="due-in-scan",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            account_id=account.id,
        )
        session.add_all([stale, due])
        await session.commit()
        stale_id, due_id = stale.id, due.id

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 1
    assert adapter.calls == 1

    stale_state = await _job_state(worker_factory, stale_id)
    assert stale_state["status"] == "publish_failed"
    assert stale_state["attempts"] == 2
    assert stale_state["error"] == STALE_PUBLISH_MESSAGE
    assert stale_state["events"] == [
        ("fail", "publishing", "publish_failed", "scheduler", DEFAULT_TENANT_ID)
    ]

    due_state = await _job_state(worker_factory, due_id)
    assert due_state["status"] == "published"


class _FakeStorage:
    def read_bytes(self, project_id, relpath):
        raise AssertionError("测试适配器不应读取媒体文件")


class FakeAdapter:
    platform = "wechat"
    capability = "auto"
    calls = 0

    async def publish(self, *, account, content, storage):
        self.calls += 1
        return PublishResult(external_id="draft-42")


async def test_publish_due_jobs_executes_once(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session, body="定时发布正文。" * 50)
        account = await _seed_account(session)
        job = _job(
            content,
            key="happy",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            account_id=account.id,
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )
    assert executed == 1

    state = await _job_state(worker_factory, job_id)
    assert state["status"] == "published"
    assert state["external_id"] == "draft-42"
    assert state["attempts"] == 1

    again = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=datetime.now(UTC),
    )
    assert again == 0
    assert adapter.calls == 1

    assert state["events"] == [
        ("publish", "approved", "publishing", "scheduler", DEFAULT_TENANT_ID),
        ("succeed", "publishing", "published", "scheduler", DEFAULT_TENANT_ID),
    ]

    async with worker_factory() as session:
        audits = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "publish.auto_execute"
                )
            )
        ).scalars().all()
    assert len(audits) == 1
    assert audits[0].actor_email == "scheduler"
    assert audits[0].tenant_id == DEFAULT_TENANT_ID
    assert audits[0].resource_id == str(job_id)


@pytest.mark.parametrize("offset", [timedelta(hours=1), None])
async def test_publish_due_jobs_rechecks_schedule_after_selection(
    worker_factory, monkeypatch, offset
):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        job = _job(
            content,
            key="rescheduled",
            status="approved",
            scheduled_at=None if offset is None else now + offset,
            account_id=account.id,
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    async def stale_selection(session, current, *, limit=MAX_BATCH_SIZE):
        return [
            (
                await session.execute(
                    select(PublishJob).where(PublishJob.id == job_id)
                )
            ).scalar_one()
        ]

    monkeypatch.setattr("app.worker.list_due_jobs", stale_selection)
    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 0
    assert adapter.calls == 0
    state = await _job_state(worker_factory, job_id)
    assert state["status"] == "approved"
    assert state["attempts"] == 0


async def test_execute_job_treats_cleared_schedule_as_not_due(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        job = _job(
            content,
            key="cleared",
            status="approved",
            scheduled_at=None,
            account_id=account.id,
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    async with worker_factory() as session:
        with pytest.raises(AppError) as excinfo:
            await execute_job(
                session,
                job_id,
                FakeAdapter(),
                tenant_id=DEFAULT_TENANT_ID,
                actor="scheduler",
                storage=_FakeStorage(),
                require_due=now,
            )

    assert excinfo.value.code == "not_due"


async def test_missing_account_fails_job_and_continues_batch(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        blocked = _job(
            content,
            key="missing-account",
            status="approved",
            scheduled_at=now - timedelta(minutes=2),
        )
        healthy = _job(
            content,
            key="healthy",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            account_id=account.id,
        )
        session.add_all([blocked, healthy])
        await session.commit()
        blocked_id, healthy_id = blocked.id, healthy.id

    assert (await _job_state(worker_factory, blocked_id))["status"] == "approved"

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 1
    assert adapter.calls == 1

    blocked_state = await _job_state(worker_factory, blocked_id)
    assert blocked_state["status"] == "publish_failed"
    assert blocked_state["attempts"] == 0
    assert blocked_state["error"] == MISSING_ACCOUNT_MESSAGE
    assert blocked_state["events"] == [
        ("fail", "approved", "publish_failed", "scheduler", DEFAULT_TENANT_ID)
    ]

    healthy_state = await _job_state(worker_factory, healthy_id)
    assert healthy_state["status"] == "published"
    assert healthy_state["attempts"] == 1


async def test_content_changed_fails_job(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(session)
        job = _job(
            content,
            key="content-changed",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            account_id=account.id,
        )
        session.add(job)
        await session.commit()
        job_id = job.id
        content.current_version = 2
        await session.commit()

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 0
    assert adapter.calls == 0

    state = await _job_state(worker_factory, job_id)
    assert state["status"] == "publish_failed"
    assert state["attempts"] == 0
    assert state["error"] == CONTENT_CHANGED_MESSAGE
    assert state["events"] == [
        ("fail", "approved", "publish_failed", "scheduler", DEFAULT_TENANT_ID)
    ]


async def test_publish_due_jobs_uses_job_tenant(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session, tenant_id=OTHER_TENANT)
        account = await _seed_account(session, tenant_id=OTHER_TENANT)
        job = _job(
            content,
            key="other-tenant",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            tenant_id=OTHER_TENANT,
            account_id=account.id,
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )
    assert executed == 1
    assert adapter.calls == 1

    state = await _job_state(worker_factory, job_id)
    assert state["tenant_id"] == OTHER_TENANT
    assert state["status"] == "published"
    assert len(state["events"]) == 2
    assert all(event[4] == OTHER_TENANT for event in state["events"])
    assert {(event[0], event[3]) for event in state["events"]} == {
        ("publish", "scheduler"),
        ("succeed", "scheduler"),
    }


BLOCKED_JOB_CASES = [
    ("account_missing", MISSING_ACCOUNT_MESSAGE, 0),
    ("account_inactive", "账号已停用", 0),
    ("account_platform_mismatch", "账号平台与发布平台不一致", 0),
    (
        "too_many_attempts",
        "发布尝试次数已达上限，请人工确认平台状态",
        MAX_PUBLISH_ATTEMPTS,
    ),
    ("empty_content", "发布版本不存在", 0),
]


@pytest.mark.parametrize(("code", "message", "attempts"), BLOCKED_JOB_CASES)
async def test_blocked_conditions_fail_job_deterministically(
    worker_factory, code, message, attempts
):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        account = await _seed_account(
            session,
            platform="zhihu" if code == "account_platform_mismatch" else "wechat",
            status="inactive" if code == "account_inactive" else "active",
        )
        job = _job(
            content,
            key=f"blocked-{code}",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            content_version=2 if code == "empty_content" else 1,
            account_id=None if code == "account_missing" else account.id,
            attempts=attempts,
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    adapter = FakeAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 0
    assert adapter.calls == 0

    state = await _job_state(worker_factory, job_id)
    assert state["status"] == "publish_failed"
    assert state["attempts"] == attempts
    assert state["error"] == message
    assert state["events"] == [
        ("fail", "approved", "publish_failed", "scheduler", DEFAULT_TENANT_ID)
    ]


class FailingAdapter:
    platform = "wechat"
    capability = "auto"
    failed_body = "平台错误正文"

    def __init__(self):
        self.calls = 0

    async def publish(self, *, account, content, storage):
        self.calls += 1
        if content.body == self.failed_body:
            raise PublishError("平台错误")
        return PublishResult(external_id="draft-ok")


async def test_adapter_error_isolated_to_failing_job(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        failing_content = await _seed_content(
            session, title="失败内容", body="平台错误正文"
        )
        healthy_content = await _seed_content(
            session, title="正常内容", body="正常正文"
        )
        account = await _seed_account(session)
        failing = _job(
            failing_content,
            key="adapter-failing",
            status="approved",
            scheduled_at=now - timedelta(minutes=2),
            account_id=account.id,
        )
        healthy = _job(
            healthy_content,
            key="adapter-healthy",
            status="approved",
            scheduled_at=now - timedelta(minutes=1),
            account_id=account.id,
        )
        session.add_all([failing, healthy])
        await session.commit()
        failing_id, healthy_id = failing.id, healthy.id

    adapter = FailingAdapter()
    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=lambda _platform: adapter,
        now=now,
    )

    assert executed == 1
    assert adapter.calls == 2

    failing_state = await _job_state(worker_factory, failing_id)
    assert failing_state["status"] == "publish_failed"
    assert failing_state["attempts"] == 1
    assert failing_state["error"] == "平台错误"
    assert failing_state["events"] == [
        ("publish", "approved", "publishing", "scheduler", DEFAULT_TENANT_ID),
        ("fail", "publishing", "publish_failed", "scheduler", DEFAULT_TENANT_ID),
    ]

    healthy_state = await _job_state(worker_factory, healthy_id)
    assert healthy_state["status"] == "published"
    assert healthy_state["external_id"] == "draft-ok"


def test_worker_settings_wire_cron():
    assert WorkerSettings.functions == [
        process_media_job,
        run_agent_job,
        run_workflow_job,
    ]
    assert len(WorkerSettings.cron_jobs) == 9
    (
        publish_cron,
        schedule_cron,
        agent_cron,
        workflow_cron,
        archive_cron,
        trends_cron,
        metrics_cron,
        comments_cron,
        backup_cron,
    ) = WorkerSettings.cron_jobs
    assert publish_cron.job_id == "publish-due-jobs"
    assert publish_cron.coroutine is publish_due_jobs
    # 每分钟整点执行，不保留结果（worker 每次独立扫描数据库）
    assert publish_cron.minute is None
    assert publish_cron.second == 0
    assert publish_cron.keep_result_s == 0
    # 每分钟第 15 秒消费到期的定时工作流
    assert schedule_cron.job_id == "workflow-schedules"
    assert schedule_cron.coroutine is fire_due_workflow_schedules
    assert schedule_cron.minute is None
    assert schedule_cron.second == 15
    # 每分钟第 30 秒做一次 Agent 运行对账与审批过期
    assert agent_cron.job_id == "agent-reconcile"
    assert agent_cron.coroutine is reconcile_agent_runs
    assert agent_cron.minute is None
    assert agent_cron.second == 30
    # 每分钟第 45 秒做一次工作流运行对账
    assert workflow_cron.job_id == "workflow-reconcile"
    assert workflow_cron.coroutine is reconcile_workflow_runs
    assert workflow_cron.minute is None
    assert workflow_cron.second == 45
    # 每天凌晨低峰归档一次过期审计日志
    assert archive_cron.job_id == "audit-archive"
    assert archive_cron.coroutine is archive_audit_logs
    assert archive_cron.hour == 3
    assert archive_cron.minute == 15
    # 每 20 分钟抓取一次公开热榜并匹配租户关键词
    assert trends_cron.job_id == "trend-refresh"
    assert trends_cron.coroutine is refresh_trends_job
    assert trends_cron.minute == {0, 20, 40}
    # 每天低峰回收公众号近 7 天数据
    assert metrics_cron.job_id == "metrics-refresh"
    assert metrics_cron.coroutine is refresh_metrics_job
    assert metrics_cron.hour == 22
    assert metrics_cron.minute == 10
    # 每天 22:40 同步近 30 天公众号文章留言，单飞避免重叠执行
    assert comments_cron.job_id == "wechat-comments"
    assert comments_cron.coroutine is sync_wechat_comments_job
    assert comments_cron.hour == 22
    assert comments_cron.minute == 40
    assert comments_cron.unique is True
    # 每天 05:10 校验最近一次备份是否在 26 小时内
    assert backup_cron.job_id == "backup-freshness"
    assert backup_cron.coroutine is backup_freshness_check
    assert backup_cron.hour == 5
    assert backup_cron.minute == 10
    assert WorkerSettings.job_timeout == 600


async def test_backup_freshness_check_alerts_stale(monkeypatch, tmp_path):
    stale = tmp_path / "last-status.json"
    stale.write_text(
        json.dumps(
            {
                "status": "ok",
                "kind": "db",
                "finished_at": (datetime.now(UTC) - timedelta(hours=40)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    settings = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": stale}
    )
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.report_failure", fake_report_failure)

    result = await backup_freshness_check()

    assert result == {"status": "failed", "reason": "stale"}
    assert calls and calls[0]["kind"] == "backup"
    assert calls[0]["resource_id"] == "last-status"
    assert calls[0]["error_code"] == "stale"
    assert calls[0]["tenant_id"] is None


async def test_backup_freshness_check_healthy(monkeypatch, tmp_path):
    fresh = tmp_path / "last-status.json"
    fresh.write_text(
        json.dumps(
            {
                "status": "ok",
                "kind": "db",
                "finished_at": datetime.now(UTC).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    settings = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": fresh}
    )
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.report_failure", fake_report_failure)

    assert await backup_freshness_check() == {"status": "ok"}
    assert calls == []


async def test_backup_freshness_check_skips_when_disabled(monkeypatch):
    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    settings = get_settings().model_copy(update={"backup_check_enabled": False})
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.report_failure", fake_report_failure)

    assert await backup_freshness_check() is None
    assert calls == []


async def test_archive_audit_logs_exports_and_deletes_expired(
    worker_factory, tmp_path
):
    old = datetime.now(UTC) - timedelta(days=200)
    async with worker_factory() as session:
        session.add_all(
            [
                AuditLog(
                    tenant_id=DEFAULT_TENANT_ID,
                    actor_email="old@example.com",
                    action="old",
                    created_at=old,
                ),
                AuditLog(
                    tenant_id=DEFAULT_TENANT_ID,
                    actor_email="new@example.com",
                    action="new",
                    created_at=datetime.now(UTC),
                ),
            ]
        )
        await session.commit()

    storage = LocalStorage(tmp_path / "storage")
    archived = await archive_audit_logs(
        session_factory=worker_factory, storage=storage, retention_days=180
    )

    assert archived == 1
    async with worker_factory() as session:
        actions = (await session.execute(select(AuditLog.action))).scalars().all()
    assert actions == ["new"]
    files = storage.list_files("_audit_archive")
    assert len(files) == 1
    assert '"action":"old"' in storage.read_text("_audit_archive", files[0])


async def test_archive_audit_logs_disabled_without_retention(
    worker_factory, tmp_path
):
    async with worker_factory() as session:
        session.add(
            AuditLog(
                tenant_id=DEFAULT_TENANT_ID,
                actor_email="old@example.com",
                action="old",
                created_at=datetime.now(UTC) - timedelta(days=200),
            )
        )
        await session.commit()

    storage = LocalStorage(tmp_path / "storage")
    archived = await archive_audit_logs(
        session_factory=worker_factory, storage=storage, retention_days=0
    )

    assert archived == 0
    assert storage.list_files("_audit_archive") == []
    async with worker_factory() as session:
        count = len((await session.execute(select(AuditLog.id))).scalars().all())
    assert count == 1


async def test_list_due_jobs_skips_suspended_tenant(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        content = await _seed_content(session)
        session.add(
            _job(
                content,
                key="suspended",
                status="approved",
                scheduled_at=now - timedelta(minutes=1),
            )
        )
        tenant = await session.get(Tenant, DEFAULT_TENANT_ID)
        tenant.status = "suspended"
        await session.commit()

        due = await list_due_jobs(session, now)
    assert due == []


async def test_media_job_fails_when_tenant_suspended(worker_factory):
    async with worker_factory() as session:
        project = Project(tenant_id=DEFAULT_TENANT_ID, title="媒体项目")
        session.add(project)
        await session.flush()
        job = MediaJob(
            tenant_id=DEFAULT_TENANT_ID,
            project_id=project.id,
            skill_id="short-video",
            status="queued",
            payload={"topic": "测试"},
        )
        session.add(job)
        await session.commit()

        tenant = await session.get(Tenant, DEFAULT_TENANT_ID)
        tenant.status = "suspended"
        await session.commit()

        result = await run_media_job(
            session=session,
            job_id=str(job.id),
            registry=get_registry(),
            storage=get_storage(),
        )

    assert result is not None
    assert result.status == "failed"
    assert result.error_code == "tenant_suspended"
    assert result.error_message == "租户已停用，任务未执行"
    assert result.attempts == 0


async def test_publish_due_jobs_resolves_adapter_per_platform(worker_factory):
    now = datetime.now(UTC)
    async with worker_factory() as session:
        wechat = await _seed_content(session, platform="wechat")
        douyin = await _seed_content(
            session, platform="douyin", kind="video"
        )
        wechat_account = await _seed_account(session)
        douyin_account = await _seed_account(session, platform="douyin")
        session.add_all(
            [
                _job(
                    wechat,
                    key="resolve-wechat",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=1),
                    account_id=wechat_account.id,
                ),
                _job(
                    douyin,
                    key="resolve-douyin",
                    status="approved",
                    scheduled_at=now - timedelta(minutes=2),
                    account_id=douyin_account.id,
                ),
            ]
        )
        await session.commit()

    resolved: list[str] = []

    def resolver(platform: str):
        resolved.append(platform)
        return FakeAdapter()

    executed = await publish_due_jobs(
        session_factory=worker_factory,
        adapter_resolver=resolver,
        storage=_FakeStorage(),
        now=now,
    )

    assert executed == 2
    assert resolved == ["douyin", "wechat"]


async def test_refresh_metrics_job_iterates_active_wechat_accounts(
    worker_factory, monkeypatch
):
    from app import worker

    called = []

    async def fake_refresh(session, account, *, now, days=7):
        called.append((account.tenant_id, account.status, account.platform))
        return {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    suspended_tenant = str(uuid.uuid4())
    async with worker_factory() as session:
        session.add(
            Tenant(
                id=suspended_tenant,
                name="停用",
                slug="s1",
                status="suspended",
            )
        )
        for tenant, platform, status in [
            (DEFAULT_TENANT_ID, "wechat", "active"),
            (DEFAULT_TENANT_ID, "zhihu", "active"),
            (DEFAULT_TENANT_ID, "wechat", "revoked"),
            (suspended_tenant, "wechat", "active"),
        ]:
            session.add(
                PlatformAccount(
                    tenant_id=tenant,
                    platform=platform,
                    name=f"{platform}-{status}-{tenant[:4]}",
                    credential_enc="",
                    status=status,
                    meta={},
                )
            )
        await session.commit()

    result = await worker.refresh_metrics_job(
        None,
        session_factory=worker_factory,
    )
    assert called == [(DEFAULT_TENANT_ID, "active", "wechat")]
    assert result is not None and len(result) == 1


async def test_refresh_metrics_job_isolates_failures(worker_factory, monkeypatch):
    from app import worker

    attempts = []

    async def fake_refresh(session, account, *, now, days=7):
        attempts.append(account.name)
        if account.name == "坏号":
            raise RuntimeError("boom")
        return {"denied": False, "fetched": 1, "matched": 1, "unmatched": 0}

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    async with worker_factory() as session:
        for name in ("坏号", "好号"):
            session.add(
                PlatformAccount(
                    tenant_id=DEFAULT_TENANT_ID,
                    platform="wechat",
                    name=name,
                    credential_enc="",
                    status="active",
                    meta={},
                )
            )
        await session.commit()
    result = await worker.refresh_metrics_job(
        None, session_factory=worker_factory
    )
    assert attempts == ["坏号", "好号"]
    assert result is not None and len(result) == 1


async def test_refresh_metrics_job_persists_failure_and_reports(
    worker_factory, monkeypatch
):
    from app import worker
    from app.services.wechat_metrics import WechatMetricsError

    async def fake_refresh(session, account, *, now, days=7):
        raise WechatMetricsError("ip not allowed", 40164)

    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    monkeypatch.setattr(worker, "report_failure", fake_report_failure)
    async with worker_factory() as session:
        account = PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="失败号",
            credential_enc="",
            status="active",
            meta={"note": "keep"},
        )
        session.add(account)
        await session.commit()
        account_id = account.id

    moment = datetime(2026, 12, 8, 22, 10, tzinfo=UTC)
    result = await worker.refresh_metrics_job(
        None, session_factory=worker_factory, now=moment
    )

    assert result == {
        str(account_id): {"ok": False, "error_code": "wechat_ip_not_allowed"}
    }
    assert calls == [
        {
            "kind": "wechat_metrics",
            "resource_id": str(account_id),
            "tenant_id": DEFAULT_TENANT_ID,
            "error_code": "wechat_ip_not_allowed",
        }
    ]
    async with worker_factory() as session:
        row = await session.get(PlatformAccount, account_id)
        assert row.meta["metrics_last_error"] == {
            "code": "wechat_ip_not_allowed",
            "at": moment.isoformat(),
        }
        assert row.meta["note"] == "keep"


async def test_refresh_metrics_job_clears_failure_on_success(
    worker_factory, monkeypatch
):
    from app import worker

    success = {"denied": False, "fetched": 2, "matched": 1, "unmatched": 1}

    async def fake_refresh(session, account, *, now, days=7):
        return dict(success)

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    async with worker_factory() as session:
        account = PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="恢复号",
            credential_enc="",
            status="active",
            meta={
                "metrics_last_error": {
                    "code": "wechat_ip_not_allowed",
                    "at": "2026-12-01T00:00:00+00:00",
                },
                "note": "keep",
            },
        )
        session.add(account)
        await session.commit()
        account_id = account.id

    result = await worker.refresh_metrics_job(
        None, session_factory=worker_factory
    )

    assert result == {str(account_id): success}
    async with worker_factory() as session:
        row = await session.get(PlatformAccount, account_id)
        assert "metrics_last_error" not in row.meta
        assert row.meta["note"] == "keep"


async def test_refresh_metrics_job_clear_preserves_capability_mark(
    worker_factory, monkeypatch
):
    from app import worker

    async def fake_refresh(session, account, *, now, days=7):
        row = await session.merge(account)
        meta = dict(row.meta) if isinstance(row.meta, dict) else {}
        meta["metrics_capability"] = "unavailable"
        row.meta = meta
        await session.commit()
        return {"denied": True, "fetched": 0, "matched": 0, "unmatched": 0}

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    async with worker_factory() as session:
        account = PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="降权号",
            credential_enc="",
            status="active",
            meta={
                "metrics_capability": "available",
                "metrics_last_error": {
                    "code": "wechat_ip_not_allowed",
                    "at": "2026-12-01T00:00:00+00:00",
                },
            },
        )
        session.add(account)
        await session.commit()
        account_id = account.id

    await worker.refresh_metrics_job(None, session_factory=worker_factory)

    async with worker_factory() as session:
        row = await session.get(PlatformAccount, account_id)
        # 清除旧失败标记不能把本次回收写入的停用标记覆盖回 available
        assert row.meta["metrics_capability"] == "unavailable"
        assert "metrics_last_error" not in row.meta


# --- 公众号留言同步 cron ----------------------------------------------------


async def test_wechat_comments_cron_registered_single_flight():
    jobs = {job.job_id: job for job in WorkerSettings.cron_jobs}
    job = jobs["wechat-comments"]
    assert job.coroutine is sync_wechat_comments_job
    assert job.hour == 22
    assert job.minute == 40
    assert job.unique is True


async def test_sync_wechat_comments_job_iterates_active_accounts_under_lock(
    worker_factory, monkeypatch
):
    from contextlib import asynccontextmanager

    from app import worker

    called = []
    locked = []

    async def fake_sync(session, account, *, now, days=30):
        called.append(account.name)
        return {"articles": 1, "comments": 2, "denied": False, "unsupported": 0}

    @asynccontextmanager
    async def fake_lock(session, tenant_id, account_id):
        locked.append((tenant_id, account_id))
        yield

    monkeypatch.setattr(worker, "sync_recent_articles", fake_sync)
    monkeypatch.setattr(worker, "account_sync_lock", fake_lock)
    suspended = str(uuid.uuid4())
    async with worker_factory() as session:
        session.add(
            Tenant(id=suspended, name="停用", slug="s-wx", status="suspended")
        )
        for tenant, platform, status, name in [
            (DEFAULT_TENANT_ID, "wechat", "active", "好号"),
            (DEFAULT_TENANT_ID, "zhihu", "active", "知乎号"),
            (DEFAULT_TENANT_ID, "wechat", "revoked", "停用号"),
            (suspended, "wechat", "active", "挂起租户号"),
        ]:
            session.add(
                PlatformAccount(
                    tenant_id=tenant,
                    platform=platform,
                    name=name,
                    credential_enc="",
                    status=status,
                    meta={},
                )
            )
        await session.commit()
        active_account = (
            await session.execute(
                select(PlatformAccount).where(PlatformAccount.name == "好号")
            )
        ).scalar_one()
        active_id = active_account.id

    result = await worker.sync_wechat_comments_job(
        None, session_factory=worker_factory
    )
    assert called == ["好号"]
    assert locked == [(DEFAULT_TENANT_ID, active_id)]
    assert result is not None and list(result) == [str(active_id)]


async def test_sync_wechat_comments_job_isolates_failures(
    worker_factory, monkeypatch
):
    from app import worker

    attempts = []

    async def fake_sync(session, account, *, now, days=30):
        attempts.append(account.name)
        if account.name == "坏号":
            raise RuntimeError("boom")
        return {"articles": 1, "comments": 0, "denied": False, "unsupported": 0}

    monkeypatch.setattr(worker, "sync_recent_articles", fake_sync)
    async with worker_factory() as session:
        for name in ("坏号", "好号"):
            session.add(
                PlatformAccount(
                    tenant_id=DEFAULT_TENANT_ID,
                    platform="wechat",
                    name=name,
                    credential_enc="",
                    status="active",
                    meta={},
                )
            )
        await session.commit()

    result = await worker.sync_wechat_comments_job(
        None, session_factory=worker_factory
    )
    assert attempts == ["坏号", "好号"]
    assert result is not None and len(result) == 1


@respx.mock
async def test_sync_wechat_comments_job_persists_denied_capability(worker_factory):
    """第二个会话内收到 48001 时，detached account 也必须把标记写库。"""
    from app import worker

    async with worker_factory() as session:
        account = PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="留言号",
            credential_enc=encrypt_secret(
                json.dumps({"app_id": "a", "app_secret": "s"})
            ),
            status="active",
            meta={},
        )
        session.add(account)
        await session.commit()
        session.add(
            WechatArticle(
                tenant_id=DEFAULT_TENANT_ID,
                account_id=account.id,
                title="文章",
                msg_data_id="msg-1",
                comment_capability="unknown",
                published_at=datetime.now(UTC),
            )
        )
        await session.commit()
        account_id = account.id

    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    result = await worker.sync_wechat_comments_job(
        None, session_factory=worker_factory
    )
    assert result is not None and list(result) == [str(account_id)]

    async with worker_factory() as session:
        fresh = await session.get(PlatformAccount, account_id)
        assert fresh is not None
        assert fresh.meta["comment_capability"] == "unavailable"
