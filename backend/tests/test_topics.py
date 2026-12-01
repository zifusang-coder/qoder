from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.audit import AuditLog
from app.models.profile import Profile
from app.models.topic import TopicIdea, TrendItem, TrendWatch

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"


async def test_trend_item_unique_platform_external_id(db_session):
    first = TrendItem(
        platform="weibo",
        external_id="hot-1",
        title="热榜第一条",
        fetched_at=datetime.now(UTC),
    )
    db_session.add(first)
    await db_session.commit()

    db_session.add(
        TrendItem(
            platform="weibo",
            external_id="hot-1",
            title="重复",
            fetched_at=datetime.now(UTC),
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_topic_idea_status_default(db_session, tenant_factory):
    tenant = await tenant_factory()
    idea = TopicIdea(tenant_id=tenant.id, title="AI 选题")
    db_session.add(idea)
    await db_session.commit()
    await db_session.refresh(idea)
    assert idea.status == "suggested"
    assert idea.angle == ""


async def test_watch_crud_and_isolation(auth_client, auth_headers, db_session):
    created = await auth_client.post(
        "/api/trends/watches",
        json={"keyword": "AI", "platform": "", "min_heat": 0},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    watch_id = created.json()["id"]

    db_session.add(
        TrendWatch(tenant_id=OTHER_TENANT, keyword="别人的关键词", platform="", min_heat=0)
    )
    await db_session.commit()

    listed = await auth_client.get("/api/trends/watches", headers=auth_headers)
    assert listed.status_code == 200
    assert [row["keyword"] for row in listed.json()["items"]] == ["AI"]

    deleted = await auth_client.delete(
        f"/api/trends/watches/{watch_id}", headers=auth_headers
    )
    assert deleted.status_code == 204


async def test_topics_crud_and_promote(auth_client, auth_headers, db_session):
    db_session.add(
        TopicIdea(tenant_id="00000000-0000-0000-0000-000000000001", title="隔离选题")
    )
    db_session.add(TopicIdea(tenant_id=OTHER_TENANT, title="他人选题"))
    await db_session.commit()

    listed = await auth_client.get("/api/topics", headers=auth_headers)
    assert [row["title"] for row in listed.json()["items"]] == ["隔离选题"]

    created = await auth_client.post(
        "/api/topics",
        json={"title": "AI 写作工具盘点", "angle": "对比三条路线"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    topic_id = created.json()["id"]

    promoted = await auth_client.post(
        f"/api/topics/{topic_id}/promote", headers=auth_headers
    )
    assert promoted.status_code == 200, promoted.text
    payload = promoted.json()
    project = await auth_client.get(
        f"/api/projects/{payload['project_id']}", headers=auth_headers
    )
    assert project.status_code == 200
    assert project.json()["title"] == "AI 写作工具盘点"

    patched = await auth_client.patch(
        f"/api/topics/{topic_id}", json={"status": "archived"}, headers=auth_headers
    )
    assert patched.json()["status"] == "archived"

    removed = await auth_client.delete(
        f"/api/topics/{topic_id}", headers=auth_headers
    )
    assert removed.status_code == 204


async def test_trends_viewer_reads_recent_items(auth_client, auth_headers, db_session):
    db_session.add(
        TrendItem(
            platform="weibo",
            external_id="weibo:viewer",
            title="AI 热点",
            fetched_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    response = await auth_client.get("/api/trends?hours=24", headers=auth_headers)
    assert response.status_code == 200
    assert [item["title"] for item in response.json()["items"]] == ["AI 热点"]
    assert response.json()["items"][0]["matched"] is False


async def test_watch_duplicate_returns_already_exists(auth_client, auth_headers):
    payload = {"keyword": "AI", "platform": "weibo", "min_heat": 0}
    first = await auth_client.post(
        "/api/trends/watches", json=payload, headers=auth_headers
    )
    assert first.status_code == 201, first.text

    again = await auth_client.post(
        "/api/trends/watches", json=payload, headers=auth_headers
    )
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "already_exists"


async def test_malformed_uuid_returns_404(auth_client, auth_headers):
    deleted = await auth_client.delete(
        "/api/trends/watches/not-a-uuid", headers=auth_headers
    )
    assert deleted.status_code == 404, deleted.text
    assert deleted.json()["code"] == "not_found"

    promoted = await auth_client.post(
        "/api/topics/not-a-uuid/promote", headers=auth_headers
    )
    assert promoted.status_code == 404, promoted.text
    assert promoted.json()["code"] == "not_found"


async def test_create_topic_rejects_cross_tenant_profile(
    auth_client, auth_headers, db_session
):
    profile = Profile(tenant_id=OTHER_TENANT, name="他人画像")
    db_session.add(profile)
    await db_session.commit()

    response = await auth_client.post(
        "/api/topics",
        json={"title": "借他人画像", "profile_id": str(profile.id)},
        headers=auth_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "not_found"


async def test_cross_tenant_topic_mutation_returns_404(
    auth_client, auth_headers, db_session
):
    other = TopicIdea(tenant_id=OTHER_TENANT, title="他人选题")
    db_session.add(other)
    await db_session.commit()

    patched = await auth_client.patch(
        f"/api/topics/{other.id}", json={"status": "archived"}, headers=auth_headers
    )
    assert patched.status_code == 404, patched.text

    promoted = await auth_client.post(
        f"/api/topics/{other.id}/promote", headers=auth_headers
    )
    assert promoted.status_code == 404, promoted.text

    removed = await auth_client.delete(
        f"/api/topics/{other.id}", headers=auth_headers
    )
    assert removed.status_code == 404, removed.text


async def test_create_topic_persists_audit_row(auth_client, auth_headers, db_session):
    created = await auth_client.post(
        "/api/topics",
        json={"title": "审计落库选题", "angle": "验证 topic.create 写入"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    topic_id = created.json()["id"]

    rows = (
        await db_session.execute(
            select(AuditLog).where(
                AuditLog.action == "topic.create",
                AuditLog.resource_id == topic_id,
            )
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "success"


async def test_promote_truncates_long_title(auth_client, auth_headers):
    long_title = "长" * 250
    created = await auth_client.post(
        "/api/topics", json={"title": long_title}, headers=auth_headers
    )
    assert created.status_code == 201, created.text
    topic_id = created.json()["id"]

    promoted = await auth_client.post(
        f"/api/topics/{topic_id}/promote", headers=auth_headers
    )
    assert promoted.status_code == 200, promoted.text

    project = await auth_client.get(
        f"/api/projects/{promoted.json()['project_id']}", headers=auth_headers
    )
    assert project.status_code == 200, project.text
    assert len(project.json()["title"]) == 200
