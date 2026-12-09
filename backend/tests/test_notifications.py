import json
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.agent import AgentApproval, AgentRun, AgentStep
from app.models.base import DEFAULT_TENANT_ID
from app.models.media import MediaJob
from app.models.project import Content, Project
from app.models.publish import PublishJob
from app.models.topic import TopicIdea
from app.models.workflow import (
    Workflow,
    WorkflowApproval,
    WorkflowRun,
    WorkflowVersion,
)
from app.services import live


async def _seed(db_session, tenant_id: str = DEFAULT_TENANT_ID) -> dict:
    project = Project(tenant_id=tenant_id, title="夏季选题")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=tenant_id,
        project_id=project.id,
        platform="wechat",
        kind="article",
        title="夏日防晒指南",
    )
    db_session.add(content)
    await db_session.flush()

    review_job = PublishJob(
        tenant_id=tenant_id,
        content_id=content.id,
        content_version=1,
        platform="wechat",
        status="awaiting_review",
        idempotency_key=f"review-{uuid.uuid4()}",
    )
    failed_job = PublishJob(
        tenant_id=tenant_id,
        content_id=content.id,
        content_version=1,
        platform="douyin",
        status="publish_failed",
        error="access_token invalid",
        idempotency_key=f"failed-{uuid.uuid4()}",
    )

    run = AgentRun(
        tenant_id=tenant_id,
        user_id=uuid.uuid4(),
        goal="写一篇夏日选题周报并提交审批",
        status="waiting_approval",
    )
    db_session.add(run)
    await db_session.flush()
    step = AgentStep(
        tenant_id=tenant_id,
        run_id=run.id,
        step_index=0,
        kind="tool",
        tool_name="publish.approve",
        status="running",
    )
    db_session.add(step)
    await db_session.flush()
    approval = AgentApproval(
        tenant_id=tenant_id,
        run_id=run.id,
        step_id=step.id,
        tool_name="publish.approve",
        risk="medium",
    )

    workflow = Workflow(tenant_id=tenant_id, name="周更流程", created_by=uuid.uuid4())
    db_session.add(workflow)
    await db_session.flush()
    version = WorkflowVersion(
        tenant_id=tenant_id,
        workflow_id=workflow.id,
        version=1,
        graph={"nodes": [], "edges": []},
        source_revision=0,
        published_by=uuid.uuid4(),
        published_at=datetime.now(UTC),
    )
    db_session.add(version)
    await db_session.flush()
    workflow_run = WorkflowRun(
        tenant_id=tenant_id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
        status="waiting_approval",
    )
    db_session.add(workflow_run)
    await db_session.flush()
    workflow_approval = WorkflowApproval(
        tenant_id=tenant_id,
        run_id=workflow_run.id,
        node_id="publish",
        kind="tool",
        tool_name="publish.approve",
        title="确认发布到公众号",
    )

    media = MediaJob(
        tenant_id=tenant_id,
        project_id=project.id,
        skill_id="short-video",
        status="failed",
        error_message="ffmpeg crashed",
        finished_at=datetime.now(UTC) - timedelta(hours=2),
    )
    db_session.add_all([review_job, failed_job, approval, workflow_approval, media])
    await db_session.commit()
    return {
        "project": project,
        "review_job": review_job,
        "failed_job": failed_job,
        "agent_run": run,
        "workflow": workflow,
        "workflow_run": workflow_run,
        "media": media,
    }


async def test_notifications_aggregate_attention_items(client, db_session):
    seeded = await _seed(db_session)

    resp = await client.get("/api/notifications")

    assert resp.status_code == 200
    payload = resp.json()
    items = payload["items"]
    assert payload["counts"] == {
        "approval": 2,
        "review": 1,
        "failure": 2,
        "topic": 0,
        "metrics_unmatched": 0,
        "trend_source": 0,
        "ops": 0,
    }
    by_id = {item["id"]: item for item in items}

    agent_item = by_id[f"approval:{seeded['agent_run'].id}"]
    assert agent_item["severity"] == "warn"
    assert agent_item["href"] == "/assistant"
    assert "publish.approve" in agent_item["detail"]

    workflow_item = by_id[f"approval:{seeded['workflow_run'].id}"]
    assert workflow_item["href"] == (
        f"/workflows/{seeded['workflow'].id}/runs/{seeded['workflow_run'].id}"
    )
    assert "确认发布到公众号" in workflow_item["detail"]

    review_item = by_id[f"review:{seeded['review_job'].id}"]
    assert review_item["href"] == "/publish"
    assert "夏日防晒指南" in review_item["detail"]

    failed_item = by_id[f"failure:{seeded['failed_job'].id}"]
    assert failed_item["severity"] == "error"
    assert failed_item["href"] == "/publish"
    # 平台错误文本可能回显凭据，通知里只保留内容与平台信息。
    assert "access_token" not in json.dumps(failed_item, ensure_ascii=False)

    media_item = by_id[f"failure:{seeded['media'].id}"]
    assert media_item["href"] == f"/projects/{seeded['project'].id}"
    assert "ffmpeg" not in media_item["detail"]


async def test_notifications_ignore_other_tenants(client, db_session, tenant_factory):
    other = await tenant_factory(name="另一个租户")
    await _seed(db_session, tenant_id=other.id)

    resp = await client.get("/api/notifications")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["items"] == []
    assert payload["counts"] == {
        "approval": 0,
        "review": 0,
        "failure": 0,
        "topic": 0,
        "metrics_unmatched": 0,
        "trend_source": 0,
        "ops": 0,
    }


async def test_notifications_ignore_stale_failures(client, db_session):
    seeded = await _seed(db_session)
    seeded["failed_job"].updated_at = datetime.now(UTC) - timedelta(days=30)
    seeded["media"].finished_at = datetime.now(UTC) - timedelta(days=30)
    await db_session.commit()

    resp = await client.get("/api/notifications")

    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()["items"]}
    assert f"failure:{seeded['failed_job'].id}" not in ids
    assert f"failure:{seeded['media'].id}" not in ids


async def test_notifications_stream_pushes_snapshot(client, monkeypatch, db_session):
    monkeypatch.setattr(
        live,
        "SessionLocal",
        async_sessionmaker(db_session.bind, expire_on_commit=False),
    )
    seeded = await _seed(db_session)

    async with client.stream(
        "GET", "/api/notifications/stream?frames=1"
    ) as resp:
        assert resp.status_code == 200
        body = "".join([chunk async for chunk in resp.aiter_text()])
    lines = [
        line[len("data: ") :].strip()
        for line in body.splitlines()
        if line.startswith("data: ")
    ]

    assert lines[-1] == "[DONE]"
    payload = json.loads(lines[0])
    assert payload["counts"]["approval"] == 2
    assert {item["id"] for item in payload["items"]} >= {
        f"approval:{seeded['agent_run'].id}",
        f"review:{seeded['review_job'].id}",
    }


async def test_suggested_topics_appear(auth_client, auth_headers, db_session):
    db_session.add(
        TopicIdea(
            tenant_id="00000000-0000-0000-0000-000000000001",
            title="AI 选题建议",
            status="suggested",
        )
    )
    await db_session.commit()
    response = await auth_client.get("/api/notifications", headers=auth_headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["counts"]["topic"] == 1
    assert any(
        item["kind"] == "topic" and item["href"] == "/topics"
        for item in payload["items"]
    )


async def test_suggested_topics_capped(auth_client, auth_headers, db_session):
    db_session.add_all(
        [
            TopicIdea(
                tenant_id="00000000-0000-0000-0000-000000000001",
                title=f"热点选题 {index}",
                status="suggested",
            )
            for index in range(5)
        ]
    )
    await db_session.commit()
    response = await auth_client.get("/api/notifications", headers=auth_headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["counts"]["topic"] == 3
    assert len([item for item in payload["items"] if item["kind"] == "topic"]) == 3


async def test_suggested_topics_ignore_other_tenants_and_stale(
    auth_client, auth_headers, db_session
):
    other = TopicIdea(
        tenant_id="00000000-0000-0000-0000-000000000002",
        title="别人的选题",
        status="suggested",
    )
    stale = TopicIdea(
        tenant_id="00000000-0000-0000-0000-000000000001",
        title="过期选题",
        status="suggested",
        created_at=datetime.now(UTC) - timedelta(days=8),
    )
    db_session.add_all([other, stale])
    await db_session.commit()
    response = await auth_client.get("/api/notifications", headers=auth_headers)
    assert response.status_code == 200
    payload = response.json()
    ids = {item["id"] for item in payload["items"]}
    assert f"topic:{other.id}" not in ids
    assert f"topic:{stale.id}" not in ids
    assert payload["counts"]["topic"] == 0


async def test_notifications_include_unmatched_and_disabled(db_session):
    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.models.publish import PlatformAccount
    from app.services.notifications import collect_notifications

    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            title="未匹配通知文",
            published_at=date(2026, 11, 25),
            metrics={"daily": {}, "totals": {}},
        )
    )
    db_session.add(
        PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="停用号",
            credential_enc="",
            status="active",
            meta={"metrics_capability": "unavailable"},
        )
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    kinds = {item["kind"] for item in feed["items"]}
    assert "metrics_unmatched" in kinds
    assert any(
        item["kind"] == "failure" and item["source"] == "metrics"
        for item in feed["items"]
    )
    assert feed["counts"]["metrics_unmatched"] >= 1


async def test_metrics_failure_item(db_session):
    from app.models.publish import PlatformAccount
    from app.services.notifications import collect_notifications

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="失败号",
        credential_enc="x",
        status="active",
        meta={
            "metrics_last_error": {
                "code": "wechat_ip_not_allowed",
                "at": datetime.now(UTC).isoformat(),
            }
        },
    )
    db_session.add(account)
    await db_session.commit()

    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    item = next(i for i in feed["items"] if i["source"] == "wechat")
    assert item["severity"] == "error"
    assert item["title"] == "公众号数据回收失败"
    assert "白名单" in item["detail"]
    assert item["href"] == "/analytics"
    assert item["id"] == f"failure:{account.id}:wechat_ip_not_allowed"
    assert feed["counts"]["failure"] >= 1


async def test_metrics_failure_item_ignores_stale_and_malformed(db_session):
    from app.models.publish import PlatformAccount
    from app.services.notifications import collect_notifications

    stale = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    db_session.add_all(
        [
            PlatformAccount(
                tenant_id=DEFAULT_TENANT_ID,
                platform="wechat",
                name="过期号",
                credential_enc="x",
                status="active",
                meta={
                    "metrics_last_error": {
                        "code": "wechat_rate_limited",
                        "at": stale,
                    }
                },
            ),
            PlatformAccount(
                tenant_id=DEFAULT_TENANT_ID,
                platform="wechat",
                name="坏时间号",
                credential_enc="x",
                status="active",
                meta={
                    "metrics_last_error": {
                        "code": "wechat_metrics_failed",
                        "at": "not-a-date",
                    }
                },
            ),
        ]
    )
    await db_session.commit()

    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    assert all(item["source"] != "wechat" for item in feed["items"])


async def test_trend_source_failure_notification(db_session):
    from app.models.topic import TrendSourceHealth
    from app.services.notifications import collect_notifications

    db_session.add(
        TrendSourceHealth(platform="weibo", consecutive_failures=3, last_status="fail")
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    items = [item for item in feed["items"] if item["kind"] == "trend_source"]
    assert len(items) == 1
    item = items[0]
    assert item["source"] == "trends"
    assert item["severity"] == "error"
    assert item["title"] == "热榜来源持续失败"
    assert item["detail"] == "微博 · 连续失败 3 次"
    assert item["href"] == "/topics"
    assert item["id"] == "trend_source:weibo"
    assert feed["counts"]["trend_source"] == 1


async def test_trend_source_below_failure_threshold_no_item(db_session):
    from app.models.topic import TrendSourceHealth
    from app.services.notifications import collect_notifications

    db_session.add(
        TrendSourceHealth(platform="zhihu", consecutive_failures=2, last_status="fail")
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    assert feed["counts"]["trend_source"] == 0
    assert all(item["kind"] != "trend_source" for item in feed["items"])


async def test_trend_source_recovered_notification(db_session):
    from app.models.topic import TrendSourceHealth
    from app.services.notifications import collect_notifications

    db_session.add(
        TrendSourceHealth(
            platform="toutiao",
            consecutive_failures=0,
            last_status="ok",
            recovered_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    items = [item for item in feed["items"] if item["kind"] == "trend_source"]
    assert len(items) == 1
    item = items[0]
    assert item["severity"] == "info"
    assert item["title"] == "热榜来源已恢复"
    assert item["detail"] == "头条 · 已恢复抓取"
    assert item["id"] == "trend_source:toutiao:recovered"


async def test_trend_source_stale_recovery_no_item(db_session):
    from app.models.topic import TrendSourceHealth
    from app.services.notifications import collect_notifications

    db_session.add(
        TrendSourceHealth(
            platform="aggregator",
            consecutive_failures=0,
            last_status="ok",
            recovered_at=datetime.now(UTC) - timedelta(hours=25),
        )
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    assert feed["counts"]["trend_source"] == 0
    assert all(item["kind"] != "trend_source" for item in feed["items"])


async def test_ops_notification_requires_platform_admin_and_enabled(
    db_session, monkeypatch, tmp_path
):
    from app.config import get_settings
    from app.services import notifications

    stale = tmp_path / "last-status.json"
    stale.write_text(
        json.dumps(
            {
                "status": "ok",
                "kind": "db",
                "finished_at": "2020-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    enabled = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": stale}
    )
    monkeypatch.setattr(notifications, "get_settings", lambda: enabled)

    feed = await notifications.collect_notifications(
        db_session, DEFAULT_TENANT_ID, include_ops=True
    )
    ops = [item for item in feed["items"] if item["kind"] == "ops"]
    assert len(ops) == 1
    assert ops[0]["severity"] == "error"
    assert ops[0]["title"] == "生产备份未更新"
    assert "超过 26 小时阈值" in ops[0]["detail"]
    assert ops[0]["href"] == "/settings"
    assert feed["counts"]["ops"] == 1

    hidden = await notifications.collect_notifications(db_session, DEFAULT_TENANT_ID)
    assert hidden["counts"]["ops"] == 0

    disabled = get_settings().model_copy(
        update={"backup_check_enabled": False, "backup_status_path": stale}
    )
    monkeypatch.setattr(notifications, "get_settings", lambda: disabled)
    off = await notifications.collect_notifications(
        db_session, DEFAULT_TENANT_ID, include_ops=True
    )
    assert off["counts"]["ops"] == 0


async def test_ops_notification_missing_status_has_created_at(
    db_session, monkeypatch, tmp_path
):
    from app.config import get_settings
    from app.services import notifications

    missing = tmp_path / "last-status.json"
    enabled = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": missing}
    )
    monkeypatch.setattr(notifications, "get_settings", lambda: enabled)

    feed = await notifications.collect_notifications(
        db_session, DEFAULT_TENANT_ID, include_ops=True
    )
    ops = [item for item in feed["items"] if item["kind"] == "ops"]
    assert len(ops) == 1
    assert ops[0]["title"] == "生产备份未更新"
    assert "缺失" in ops[0]["detail"]
    assert ops[0]["created_at"] is not None


def test_finalize_items_keeps_ops_alert_past_limit():
    from app.services import notifications

    now = datetime.now(UTC)
    items = [
        {
            "id": f"topic:{index}",
            "kind": "topic",
            "created_at": (now - timedelta(minutes=index)).isoformat(),
        }
        for index in range(notifications.ITEM_LIMIT + 1)
    ]
    # 备份告警时间很旧，若普通截断会被 31 条更新项挤出。
    items.append(
        {
            "id": "ops:backup",
            "kind": "ops",
            "created_at": (now - timedelta(days=30)).isoformat(),
        }
    )

    feed = notifications._finalize_items(items)

    assert feed["counts"]["ops"] == 1
    assert feed["counts"]["topic"] == notifications.ITEM_LIMIT + 1
    non_ops = [item for item in feed["items"] if item["kind"] != "ops"]
    assert len(non_ops) == notifications.ITEM_LIMIT
    assert any(item["id"] == "ops:backup" for item in feed["items"])
    assert feed["items"][-1]["id"] == "ops:backup"

