"""浏览器平台发布接线：执行落 bot 状态、每日上限与人工确认端点测试。"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID, get_settings
from app.errors import AppError
from app.models.audit import AuditLog
from app.models.publish import PlatformAccount, PublishJob
from app.publish.adapters import adapter_for
from app.publish.base import PublishResult
from app.services.publish import (
    apply_action,
    execute_job,
    get_publish_daily_limit,
)

BOT_URL = "http://127.0.0.1:8090"
PUBLISH_URL = f"{BOT_URL}/publish"
CONFIRM_URL = f"{BOT_URL}/publish"


@pytest.fixture
def bot_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_URL", BOT_URL)
    monkeypatch.setenv("BOT_TOKEN", "bot-token")
    monkeypatch.setenv("OUTPUTS_DIR", str(tmp_path / "outputs"))
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


class FakeStorage:
    def read_bytes(self, project_id, relpath):
        raise FileNotFoundError(relpath)


async def _browser_content(client, *, platform="xiaohongshu", kind="note"):
    project = await client.post(
        "/api/projects", json={"title": f"浏览器-{uuid.uuid4().hex[:8]}"}
    )
    assert project.status_code == 201, project.text
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={"platform": platform, "kind": kind, "title": "标题", "body": "正文"},
    )
    assert content.status_code == 201, content.text
    return content.json()


async def _browser_account(client, *, platform="xiaohongshu", meta=None):
    payload = {
        "platform": platform,
        "name": f"浏览器号-{uuid.uuid4().hex[:6]}",
        "credential": {},
        "meta": meta if meta is not None else {"browser_enabled": True},
    }
    created = await client.post("/api/accounts", json=payload)
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _approved_browser_job(client, db_session, *, platform="xiaohongshu"):
    content = await _browser_content(client, platform=platform)
    account_id = await _browser_account(client, platform=platform)
    job = await client.post(
        "/api/publish/jobs",
        json={
            "content_id": content["id"],
            "platform": platform,
            "account_id": account_id,
        },
    )
    assert job.status_code == 201, job.text
    job_id = uuid.UUID(job.json()["id"])
    for action in ("submit", "pass", "approve"):
        await apply_action(
            db_session,
            job_id,
            action,
            tenant_id=DEFAULT_TENANT_ID,
            actor="tester",
        )
    return job.json()["id"], account_id


def _bot_publish_response(task_id="task-1"):
    return httpx.Response(
        200,
        json={
            "task_id": task_id,
            "state": "awaiting_confirm",
            "screenshot": f"bot/{task_id}/screen-1.png",
        },
    )


async def _job_state(db_session, job_id):
    job = await db_session.get(PublishJob, uuid.UUID(str(job_id)))
    return job


@respx.mock
async def test_execute_browser_job_awaits_confirm(client, db_session, bot_env):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))

    job = await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )

    assert job.status == "published"
    assert job.bot_state == "awaiting_confirm"
    assert job.bot_screenshot == "bot/task-42/screen-1.png"
    assert job.external_id == "task-42"


@respx.mock
async def test_execute_browser_job_endpoint_returns_bot_fields(
    client, db_session, bot_env
):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))

    response = await client.post(f"/api/publish/jobs/{job_id}/execute")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "published"
    assert body["bot_state"] == "awaiting_confirm"
    assert body["bot_screenshot"] == "bot/task-42/screen-1.png"


@respx.mock
async def test_confirm_success_updates_external_ids(client, db_session, bot_env):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))
    await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "published",
                "external_id": "ext-42",
                "url": "https://www.example.com/p/42",
                "screenshot": "bot/task-42/screen-2.png",
            },
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "published"
    assert body["bot_state"] == "confirmed"
    assert body["external_id"] == "ext-42"
    assert body["external_url"] == "https://www.example.com/p/42"

    job = await _job_state(db_session, job_id)
    assert job.external_id == "ext-42"
    assert job.external_url == "https://www.example.com/p/42"
    assert job.bot_state == "confirmed"

    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "publish.bot_confirm")
        )
    ).scalars().all()
    assert [audit.resource_id for audit in audits] == [job_id]


@respx.mock
async def test_confirm_bot_failure_fails_job_keeps_screenshot(
    client, db_session, bot_env
):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))
    await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            200,
            json={"state": "failed", "external_id": None, "url": None},
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "publish_failed"
    assert body["bot_state"] == "failed"

    job = await _job_state(db_session, job_id)
    assert job.status == "publish_failed"
    assert job.bot_screenshot == "bot/task-42/screen-1.png"


def _bot_confirm_success_response(**extra):
    payload = {
        "state": "published",
        "external_id": "ext-42",
        "url": "https://www.example.com/p/42",
    }
    payload.update(extra)
    return httpx.Response(200, json=payload)


async def _awaiting_confirm_job(client, db_session, bot_env):
    """执行浏览器发布到 awaiting_confirm，返回 job_id。"""
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))
    await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    return job_id


@respx.mock
async def test_confirm_success_refreshes_bot_screenshot(client, db_session, bot_env):
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=_bot_confirm_success_response(
            screenshot="bot/task-42/screen-2.png"
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    assert response.json()["bot_screenshot"] == "bot/task-42/screen-2.png"

    job = await _job_state(db_session, job_id)
    assert job.bot_screenshot == "bot/task-42/screen-2.png"


@respx.mock
async def test_confirm_without_url_keeps_prior_external_url(
    client, db_session, bot_env
):
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    prior_url = "https://www.example.com/p/41"
    job = await _job_state(db_session, job_id)
    job.external_url = prior_url
    await db_session.commit()
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        # bot 响应缺少 url，不能把已有外部链接抹成空值
        return_value=httpx.Response(
            200,
            json={"state": "published", "external_id": "ext-42", "url": None},
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    assert response.json()["external_url"] == prior_url

    job = await _job_state(db_session, job_id)
    assert job.external_url == prior_url
    assert job.external_id == "ext-42"
    assert job.bot_state == "confirmed"


@respx.mock
async def test_confirm_rejects_overlong_url_without_db_error(
    client, db_session, bot_env
):
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=_bot_confirm_success_response(url="https://x.example.com/" + "a" * 1100)
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "bot_payload_invalid"

    job = await _job_state(db_session, job_id)
    assert job.status == "published"
    assert job.bot_state == "awaiting_confirm"
    assert job.external_url == ""


@respx.mock
async def test_confirm_twice_second_rejected_bot_called_once(
    client, db_session, bot_env
):
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    route = respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=_bot_confirm_success_response()
    )

    first = await client.post(f"/api/publish/jobs/{job_id}/confirm")
    second = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert first.status_code == 200, first.text
    assert second.status_code == 409
    assert second.json()["code"] == "job_not_awaiting_confirm"
    # 状态复核在锁内完成，第二次请求不再触发 bot confirm
    assert route.call_count == 1


@respx.mock
async def test_confirm_on_non_awaiting_job_returns_409(client, db_session):
    job_id, _account_id = await _approved_browser_job(client, db_session)

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 409
    assert response.json()["code"] == "job_not_awaiting_confirm"


@respx.mock
async def test_confirm_on_confirmed_job_returns_409(client, db_session, bot_env):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-42"))
    await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "published",
                "external_id": "ext-42",
                "url": "https://www.example.com/p/42",
            },
        )
    )
    assert (
        await client.post(f"/api/publish/jobs/{job_id}/confirm")
    ).status_code == 200

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 409
    assert response.json()["code"] == "job_not_awaiting_confirm"


@respx.mock
async def test_execute_rate_limited_after_daily_limit(client, db_session, bot_env):
    assert await get_publish_daily_limit(db_session, DEFAULT_TENANT_ID) == 5

    job_id, account_id = await _approved_browser_job(client, db_session)
    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    seed = await _job_state(db_session, job_id)
    for index in range(5):
        published = PublishJob(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=seed.content_id,
            content_version=1,
            platform="xiaohongshu",
            account_id=account.id,
            status="published",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            idempotency_key=f"published-{index}",
            bot_state="confirmed",
        )
        db_session.add(published)
    await db_session.commit()

    route = respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response())
    with pytest.raises(AppError) as excinfo:
        await execute_job(
            db_session,
            uuid.UUID(job_id),
            adapter_for("xiaohongshu"),
            tenant_id=DEFAULT_TENANT_ID,
            actor="tester",
            storage=FakeStorage(),
        )
    assert excinfo.value.code == "publish_rate_limited"
    assert excinfo.value.status == 429
    assert not route.called

    job = await _job_state(db_session, job_id)
    assert job.status == "publish_failed"
    assert job.error == "今日发布已达每日上限 5 条，请明天再试"


@respx.mock
async def test_rate_limit_counts_only_last_24h(client, db_session, bot_env):
    job_id, account_id = await _approved_browser_job(client, db_session)
    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    seed = await _job_state(db_session, job_id)
    for index in range(5):
        published = PublishJob(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=seed.content_id,
            content_version=1,
            platform="xiaohongshu",
            account_id=account.id,
            status="published",
            published_at=datetime.now(UTC) - timedelta(hours=25),
            idempotency_key=f"stale-{index}",
            bot_state="confirmed",
        )
        db_session.add(published)
    await db_session.commit()

    route = respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-ok"))

    job = await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    assert job.status == "published"
    assert route.called


@respx.mock
async def test_rate_limit_ignores_non_browser_jobs(client, db_session, bot_env):
    job_id, account_id = await _approved_browser_job(client, db_session)
    account = await db_session.get(PlatformAccount, uuid.UUID(account_id))
    seed = await _job_state(db_session, job_id)
    for index in range(5):
        published = PublishJob(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=seed.content_id,
            content_version=1,
            platform="xiaohongshu",
            account_id=account.id,
            status="published",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            idempotency_key=f"api-{index}",
            bot_state="",
        )
        db_session.add(published)
    await db_session.commit()

    route = respx.post(PUBLISH_URL).mock(return_value=_bot_publish_response("task-ok"))

    job = await execute_job(
        db_session,
        uuid.UUID(job_id),
        adapter_for("xiaohongshu"),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )
    assert job.status == "published"
    assert route.called


@respx.mock
async def test_non_browser_platform_regression_unaffected(client, db_session, bot_env):
    project = await client.post(
        "/api/projects", json={"title": f"非浏览器-{uuid.uuid4().hex[:8]}"}
    )
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={
            "platform": "wechat",
            "kind": "article",
            "title": "标题",
            "body": "正文",
        },
    )
    assert content.status_code == 201, content.text
    account = await client.post(
        "/api/accounts",
        json={
            "platform": "wechat",
            "name": f"公众号-{uuid.uuid4().hex[:6]}",
            "credential": {
                "app_id": "wx-browser",
                "app_secret": "wx-secret-browser",
            },
            "meta": {"thumb_media_id": "thumb-browser"},
        },
    )
    assert account.status_code == 201, account.text
    job = await client.post(
        "/api/publish/jobs",
        json={
            "content_id": content.json()["id"],
            "platform": "wechat",
            "account_id": account.json()["id"],
        },
    )
    assert job.status_code == 201, job.text
    job_id = uuid.UUID(job.json()["id"])
    for action in ("submit", "pass", "approve"):
        await apply_action(
            db_session,
            job_id,
            action,
            tenant_id=DEFAULT_TENANT_ID,
            actor="tester",
        )

    class LocalAdapter:
        platform = "wechat"
        capability = "auto"

        async def publish(self, *, account, content, storage):
            return PublishResult(external_id="draft-42")

    result = await execute_job(
        db_session,
        job_id,
        LocalAdapter(),
        tenant_id=DEFAULT_TENANT_ID,
        actor="tester",
        storage=FakeStorage(),
    )

    assert result.status == "published"
    assert result.external_id == "draft-42"
    assert result.bot_state == ""
    assert result.bot_screenshot == ""


@respx.mock
async def test_confirm_bot_task_not_found_converges_to_cancelled(
    client, db_session, bot_env
):
    # bot 30 分钟未确认自动取消后，后端 confirm 撞 404 task_not_found：
    # 任务必须收敛为 cancelled 而不是永远卡在 published/awaiting_confirm
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            404,
            json={"code": "task_not_found", "message": "发布任务 task-42 不存在"},
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["bot_state"] == "cancelled"

    job = await _job_state(db_session, job_id)
    assert job.status == "cancelled"
    assert job.bot_state == "cancelled"
    # apply_action 语义保留：未传入的 bot_screenshot 原样留存供人工核查
    assert job.bot_screenshot == "bot/task-42/screen-1.png"

    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "publish.bot_confirm")
        )
    ).scalars().all()
    assert [audit.resource_id for audit in audits] == [job_id]


@respx.mock
async def test_confirm_bot_invalid_task_state_converges_to_cancelled(
    client, db_session, bot_env
):
    # bot 侧任务已进入终态（cancelled/published/failed）时确认返回 409
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            409,
            json={
                "code": "invalid_task_state",
                "message": "任务 task-42 状态 cancelled 不可确认",
            },
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["bot_state"] == "cancelled"

    job = await _job_state(db_session, job_id)
    assert job.status == "cancelled"
    assert job.bot_screenshot == "bot/task-42/screen-1.png"


@respx.mock
async def test_confirm_unrelated_bot_failure_still_raises_without_converging(
    client, db_session, bot_env
):
    # 无关 bot 失败（浏览器异常等）不能被吞掉为取消，仍按原样透传
    job_id = await _awaiting_confirm_job(client, db_session, bot_env)
    respx.post(f"{CONFIRM_URL}/task-42/confirm").mock(
        return_value=httpx.Response(
            500,
            json={"code": "submit_failed", "message": "提交失败：浏览器崩溃"},
        )
    )

    response = await client.post(f"/api/publish/jobs/{job_id}/confirm")

    assert response.status_code == 500, response.text
    assert response.json()["code"] == "submit_failed"

    job = await _job_state(db_session, job_id)
    assert job.status == "published"
    assert job.bot_state == "awaiting_confirm"


@respx.mock
async def test_execute_app_error_passthrough_preserves_code(client, db_session, bot_env):
    job_id, _account_id = await _approved_browser_job(client, db_session)
    respx.post(PUBLISH_URL).mock(
        return_value=httpx.Response(
            400,
            json={
                "code": "invalid_media_path",
                "message": "媒体路径必须位于 OUTPUTS_DIR 下",
            },
        )
    )

    with pytest.raises(AppError) as excinfo:
        await execute_job(
            db_session,
            uuid.UUID(job_id),
            adapter_for("xiaohongshu"),
            tenant_id=DEFAULT_TENANT_ID,
            actor="tester",
            storage=FakeStorage(),
        )
    assert excinfo.value.code == "invalid_media_path"
    assert excinfo.value.status == 400
    assert "OUTPUTS_DIR" in excinfo.value.message

    job = await _job_state(db_session, job_id)
    assert job.status == "publish_failed"
    assert job.error == "媒体路径必须位于 OUTPUTS_DIR 下"
