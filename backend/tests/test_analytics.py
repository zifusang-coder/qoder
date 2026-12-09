import json
import uuid
from datetime import date, timedelta

import respx
from httpx import Response
from sqlalchemy import func, select

from app.api.analytics import MAX_CSV_BYTES
from app.config import DEFAULT_TENANT_ID
from app.deps import get_current_user
from app.main import app
from app.models.analytics import AnalyticsSnapshot
from app.models.project import Content, Project
from app.models.publish import PublishJob
from app.models.user import User
from app.services.analytics import latest_snapshots

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"
HEADER = (
    "content_id,platform,captured_at,views,likes,comments,shares,saves,"
    "followers_delta"
)


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


def _row(
    content_id,
    *,
    platform: str = "wechat",
    captured_at: str = "2026-10-01",
    views: int = 0,
    likes: int = 0,
    comments: int = 0,
    shares: int = 0,
    saves: int = 0,
    followers_delta: int = 0,
) -> str:
    return (
        f"{content_id},{platform},{captured_at},{views},{likes},{comments},"
        f"{shares},{saves},{followers_delta}"
    )


async def _create_content(client, *, title="数据内容", platform="wechat"):
    project = await client.post(
        "/api/projects", json={"title": f"数据项目-{uuid.uuid4().hex[:6]}"}
    )
    assert project.status_code == 201
    project_id = project.json()["id"]
    content = await client.post(
        f"/api/projects/{project_id}/contents",
        json={"platform": platform, "title": title},
    )
    assert content.status_code == 201
    return project_id, content.json()["id"]


async def _import(client, data: bytes):
    return await client.post(
        "/api/analytics/import",
        files={"file": ("analytics.csv", data, "text/csv")},
    )


async def _snapshot_count(db_session) -> int:
    return (
        await db_session.execute(
            select(func.count()).select_from(AnalyticsSnapshot)
        )
    ).scalar_one()


async def _get_overview(client, project_id):
    response = await client.get(
        "/api/analytics/overview", params={"project_id": project_id}
    )
    assert response.status_code == 200
    return response.json()


async def test_import_and_overview_is_idempotent(client, db_session):
    project_id, content_id = await _create_content(client)
    data = _csv(
        _row(
            content_id,
            captured_at="2026-10-01",
            views=1000,
            likes=100,
            comments=10,
            shares=5,
            saves=5,
            followers_delta=3,
        )
    )

    first = await _import(client, data)
    assert first.status_code == 200
    assert first.json() == {"upserted": 1, "errors": []}

    overview = await _get_overview(client, project_id)
    assert len(overview["items"]) == 1
    item = overview["items"][0]
    assert item["content_id"] == content_id
    assert item["title"] == "数据内容"
    assert item["platform"] == "wechat"
    assert item["has_data"] is True
    assert item["captured_at"] == "2026-10-01"
    assert item["views"] == 1000
    assert item["followers_delta"] == 3
    assert overview["totals"] == {
        "views": 1000,
        "likes": 100,
        "comments": 10,
        "shares": 5,
        "saves": 5,
        "followers_delta": 3,
    }
    assert overview["engagement_rate"] == 0.12

    second = await _import(client, data)
    assert second.status_code == 200
    assert second.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 1

    after = await _get_overview(client, project_id)
    assert after["totals"] == overview["totals"]


async def test_import_updates_existing_row(client, db_session):
    project_id, content_id = await _create_content(client)
    await _import(client, _csv(_row(content_id, views=100, likes=10)))
    assert await _snapshot_count(db_session) == 1

    response = await _import(client, _csv(_row(content_id, views=200, likes=20)))
    assert response.status_code == 200
    assert response.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 1

    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 200
    assert overview["items"][0]["likes"] == 20
    assert overview["totals"]["views"] == 200


async def test_overview_uses_latest_snapshot_per_content(client, db_session):
    project_id, content_id = await _create_content(client)
    await _import(
        client,
        _csv(
            _row(content_id, captured_at="2026-10-01", views=100, likes=1),
            _row(content_id, captured_at="2026-10-03", views=300, likes=3),
        ),
    )
    assert await _snapshot_count(db_session) == 2

    overview = await _get_overview(client, project_id)
    assert len(overview["items"]) == 1
    assert overview["items"][0]["captured_at"] == "2026-10-03"
    assert overview["items"][0]["views"] == 300
    assert overview["totals"]["views"] == 300
    assert overview["totals"]["likes"] == 3


async def test_invalid_rows_are_skipped(client, db_session):
    project_id, content_id = await _create_content(client)
    unknown_id = uuid.uuid4()
    data = _csv(
        _row(unknown_id, captured_at="2026-10-02", views=9),
        "not-a-uuid,wechat,2026-10-03,9,0,0,0,0,0",
        _row(content_id, captured_at="2026/10/04", views=9),
        _row(content_id, captured_at="2026-10-05", views=-1),
        f"{content_id},wechat,2026-10-06,1,abc,0,0,0,0",
        _row(content_id, captured_at="2026-10-07", views=10, likes=1),
    )

    response = await _import(client, data)
    assert response.status_code == 200
    body = response.json()
    assert body["upserted"] == 1
    assert body["errors"] == [
        "第 2 行：内容不存在或不属于当前租户",
        "第 3 行：内容不存在或不属于当前租户",
        "第 4 行：日期格式应为 YYYY-MM-DD",
        "第 5 行：views 必须是非负整数",
        "第 6 行：likes 必须是非负整数",
    ]

    assert await _snapshot_count(db_session) == 1
    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.captured_at == date(2026, 10, 7)
    assert snapshot.views == 10
    overview = await _get_overview(client, project_id)
    assert overview["totals"]["views"] == 10


async def test_invalid_csv_inputs(client, db_session):
    missing = await _import(
        client, b"content_id,platform\nabc,wechat\n"
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "invalid_csv"
    assert "captured_at" in missing.json()["message"]

    broken_utf8 = await _import(
        client, b"content_id,platform,captured_at\n\xff\xfe,wechat,2026-10-01\n"
    )
    assert broken_utf8.status_code == 422
    assert broken_utf8.json()["code"] == "invalid_csv"

    empty = await _import(client, b"")
    assert empty.status_code == 422
    assert empty.json()["code"] == "invalid_csv"

    header_only = await _import(client, (HEADER + "\n").encode())
    assert header_only.status_code == 200
    assert header_only.json() == {"upserted": 0, "errors": []}
    assert await _snapshot_count(db_session) == 0


def test_max_csv_bytes_constant():
    assert MAX_CSV_BYTES == 5 * 1024 * 1024


async def test_rejects_large_file(client, db_session):
    padding = "x" * (5 * 1024 * 1024 + 1)
    data = (
        f"content_id,platform,captured_at,pad\n"
        f"{uuid.uuid4()},wechat,2026-10-01,{padding}\n"
    ).encode()

    response = await _import(client, data)
    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    assert await _snapshot_count(db_session) == 0


async def test_tenant_isolation(client, db_session):
    other_project_id = uuid.uuid4()
    other_content_id = uuid.uuid4()
    db_session.add(
        Project(id=other_project_id, tenant_id=OTHER_TENANT, title="其他租户项目")
    )
    await db_session.flush()
    db_session.add(
        Content(
            id=other_content_id,
            tenant_id=OTHER_TENANT,
            project_id=other_project_id,
            platform="wechat",
        )
    )
    await db_session.commit()

    response = await _import(
        client, _csv(_row(other_content_id, captured_at="2026-10-01", views=5))
    )
    assert response.status_code == 200
    body = response.json()
    assert body["upserted"] == 0
    assert body["errors"] == ["第 2 行：内容不存在或不属于当前租户"]
    assert await _snapshot_count(db_session) == 0

    overview = await client.get(
        "/api/analytics/overview", params={"project_id": other_project_id}
    )
    assert overview.status_code == 404
    assert overview.json()["code"] == "not_found"


async def test_overview_without_snapshot(client, db_session):
    project_id, with_data_id = await _create_content(client, title="有数据")
    empty = await client.post(
        f"/api/projects/{project_id}/contents",
        json={"platform": "zhihu", "title": "无数据"},
    )
    assert empty.status_code == 201
    empty_id = empty.json()["id"]

    await _import(
        client,
        _csv(
            _row(
                with_data_id,
                captured_at="2026-10-01",
                views=50,
                likes=5,
                saves=1,
            )
        ),
    )

    overview = await _get_overview(client, project_id)
    items = {item["content_id"]: item for item in overview["items"]}
    assert len(items) == 2

    filled = items[with_data_id]
    assert filled["has_data"] is True
    assert filled["views"] == 50

    blank = items[empty_id]
    assert blank["has_data"] is False
    assert blank["captured_at"] is None
    assert blank["platform"] == "zhihu"
    assert blank["views"] == 0
    assert blank["likes"] == 0
    assert blank["followers_delta"] == 0

    assert overview["totals"]["views"] == 50
    assert overview["totals"]["likes"] == 5
    assert overview["totals"]["saves"] == 1
    assert overview["engagement_rate"] == 0.12


async def test_overview_project_lookup(client, db_session):
    missing = await client.get(
        "/api/analytics/overview", params={"project_id": uuid.uuid4()}
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    malformed = await client.get(
        "/api/analytics/overview", params={"project_id": "not-a-uuid"}
    )
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "validation_error"


async def test_bom_extra_columns_and_duplicate_rows(client, db_session):
    project_id, content_id = await _create_content(client)
    header = HEADER + ",note"
    first_row = f"{content_id},,2026-10-01,10,1,0,0,0,0,第一条"
    second_row = f"{content_id},wechat,2026-10-01,20,2,0,0,0,0,第二条"
    data = ("\ufeff" + header + "\n" + first_row + "\n" + second_row + "\n").encode(
        "utf-8"
    )

    response = await _import(client, data)
    assert response.status_code == 200
    assert response.json() == {"upserted": 2, "errors": []}
    assert await _snapshot_count(db_session) == 1

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.platform == "wechat"
    assert snapshot.views == 20
    assert snapshot.raw["note"] == "第二条"

    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 20


async def test_oversized_header_returns_422(client, db_session):
    data = (
        "content_id," + "x" * 200_000 + ",platform,captured_at\n"
        f"{uuid.uuid4()},wechat,2026-10-01\n"
    ).encode()

    response = await _import(client, data)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_csv"
    assert body["message"] == "CSV 格式错误"
    assert await _snapshot_count(db_session) == 0


async def test_oversized_data_field_rolls_back(client, db_session):
    _project_id, content_id = await _create_content(client)
    data = (
        HEADER + "\n"
        + _row(content_id, captured_at="2026-10-01", views=5) + "\n"
        + f"{content_id},wechat,2026-10-02,{'9' * 200_000},0,0,0,0,0\n"
    ).encode()

    response = await _import(client, data)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_csv"
    assert await _snapshot_count(db_session) == 0


async def test_metric_overflow_is_row_error(client, db_session):
    project_id, content_id = await _create_content(client)
    upper = 2**63 - 1
    data = _csv(
        _row(content_id, captured_at="2026-10-01", views=10**30),
        _row(content_id, captured_at="2026-10-02", views=2**63),
        f"{content_id},wechat,2026-10-03,1,{'9' * 5000},0,0,0,0",
        _row(content_id, captured_at="2026-10-04", views=upper, likes=1),
    )

    response = await _import(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "upserted": 1,
        "errors": [
            "第 2 行：views 数值过大",
            "第 3 行：views 数值过大",
            "第 4 行：likes 数值过大",
        ],
    }

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.views == upper
    assert snapshot.id is not None
    assert snapshot.tenant_id == DEFAULT_TENANT_ID
    assert snapshot.created_at is not None
    assert snapshot.updated_at is not None

    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == upper


async def test_iso_week_and_non_padded_dates_rejected(client, db_session):
    project_id, content_id = await _create_content(client)
    data = _csv(
        _row(content_id, captured_at="2026-W01-1", views=1),
        _row(content_id, captured_at="2026-1-01", views=1),
        _row(content_id, captured_at="２０２６-10-01", views=1),
        _row(content_id, captured_at="2026-10-01", views=7),
    )

    response = await _import(client, data)
    assert response.status_code == 200
    body = response.json()
    assert body["upserted"] == 1
    assert body["errors"] == [
        "第 2 行：日期格式应为 YYYY-MM-DD",
        "第 3 行：日期格式应为 YYYY-MM-DD",
        "第 4 行：日期格式应为 YYYY-MM-DD",
    ]

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.captured_at == date(2026, 10, 1)
    assert snapshot.views == 7
    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 7


async def test_metric_values_must_be_ascii_digits(client, db_session):
    project_id, content_id = await _create_content(client)
    data = _csv(
        _row(content_id, captured_at="2026-10-01", views="+5"),
        _row(content_id, captured_at="2026-10-02", likes="1_000"),
        _row(content_id, captured_at="2026-10-03", comments="1.5"),
        _row(content_id, captured_at="2026-10-04", shares="٥"),
        f"{content_id},wechat,2026-10-05,,,,,,,",
    )

    response = await _import(client, data)
    assert response.status_code == 200
    body = response.json()
    assert body["upserted"] == 1
    assert body["errors"] == [
        "第 2 行：views 必须是非负整数",
        "第 3 行：likes 必须是非负整数",
        "第 4 行：comments 必须是非负整数",
        "第 5 行：shares 必须是非负整数",
    ]

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.captured_at == date(2026, 10, 5)
    for field in (
        "views",
        "likes",
        "comments",
        "shares",
        "saves",
        "followers_delta",
    ):
        assert getattr(snapshot, field) == 0
    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 0


async def test_duplicate_headers_rejected(client, db_session):
    data = (HEADER + ", views\n").encode()

    response = await _import(client, data)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_csv"
    assert "views" in body["message"]
    assert "重复" in body["message"]
    assert await _snapshot_count(db_session) == 0


async def test_platform_mismatch_is_row_error(client, db_session):
    project_id, content_id = await _create_content(client)
    data = _csv(
        _row(content_id, platform="zhihu", captured_at="2026-10-01", views=5),
        _row(content_id, platform="", captured_at="2026-10-02", views=9),
    )

    response = await _import(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "upserted": 1,
        "errors": ["第 2 行：平台与内容不一致"],
    }

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.platform == "wechat"
    assert snapshot.views == 9
    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 9


async def test_nul_and_control_chars_rejected(client, db_session):
    project_id, content_id = await _create_content(client)
    header = HEADER + ",note"
    data = _csv(
        f"{content_id},wechat\x00,2026-10-01,5,0,0,0,0,0,",
        f"{content_id},wechat,2026-10-02,6,0,0,0,0,0,ok\x00",
        f"{content_id},wechat\x01,2026-10-03,7,0,0,0,0,0,",
        f"{content_id},wechat,2026-10-04,8,0,0,0,0,0,ok",
        header=header,
    )

    response = await _import(client, data)
    assert response.status_code == 200
    assert response.json() == {
        "upserted": 1,
        "errors": [
            "第 2 行：字段包含 NUL 字符",
            "第 3 行：字段包含 NUL 字符",
            "第 4 行：platform 包含非法控制字符",
        ],
    }

    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalar_one()
    assert snapshot.captured_at == date(2026, 10, 4)
    assert snapshot.views == 8
    assert snapshot.raw["note"] == "ok"
    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["views"] == 8


async def test_error_list_capped_at_100(client, db_session):
    rows = [
        f"{uuid.uuid4()},wechat,2026-10-01,1,0,0,0,0,0" for _ in range(101)
    ]

    response = await _import(client, _csv(*rows))
    assert response.status_code == 200
    body = response.json()
    assert body["upserted"] == 0
    assert len(body["errors"]) == 100
    assert body["errors"][0] == "第 2 行：内容不存在或不属于当前租户"
    assert body["errors"][-1] == "第 101 行：内容不存在或不属于当前租户"
    assert await _snapshot_count(db_session) == 0


async def test_overview_empty_project(client, db_session):
    project = await client.post("/api/projects", json={"title": "空数据项目"})
    assert project.status_code == 201
    project_id = project.json()["id"]

    overview = await _get_overview(client, project_id)
    assert overview["items"] == []
    assert overview["totals"] == {
        "views": 0,
        "likes": 0,
        "comments": 0,
        "shares": 0,
        "saves": 0,
        "followers_delta": 0,
    }
    assert overview["engagement_rate"] == 0.0


async def test_content_deletion_cascades_snapshots(client, db_session):
    _project_id, content_id = await _create_content(client)
    response = await _import(client, _csv(_row(content_id, views=5)))
    assert response.status_code == 200
    assert await _snapshot_count(db_session) == 1

    content = (
        await db_session.execute(
            select(Content).where(Content.id == uuid.UUID(content_id))
        )
    ).scalar_one()
    await db_session.delete(content)
    await db_session.commit()
    assert await _snapshot_count(db_session) == 0


async def test_overview_loads_only_latest_snapshot_per_content(
    client, db_session
):
    project_id, content_id = await _create_content(client)
    start = date(2026, 1, 1)
    rows = [
        _row(
            content_id,
            captured_at=(start + timedelta(days=offset)).isoformat(),
            views=100 + offset,
            likes=1,
        )
        for offset in range(120)
    ]

    response = await _import(client, _csv(*rows))
    assert response.status_code == 200
    assert response.json() == {"upserted": 120, "errors": []}
    assert await _snapshot_count(db_session) == 120

    latest = await latest_snapshots(
        db_session, DEFAULT_TENANT_ID, [uuid.UUID(content_id)]
    )
    assert len(latest) == 1
    assert latest[uuid.UUID(content_id)].views == 219

    overview = await _get_overview(client, project_id)
    assert overview["items"][0]["captured_at"] == "2026-04-30"
    assert overview["items"][0]["views"] == 219
    assert overview["totals"]["views"] == 219
    assert overview["totals"]["likes"] == 1


async def test_rejects_declared_oversized_upload(client, db_session):
    data = b"x" * (6 * 1024 * 1024 + 1)

    response = await _import(client, data)
    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    assert await _snapshot_count(db_session) == 0


def _profile_payload(**overrides):
    payload = {
        "name": f"模板-{uuid.uuid4().hex[:6]}",
        "platform": "wechat",
        "mappings": {
            "content_id": "内容ID",
            "captured_at": "日期",
            "views": "阅读",
        },
    }
    payload.update(overrides)
    return payload


async def test_import_profile_crud_and_default_switch(client):
    created = await client.post("/api/analytics/import-profiles", json=_profile_payload(is_default=True))
    assert created.status_code == 201, created.text
    first = created.json()
    assert first["mappings"]["views"] == "阅读"
    assert first["is_default"] is True

    second = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(is_default=True),
    )
    assert second.status_code == 201, second.text

    listed = (await client.get("/api/analytics/import-profiles")).json()
    defaults = [row for row in listed if row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == second.json()["id"]

    patched = await client.patch(
        f"/api/analytics/import-profiles/{second.json()['id']}",
        json={"name": "改名后的模板"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "改名后的模板"

    removed = await client.delete(
        f"/api/analytics/import-profiles/{first['id']}"
    )
    assert removed.status_code == 204
    remaining = (await client.get("/api/analytics/import-profiles")).json()
    assert all(row["id"] != first["id"] for row in remaining)


async def test_import_profile_validation(client):
    bad_target = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(mappings={"heat": "热度"}),
    )
    assert bad_target.status_code == 422
    assert bad_target.json()["code"] == "invalid_mappings"

    missing_date = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(mappings={"content_id": "内容ID"}),
    )
    assert missing_date.status_code == 422

    duplicate_name = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(name="重复模板"),
    )
    assert duplicate_name.status_code == 201
    again = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(name="重复模板"),
    )
    assert again.status_code == 409
    assert again.json()["code"] == "import_profile_conflict"


async def test_import_profile_permissions_and_isolation(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    editor = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="editor@local",
        password_hash="x",
        display_name="Editor",
        role="editor",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    other = User(
        id=uuid.uuid4(),
        tenant_id=OTHER_TENANT,
        email="other@local",
        password_hash="x",
        display_name="Other",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add_all([viewer, editor, other])
    await db_session.commit()

    app.dependency_overrides[get_current_user] = lambda: viewer
    assert (await client.get("/api/analytics/import-profiles")).status_code == 200
    forbidden = await client.post("/api/analytics/import-profiles", json=_profile_payload())
    assert forbidden.status_code == 403
    forbidden_patch = await client.patch(
        f"/api/analytics/import-profiles/{uuid.uuid4()}", json={"name": "越权"}
    )
    assert forbidden_patch.status_code == 403
    forbidden_delete = await client.delete(
        f"/api/analytics/import-profiles/{uuid.uuid4()}"
    )
    assert forbidden_delete.status_code == 403

    app.dependency_overrides[get_current_user] = lambda: editor
    created = await client.post("/api/analytics/import-profiles", json=_profile_payload())
    assert created.status_code == 201
    profile_id = created.json()["id"]

    app.dependency_overrides[get_current_user] = lambda: other
    assert (await client.get("/api/analytics/import-profiles")).json() == []
    missing = await client.patch(
        f"/api/analytics/import-profiles/{profile_id}", json={"name": "跨租户"}
    )
    assert missing.status_code == 404
    missing_delete = await client.delete(
        f"/api/analytics/import-profiles/{profile_id}"
    )
    assert missing_delete.status_code == 404


async def test_import_profile_persists_when_audit_fails(
    client, db_session, monkeypatch
):
    async def boom(*args, **kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr("app.services.audit.record", boom)
    created = await client.post(
        "/api/analytics/import-profiles", json=_profile_payload()
    )
    assert created.status_code == 201, created.text
    # 测试共享同一个 session，请求结束后不会自动提交；显式回滚丢掉
    # 未提交写入，只有真正 commit 过的业务写才能留存。
    await db_session.rollback()
    listed = (await client.get("/api/analytics/import-profiles")).json()
    assert any(row["id"] == created.json()["id"] for row in listed)


PROFILE_HEADER = "文章ID,发布日期,阅读量,点赞数"


def _profile_csv(*rows: str, header: str = PROFILE_HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


async def _create_profile(client, mappings):
    resp = await client.post(
        "/api/analytics/import-profiles",
        json={
            "name": f"映射-{uuid.uuid4().hex[:6]}",
            "platform": "wechat",
            "mappings": mappings,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _create_published_content(
    client, db_session, *, title="公众号文章", external_id="wx-001"
):
    project_id, content_id = await _create_content(client, title=title)
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=uuid.UUID(content_id),
        content_version=1,
        platform="wechat",
        status="published",
        idempotency_key=uuid.uuid4().hex,
        external_id=external_id,
    )
    db_session.add(job)
    await db_session.commit()
    return project_id, content_id


async def test_preview_does_not_write_then_import_with_profile(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {
            "content_id": "文章ID",
            "captured_at": "发布日期",
            "views": "阅读量",
            "likes": "点赞数",
        },
    )
    data = _profile_csv(f"{content_id},2026-11-01,100,5")

    preview = await client.post(
        f"/api/analytics/import/preview?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["rows_total"] == 1
    assert body["rows_valid"] == 1
    assert body["rows_invalid"] == 0
    assert body["errors"] == []
    assert body["sample"][0]["views"] == "100"
    assert await _snapshot_count(db_session) == 0

    imported = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json() == {"upserted": 1, "errors": []}


async def test_profile_resolution_by_external_id_then_title(client, db_session):
    project_id, content_id = await _create_published_content(
        client, db_session, title="唯一标题", external_id="wx-777"
    )
    ext_profile = await _create_profile(
        client,
        {"external_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    ext_data = _profile_csv("wx-777,2026-11-02,200")
    ext_import = await client.post(
        f"/api/analytics/import?profile_id={ext_profile}",
        files={"file": ("a.csv", ext_data, "text/csv")},
    )
    assert ext_import.json() == {"upserted": 1, "errors": []}

    title_profile = await _create_profile(
        client,
        {"title": "标题", "captured_at": "发布日期", "views": "阅读量"},
    )
    title_data = "标题,发布日期,阅读量\n唯一标题,2026-11-03,300\n".encode()
    title_import = await client.post(
        f"/api/analytics/import?profile_id={title_profile}",
        files={"file": ("a.csv", title_data, "text/csv")},
    )
    assert title_import.json() == {"upserted": 1, "errors": []}

    overview = await _get_overview(client, project_id)
    item = next(row for row in overview["items"] if row["content_id"] == content_id)
    assert item["views"] == 300


async def test_ambiguous_title_reports_missing_content(client):
    await _create_content(client, title="同名标题")
    await _create_content(client, title="同名标题")
    profile_id = await _create_profile(
        client,
        {"title": "标题", "captured_at": "发布日期", "views": "阅读量"},
    )
    data = "标题,发布日期,阅读量\n同名标题,2026-11-04,1\n".encode()
    resp = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert resp.status_code == 200
    assert resp.json()["upserted"] == 0
    assert resp.json()["errors"] == ["第 2 行：找不到对应内容"]


async def test_dry_run_and_missing_mapping_column(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {"content_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    data = _profile_csv(f"{content_id},2026-11-05,9")

    dry = await client.post(
        f"/api/analytics/import?profile_id={profile_id}&dry_run=true",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert dry.status_code == 200
    assert dry.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 0

    wrong = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("b.csv", b"ID,Date\n1,2026-11-05\n", "text/csv")},
    )
    assert wrong.status_code == 422
    assert wrong.json()["code"] == "invalid_csv"
    assert "映射列" in wrong.json()["message"]


async def test_dry_run_without_profile_does_not_write(client, db_session):
    _, content_id = await _create_content(client)
    data = _csv(_row(content_id, captured_at="2026-11-05", views=9))

    dry = await client.post(
        "/api/analytics/import?dry_run=true",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert dry.status_code == 200
    assert dry.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 0

    broken = _csv(_row(content_id, captured_at="2026/11/05", views=9))
    invalid = await client.post(
        "/api/analytics/import?dry_run=true",
        files={"file": ("b.csv", broken, "text/csv")},
    )
    assert invalid.status_code == 200
    body = invalid.json()
    assert body["upserted"] == 0
    assert body["errors"]
    assert await _snapshot_count(db_session) == 0


async def test_mapping_columns_with_whitespace_are_normalized(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {
            "content_id": " 文章ID ",
            "captured_at": " 发布日期 ",
            "views": " 阅读量 ",
        },
    )
    data = _profile_csv(f"{content_id},2026-11-06,11,2")

    imported = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 1

    preview = await client.post(
        f"/api/analytics/import/preview?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["rows_valid"] == 1
    assert preview.json()["rows_invalid"] == 0


async def test_unmapped_column_with_nul_rejected_in_mapping_mode(
    client, db_session
):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {"content_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    header = "文章ID,发布日期,阅读量,备注"
    data = f"{header}\n{content_id},2026-11-07,12,ok\x00\n".encode()

    imported = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert body["upserted"] == 0
    assert body["errors"] == ["第 2 行：字段包含 NUL 字符"]
    assert await _snapshot_count(db_session) == 0

    preview = await client.post(
        f"/api/analytics/import/preview?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["rows_total"] == 1
    assert preview_body["rows_invalid"] == 1
    assert preview_body["errors"] == ["第 2 行：字段包含 NUL 字符"]


async def test_import_and_preview_permissions_and_isolation(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {"content_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    data = _profile_csv(f"{content_id},2026-11-08,13")

    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer-import@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    other = User(
        id=uuid.uuid4(),
        tenant_id=OTHER_TENANT,
        email="other-import@local",
        password_hash="x",
        display_name="Other",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add_all([viewer, other])
    await db_session.commit()

    paths = (
        f"/api/analytics/import?profile_id={profile_id}",
        f"/api/analytics/import/preview?profile_id={profile_id}",
    )
    app.dependency_overrides[get_current_user] = lambda: viewer
    for path in paths:
        forbidden = await client.post(
            path, files={"file": ("a.csv", data, "text/csv")}
        )
        assert forbidden.status_code == 403, forbidden.text

    app.dependency_overrides[get_current_user] = lambda: other
    for path in paths:
        missing = await client.post(
            path, files={"file": ("a.csv", data, "text/csv")}
        )
        assert missing.status_code == 404, missing.text
    assert await _snapshot_count(db_session) == 0


async def test_unmatched_article_tenant_isolation(db_session):
    import uuid as uuid_mod

    from sqlalchemy import select

    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.models.base import DEFAULT_TENANT_ID

    other = str(uuid_mod.uuid4())
    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            title="未匹配标题",
            published_at=date(2026, 11, 25),
            metrics={"views": 10},
        )
    )
    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=other,
            platform="wechat",
            title="未匹配标题",
            published_at=date(2026, 11, 25),
            metrics={},
        )
    )
    await db_session.commit()
    rows = (
        await db_session.execute(
            select(AnalyticsUnmatchedArticle).where(
                AnalyticsUnmatchedArticle.tenant_id == DEFAULT_TENANT_ID
            )
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].metrics == {"views": 10}


@respx.mock
async def test_analytics_refresh_clears_error_and_audits(client, db_session):
    import json as json_mod

    from app.models.audit import AuditLog
    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret
    from app.services.wechat_metrics import SUMMARY_URL, TOKEN_URL, TOTAL_URL

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="主号",
        credential_enc=encrypt_secret(
            json_mod.dumps({"app_id": "a", "app_secret": "s"})
        ),
        status="active",
        meta={
            "metrics_last_error": {
                "code": "wechat_ip_not_allowed",
                "at": "2026-12-01T00:00:00+00:00",
            },
            "note": "keep",
        },
    )
    db_session.add(account)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(return_value=Response(200, json={"list": []}))
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))

    resp = await client.post(
        "/api/analytics/refresh", json={"account_id": str(account.id)}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body == [
        {
            "account_id": str(account.id),
            "ok": True,
            "fetched": 0,
            "matched": 0,
            "unmatched": 0,
            "denied": False,
            "error_code": None,
        }
    ]
    await db_session.refresh(account)
    assert "metrics_last_error" not in account.meta
    assert account.meta["note"] == "keep"

    audit = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "analytics.refresh")
        )
    ).scalars().one()
    assert audit.resource_id == str(account.id)
    assert audit.detail == {"account_id": str(account.id), "all": False}


@respx.mock
async def test_analytics_refresh_all_audits_all_flag(client, db_session):
    from app.models.audit import AuditLog
    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret
    from app.services.wechat_metrics import SUMMARY_URL, TOKEN_URL, TOTAL_URL

    db_session.add(
        PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="主号",
            credential_enc=encrypt_secret(
                json.dumps({"app_id": "a", "app_secret": "s"})
            ),
            status="active",
            meta={},
        )
    )
    await db_session.commit()
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(return_value=Response(200, json={"list": []}))
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))

    resp = await client.post("/api/analytics/refresh", json={})

    assert resp.status_code == 200
    audit = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "analytics.refresh")
        )
    ).scalars().one()
    assert audit.resource_id == "all"
    assert audit.detail == {"account_id": None, "all": True}


async def test_analytics_refresh_isolates_unexpected_failure(
    client, db_session, monkeypatch
):
    """首个账号抛非 WechatMetricsError 异常时，后续账号仍需继续回收。

    回归：失败分支 rollback 会让会话内 ORM 实例过期，旧实现下一轮
    `str(account.id)` 同步懒加载抛 MissingGreenlet，整批 500。
    """
    from app.api import analytics as analytics_api
    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret

    secret = "sk-live-should-not-leak"
    failing = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="失败号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta={},
    )
    healthy = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="正常号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "b", "app_secret": "t"})),
        status="active",
        meta={},
    )
    db_session.add_all([failing, healthy])
    await db_session.commit()
    failing_id, healthy_id = str(failing.id), str(healthy.id)

    calls: list[str] = []

    async def fake_refresh(session, account, *, now, days=7):
        target = str(account.id)
        calls.append(target)
        if target == failing_id:
            raise RuntimeError(f"boom {secret}")
        return {"denied": False, "fetched": 3, "matched": 2, "unmatched": 1}

    monkeypatch.setattr(analytics_api, "refresh_account_metrics", fake_refresh)

    resp = await client.post("/api/analytics/refresh", json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body) == 2
    by_id = {item["account_id"]: item for item in body}
    assert by_id[failing_id]["ok"] is False
    assert by_id[failing_id]["error_code"] == "wechat_metrics_failed"
    assert by_id[healthy_id]["ok"] is True
    assert by_id[healthy_id]["fetched"] == 3
    # 第二个账号在失败回滚之后仍被真实调用（顺序与查询结果一致）
    assert calls == [failing_id, healthy_id]
    # 通用失败结果不透传原始异常文本，避免泄露内部细节
    assert secret not in resp.text
    assert "RuntimeError" not in resp.text
    assert "boom" not in resp.text
