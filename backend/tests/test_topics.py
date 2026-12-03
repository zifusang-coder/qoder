import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import get_session
from app.deps import get_current_user
from app.main import app
from app.models.audit import AuditLog
from app.models.profile import Profile
from app.models.topic import TopicIdea, TrendItem, TrendSourceHealth, TrendWatch
from app.models.user import User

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


async def test_patch_topic_title_and_validation(auth_client, auth_headers):
    created = await auth_client.post(
        "/api/topics",
        json={"title": "原标题", "angle": "原角度"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    topic_id = created.json()["id"]

    patched = await auth_client.patch(
        f"/api/topics/{topic_id}",
        json={"title": "  新标题  ", "angle": " 新角度 ", "status": "archived"},
        headers=auth_headers,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["title"] == "新标题"
    assert body["angle"] == "新角度"
    assert body["status"] == "archived"

    blank = await auth_client.patch(
        f"/api/topics/{topic_id}", json={"title": "   "}, headers=auth_headers
    )
    assert blank.status_code == 422, blank.text

    too_long = await auth_client.patch(
        f"/api/topics/{topic_id}",
        json={"title": "长" * 301},
        headers=auth_headers,
    )
    assert too_long.status_code == 422, too_long.text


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


@asynccontextmanager
async def _role_client(db_session, role: str):
    fake = User(
        id=uuid.uuid4(),
        tenant_id="00000000-0000-0000-0000-000000000001",
        email=f"{role}-trends@local",
        password_hash="x",
        display_name=role,
        role=role,
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    app.dependency_overrides[get_current_user] = lambda: fake
    app.dependency_overrides[get_session] = lambda: db_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        (0, "normal"),
        (1, "degraded"),
        (2, "degraded"),
        (3, "failed"),
        (7, "failed"),
    ],
)
def test_source_status_maps_failure_counts(failures, expected):
    from app.api.topics import source_status

    assert source_status(failures) == expected


async def test_trends_sources_reports_health_by_failures(
    auth_client, auth_headers, db_session
):
    success_at = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    db_session.add(
        TrendSourceHealth(
            platform="weibo",
            consecutive_failures=0,
            last_status="ok",
            last_error_code="",
            last_success_at=success_at,
        )
    )
    db_session.add(
        TrendSourceHealth(
            platform="zhihu",
            consecutive_failures=2,
            last_status="failed",
            last_error_code="HTTPStatusError:403",
            last_success_at=success_at,
        )
    )
    db_session.add(
        TrendSourceHealth(
            platform="toutiao",
            consecutive_failures=3,
            last_status="failed",
            last_error_code="ConnectError",
        )
    )
    await db_session.commit()

    response = await auth_client.get("/api/trends/sources", headers=auth_headers)
    assert response.status_code == 200, response.text
    items = {row["platform"]: row for row in response.json()["items"]}
    assert set(items) == {"weibo", "zhihu", "toutiao"}

    assert items["weibo"]["status"] == "normal"
    assert items["weibo"]["consecutive_failures"] == 0
    assert datetime.fromisoformat(items["weibo"]["last_success_at"]) == success_at
    assert items["weibo"]["last_error_code"] == ""

    assert items["zhihu"]["status"] == "degraded"
    assert items["zhihu"]["consecutive_failures"] == 2
    assert items["zhihu"]["last_error_code"] == "HTTPStatusError:403"

    assert items["toutiao"]["status"] == "failed"
    assert items["toutiao"]["consecutive_failures"] == 3
    assert items["toutiao"]["last_error_code"] == "ConnectError"
    assert items["toutiao"]["last_success_at"] is None


async def test_trends_sources_unknown_without_health_rows(
    auth_client, auth_headers
):
    response = await auth_client.get("/api/trends/sources", headers=auth_headers)
    assert response.status_code == 200, response.text
    items = {row["platform"]: row for row in response.json()["items"]}
    assert set(items) == {"weibo", "zhihu", "toutiao"}
    for row in items.values():
        assert row["status"] == "unknown"
        assert row["consecutive_failures"] == 0
        assert row["last_success_at"] is None
        assert row["last_error_code"] == ""


async def test_trends_sources_viewer_can_read(db_session):
    async with _role_client(db_session, "viewer") as client:
        response = await client.get("/api/trends/sources")
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 3


async def test_trends_sources_excludes_aggregator_when_unconfigured(
    auth_client, auth_headers, monkeypatch
):
    # 未配置 trends_aggregator_url：/trends/sources 不返回 aggregator 源
    from types import SimpleNamespace

    from app.api import topics as topics_module

    monkeypatch.setattr(
        topics_module, "get_settings", lambda: SimpleNamespace(trends_aggregator_url="")
    )
    response = await auth_client.get("/api/trends/sources", headers=auth_headers)
    assert response.status_code == 200, response.text
    items = {row["platform"]: row for row in response.json()["items"]}
    assert set(items) == {"weibo", "zhihu", "toutiao"}


async def test_trends_sources_includes_aggregator_when_configured(
    auth_client, auth_headers, monkeypatch
):
    # 配置 trends_aggregator_url 后多返回 aggregator 源；无健康度行时状态 unknown
    from types import SimpleNamespace

    from app.api import topics as topics_module

    monkeypatch.setattr(
        topics_module,
        "get_settings",
        lambda: SimpleNamespace(trends_aggregator_url="https://agg.example.com/hot"),
    )
    response = await auth_client.get("/api/trends/sources", headers=auth_headers)
    assert response.status_code == 200, response.text
    items = {row["platform"]: row for row in response.json()["items"]}
    assert set(items) == {"weibo", "zhihu", "toutiao", "aggregator"}
    assert items["aggregator"]["status"] == "unknown"
    assert items["aggregator"]["consecutive_failures"] == 0
    assert items["aggregator"]["last_success_at"] is None
    assert items["aggregator"]["last_error_code"] == ""
