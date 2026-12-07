import uuid
from datetime import UTC, datetime, timedelta

from app.deps import get_current_user
from app.main import app
from app.models.base import DEFAULT_TENANT_ID
from app.models.review import ReviewShare
from app.models.user import User
from app.services.review import decode_share_token


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "分享测试"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={"platform": "wechat", "title": "初稿", "body": "正文"},
    )
    return content.json()


async def test_create_list_and_revoke_share(client, db_session):
    content = await _content(client)
    created = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "comment", "expires_in_days": 7},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["scope"] == "comment"
    assert body["token"]
    assert body["path"] == f"/review/{body['token']}"
    assert body["expired"] is False

    payload = decode_share_token(body["token"])
    assert payload["cid"] == content["id"]
    assert payload["tid"] == DEFAULT_TENANT_ID

    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [body["id"]]
    assert listed.json()["items"][0]["token"] == body["token"]

    revoked = await client.delete(f"/api/review-shares/{body['id']}")
    assert revoked.status_code == 204
    again = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert again.json()["items"][0]["revoked_at"] is not None
    assert again.json()["items"][0]["expired"] is True


async def test_share_validation_and_roles(client, db_session):
    content = await _content(client)
    bad_scope = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "edit", "expires_in_days": 7},
    )
    assert bad_scope.status_code == 422

    bad_days = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "view", "expires_in_days": 3},
    )
    assert bad_days.status_code == 422

    foreign = await client.post(
        f"/api/contents/{uuid.uuid4()}/review-shares",
        json={"scope": "view"},
    )
    assert foreign.status_code == 404


async def test_expired_share_is_marked_expired(client, db_session):
    content = await _content(client)
    created = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 1},
        )
    ).json()
    row = (
        await db_session.execute(
            ReviewShare.__table__.select().where(
                ReviewShare.id == uuid.UUID(created["id"])
            )
        )
    ).one()
    await db_session.execute(
        ReviewShare.__table__.update()
        .where(ReviewShare.id == row.id)
        .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()
    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.json()["items"][0]["expired"] is True


async def test_revoke_requires_creator_or_admin(client, db_session):
    content = await _content(client)
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view"},
        )
    ).json()

    # 非创建者的 editor 不能吊销他人的审稿链接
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
    previous = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: editor
    try:
        denied = await client.delete(f"/api/review-shares/{share['id']}")
        assert denied.status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = previous

    # 非创建者但角色为 admin 及以上（owner 最高）可以吊销
    await db_session.execute(
        ReviewShare.__table__.update()
        .where(ReviewShare.id == uuid.UUID(share["id"]))
        .values(created_by="someone-else")
    )
    await db_session.commit()
    allowed = await client.delete(f"/api/review-shares/{share['id']}")
    assert allowed.status_code == 204
