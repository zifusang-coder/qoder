"""分发 API 集成测试：创建/列表/进度矩阵/取消全流程、角色门禁、审计与每日上限设置。"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.models.audit import AuditLog
from app.models.distribution import DistributionTarget
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishJob
from app.models.user import User
from app.services.distribution import create_distribution as svc_create_distribution
from app.services.publish import apply_action, get_publish_daily_limit

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"
TO_PUBLISHED = ("submit", "pass", "approve", "publish", "succeed")
TO_PRECHECK_FAILED = ("submit", "fail")


def _user(role="owner", tenant_id=DEFAULT_TENANT_ID):
    return User(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        email=f"{role}@local",
        password_hash="x",
        display_name=role,
        role=role,
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )


async def _content(db_session, tenant_id=DEFAULT_TENANT_ID):
    project = Project(tenant_id=tenant_id, title=f"分发-{uuid.uuid4().hex[:8]}")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=tenant_id,
        project_id=project.id,
        platform="douyin",
        kind="video",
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


async def _body(db_session, platforms=("douyin", "kuaishou"), tenant_id=DEFAULT_TENANT_ID):
    targets = []
    for platform in platforms:
        account = await _account(db_session, tenant_id, platform=platform)
        targets.append({"platform": platform, "account_id": str(account.id)})
    return targets


async def _create(client, db_session, platforms=("douyin", "kuaishou")):
    content = await _content(db_session)
    targets = await _body(db_session, platforms)
    resp = await client.post(
        "/api/distributions", json={"content_id": str(content.id), "targets": targets}
    )
    assert resp.status_code == 201, resp.text
    return content, resp.json()


async def _target_job_ids(db_session, task_id):
    rows = (
        (
            await db_session.execute(
                select(DistributionTarget).where(
                    DistributionTarget.task_id == uuid.UUID(str(task_id))
                )
            )
        )
        .scalars()
        .all()
    )
    return {t.platform: t.job_id for t in rows}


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


async def _audit_actions(db_session, *actions, tenant_id=DEFAULT_TENANT_ID):
    rows = (
        (
            await db_session.execute(
                select(AuditLog.action).where(
                    AuditLog.tenant_id == tenant_id,
                    AuditLog.action.in_(list(actions)),
                )
            )
        )
        .scalars()
        .all()
    )
    return rows


# ---------- 创建 / 列表 / 进度矩阵全流程 ----------


async def test_create_distribution_full_flow(client, db_session):
    content, detail = await _create(client, db_session)

    assert detail["content_id"] == str(content.id)
    assert detail["content_version"] == 1
    assert detail["title"] == "视频标题"
    assert detail["status"] == "draft"
    assert detail["summary"] == {"draft": 2}
    assert len(detail["targets"]) == 2

    by_platform = {t["platform"]: t for t in detail["targets"]}
    douyin = by_platform["douyin"]
    assert douyin["account_id"]
    assert douyin["job_id"]
    assert douyin["status"] == "draft"
    assert douyin["error_code"] == ""
    assert douyin["stage"] == "draft"
    assert douyin["account"]["name"].startswith("号-")
    assert douyin["job"]["status"] == "draft"
    assert douyin["job"]["bot_state"] == ""

    listed = await client.get("/api/distributions")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == detail["id"]
    assert item["content_id"] == str(content.id)
    assert item["title"] == "视频标题"
    assert item["status"] == "draft"
    assert item["created_at"]
    assert {t["platform"] for t in item["targets"]} == {"douyin", "kuaishou"}
    for target in item["targets"]:
        for key in ("platform", "account_id", "job_id", "status", "error_code"):
            assert key in target

    fetched = await client.get(f"/api/distributions/{detail['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == detail["id"]


async def test_idempotent_create_returns_original_task(client, db_session):
    content = await _content(db_session)
    targets = await _body(db_session)
    payload = {"content_id": str(content.id), "targets": targets}

    first = await client.post("/api/distributions", json=payload)
    assert first.status_code == 201
    second = await client.post("/api/distributions", json=payload)
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]

    job_count = (
        (
            await db_session.execute(
                select(PublishJob).where(
                    PublishJob.content_id == content.id,
                    PublishJob.tenant_id == DEFAULT_TENANT_ID,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(job_count) == 2


async def test_list_syncs_aggregates_from_job_states(client, db_session):
    _content, detail = await _create(client, db_session)
    job_ids = await _target_job_ids(db_session, detail["id"])
    await _drive(db_session, job_ids["douyin"], ("submit", "pass", "approve"))

    listed = await client.get("/api/distributions")
    item = listed.json()["items"][0]
    assert item["status"] == "running"
    assert item["summary"] == {"running": 1, "draft": 1}

    fetched = await client.get(f"/api/distributions/{detail['id']}")
    by_platform = {t["platform"]: t for t in fetched.json()["targets"]}
    assert by_platform["douyin"]["status"] == "running"
    assert by_platform["douyin"]["stage"] == "review"
    assert by_platform["kuaishou"]["status"] == "draft"


async def test_detail_progress_matrix_stages(client, db_session):
    _content, detail = await _create(client, db_session)
    job_ids = await _target_job_ids(db_session, detail["id"])
    await _drive(db_session, job_ids["douyin"], TO_PUBLISHED[:-1])
    await _drive(
        db_session,
        job_ids["douyin"],
        ("succeed",),
        fields={
            "published_at": datetime.now(UTC),
            "external_id": "ext-1",
            "external_url": "https://example.com/p/1",
        },
    )
    await _drive(
        db_session,
        job_ids["kuaishou"],
        TO_PRECHECK_FAILED,
        fields={"error": "检查未通过"},
    )
    # bot_state 出现时必须透传（浏览器确认入口依赖）
    kuaishou_job = (
        await db_session.execute(
            select(PublishJob).where(PublishJob.id == job_ids["kuaishou"])
        )
    ).scalar_one()
    kuaishou_job.bot_state = "awaiting_confirm"
    await db_session.commit()

    fetched = await client.get(f"/api/distributions/{detail['id']}")
    body = fetched.json()
    assert body["status"] == "partial"
    assert body["summary"] == {"published": 1, "precheck_failed": 1}

    by_platform = {t["platform"]: t for t in body["targets"]}
    douyin = by_platform["douyin"]
    assert douyin["status"] == "published"
    assert douyin["stage"] == "published"
    assert douyin["job"]["status"] == "published"
    assert douyin["job"]["published_at"] is not None
    kuaishou = by_platform["kuaishou"]
    assert kuaishou["status"] == "precheck_failed"
    assert kuaishou["stage"] == "failed"
    assert kuaishou["error_code"] == "检查未通过"
    assert kuaishou["job"]["bot_state"] == "awaiting_confirm"


# ---------- 取消语义 ----------


async def test_cancel_only_unstarted_targets(client, db_session):
    content, detail = await _create(
        client, db_session, ("douyin", "kuaishou", "bilibili")
    )
    job_ids = await _target_job_ids(db_session, detail["id"])
    await _drive(db_session, job_ids["douyin"], ("submit", "pass", "approve"))

    resp = await client.post(f"/api/distributions/{detail['id']}/cancel")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["summary"] == {"running": 1, "cancelled": 2}

    jobs = {
        job.platform: job.status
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
    assert jobs == {"douyin": "approved", "kuaishou": "cancelled", "bilibili": "cancelled"}

    # 已开跑的任务再次整批取消不受影响
    again = await client.post(f"/api/distributions/{detail['id']}/cancel")
    assert again.status_code == 200
    assert again.json()["summary"] == {"running": 1, "cancelled": 2}


# ---------- 角色门禁 ----------


async def test_viewer_forbidden_on_create_and_cancel(client, db_session):
    from app.deps import get_current_user
    from app.main import app

    # 先以 owner 身份建任务，再切只读角色验证门禁
    _, detail = await _create(client, db_session)
    viewer = _user("viewer")
    db_session.add(viewer)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        content = await _content(db_session)
        targets = await _body(db_session)
        denied = await client.post(
            "/api/distributions",
            json={"content_id": str(content.id), "targets": targets},
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "forbidden"

        # 只读角色可以查看列表与详情
        listed = await client.get("/api/distributions")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["id"] == detail["id"]
        fetched = await client.get(f"/api/distributions/{detail['id']}")
        assert fetched.status_code == 200

        cancelled = await client.post(f"/api/distributions/{detail['id']}/cancel")
        assert cancelled.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_viewer_forbidden_on_daily_limit_settings(client, db_session):
    from app.deps import get_current_user
    from app.main import app

    viewer = _user("viewer")
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        denied_read = await client.get("/api/settings/publish-daily-limit")
        assert denied_read.status_code == 403
        denied_write = await client.put(
            "/api/settings/publish-daily-limit", json={"value": 10}
        )
        assert denied_write.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_editor_forbidden_on_daily_limit_settings(client, db_session):
    from app.deps import get_current_user
    from app.main import app

    editor = _user("editor")
    app.dependency_overrides[get_current_user] = lambda: editor
    try:
        denied = await client.put(
            "/api/settings/publish-daily-limit", json={"value": 10}
        )
        assert denied.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


# ---------- 目标数量与入参校验 ----------


async def test_targets_outside_range_rejected(client, db_session):
    content = await _content(db_session)
    account = await _account(db_session)

    empty = await client.post(
        "/api/distributions", json={"content_id": str(content.id), "targets": []}
    )
    assert empty.status_code == 422

    too_many_targets = [
        {"platform": "douyin", "account_id": str(account.id)}
        for _ in range(11)
    ]
    too_many = await client.post(
        "/api/distributions",
        json={"content_id": str(content.id), "targets": too_many_targets},
    )
    assert too_many.status_code == 422

    unknown_content = await client.post(
        "/api/distributions",
        json={
            "content_id": str(uuid.uuid4()),
            "targets": [{"platform": "douyin", "account_id": str(account.id)}],
        },
    )
    assert unknown_content.status_code == 404


async def test_mode_field_is_rejected_as_extra_field(client, db_session):
    # mode 是从未落库/生效的死表面：模型不再声明该字段，
    # 携带 mode 的目标按普通额外字段处理直接 422（extra=forbid）
    content = await _content(db_session)
    account = await _account(db_session)
    resp = await client.post(
        "/api/distributions",
        json={
            "content_id": str(content.id),
            "targets": [
                {"platform": "douyin", "account_id": str(account.id), "mode": "draft"}
            ],
        },
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


# ---------- 审计 ----------


async def test_audit_rows_written(client, db_session):
    _content, detail = await _create(client, db_session)
    await client.post(f"/api/distributions/{detail['id']}/cancel")

    actions = await _audit_actions(
        db_session, "distribution.create", "distribution.cancel"
    )
    assert "distribution.create" in actions
    assert "distribution.cancel" in actions


# ---------- 租户隔离 ----------


async def test_other_tenant_task_invisible(client, db_session):
    content = await _content(db_session, OTHER_TENANT)
    account = await _account(db_session, OTHER_TENANT)
    task = await svc_create_distribution(
        db_session,
        tenant_id=OTHER_TENANT,
        content=content,
        targets=[{"platform": "douyin", "account_id": account.id}],
        user=_user("owner", OTHER_TENANT),
    )

    listed = await client.get("/api/distributions")
    assert listed.json()["total"] == 0

    fetched = await client.get(f"/api/distributions/{task.id}")
    assert fetched.status_code == 404

    cancelled = await client.post(f"/api/distributions/{task.id}/cancel")
    assert cancelled.status_code == 404


# ---------- 每日发布上限设置 ----------


async def test_publish_daily_limit_round_trip(client, db_session):
    default = await client.get("/api/settings/publish-daily-limit")
    assert default.status_code == 200
    assert default.json() == {"value": 5}

    updated = await client.put(
        "/api/settings/publish-daily-limit", json={"value": 10}
    )
    assert updated.status_code == 200
    assert updated.json() == {"value": 10}

    read_back = await client.get("/api/settings/publish-daily-limit")
    assert read_back.json() == {"value": 10}
    assert await get_publish_daily_limit(db_session, DEFAULT_TENANT_ID) == 10

    too_low = await client.put(
        "/api/settings/publish-daily-limit", json={"value": 0}
    )
    assert too_low.status_code == 422
    too_high = await client.put(
        "/api/settings/publish-daily-limit", json={"value": 51}
    )
    assert too_high.status_code == 422

    actions = await _audit_actions(db_session, "settings.publish_daily_limit")
    assert "settings.publish_daily_limit" in actions
