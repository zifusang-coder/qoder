import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models.base import DEFAULT_TENANT_ID
from app.models.review import ContentComment, ReviewShare
from app.services.review import sign_file_ref
from app.storage import get_storage


async def _share(client, *, scope="comment") -> tuple[dict, dict]:
    project = await client.post("/api/projects", json={"title": "公开审稿"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={
            "platform": "wechat",
            "title": "待审稿",
            "body": "第一段。\n![图](images/cover.png)\n第二段。",
        },
    )
    content = content.json()
    share = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": scope, "expires_in_days": 7},
    )
    return content, share.json()


async def test_public_page_updates_usage_and_signs_images(client):
    content, share = await _share(client, scope="view")
    storage = get_storage()
    storage.save_bytes(
        str(content["project_id"]), "images/cover.png", b"\x89PNG\r\n\x1a\n"
    )
    response = await client.get(f"/api/public/review/{share['token']}")
    assert response.status_code == 200
    assert response.headers["referrer-policy"] == "no-referrer"
    body = response.json()
    assert body["title"] == "待审稿"
    assert body["can_comment"] is False
    assert body["version"] == 1
    assert "images/cover.png" in body["files"]
    assert body["files"]["images/cover.png"].startswith(
        f"/api/public/review/{share['token']}/files?ref="
    )

    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.json()["items"][0]["use_count"] == 1


async def test_view_scope_cannot_comment(client):
    _, share = await _share(client, scope="view")
    denied = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "访客", "body": "我有意见"},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "review_share_scope_denied"


async def test_guest_comment_and_rate_limit(client, guest_limiter):
    _, share = await _share(client)
    for index in range(5):
        created = await client.post(
            f"/api/public/review/{share['token']}/comments",
            json={"author_name": f"访客{index}", "body": f"第 {index} 条意见"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["is_guest"] is True
        assert created.json()["anchor"] is None

    blocked = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "访客6", "body": "第六条"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "guest_comment_rate_limited"

    page = await client.get(f"/api/public/review/{share['token']}")
    assert len(page.json()["comments"]["items"]) == 5


async def test_guest_comment_validation(client):
    _, share = await _share(client)
    empty = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": " ", "body": "内容"},
    )
    assert empty.status_code == 422
    long_name = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "名" * 41, "body": "内容"},
    )
    assert long_name.status_code == 422


async def test_signed_file_and_tamper(client):
    content, share = await _share(client, scope="view")
    storage = get_storage()
    storage.save_bytes(
        str(content["project_id"]), "images/cover.png", b"\x89PNG\r\n\x1a\n"
    )
    page = (await client.get(f"/api/public/review/{share['token']}")).json()
    url = page["files"]["images/cover.png"]
    fetched = await client.get(url)
    assert fetched.status_code == 200
    assert fetched.headers["x-content-type-options"] == "nosniff"
    assert fetched.content.startswith(b"\x89PNG")

    tampered = url.replace("cover.png", "other.png")
    bad = await client.get(tampered)
    assert bad.status_code == 403
    assert bad.json()["code"] == "review_file_signature_invalid"


async def test_expired_and_revoked_share_return_410(client):
    _, share = await _share(client, scope="view")
    await client.delete(f"/api/review-shares/{share['id']}")
    revoked = await client.get(f"/api/public/review/{share['token']}")
    assert revoked.status_code == 410
    assert revoked.json()["code"] == "review_share_expired"


async def _share_jti(db_session, share_id: str) -> str:
    row = (
        await db_session.execute(
            select(ReviewShare).where(ReviewShare.id == uuid.UUID(share_id))
        )
    ).scalar_one()
    return row.token_jti


def _signed_url(token: str, jti: str, ref: str) -> str:
    exp = int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())
    sig = sign_file_ref(jti, ref, exp)
    return f"/api/public/review/{token}/files?ref={ref}&exp={exp}&sig={sig}"


async def test_public_file_rejects_non_image(client, db_session):
    content, share = await _share(client, scope="view")
    jti = await _share_jti(db_session, share["id"])
    storage = get_storage()
    storage.save_bytes(
        str(content["project_id"]), "files/evil.html", b"<script>alert(1)</script>"
    )
    evil = await client.get(_signed_url(share["token"], jti, "files/evil.html"))
    assert evil.status_code == 415
    assert evil.json()["code"] == "unsupported_media_type"

    storage.save_bytes(
        str(content["project_id"]), "images/cover.png", b"\x89PNG\r\n\x1a\n"
    )
    png = await client.get(_signed_url(share["token"], jti, "images/cover.png"))
    assert png.status_code == 200
    assert png.headers["content-type"] == "image/png"
    assert png.headers["x-content-type-options"] == "nosniff"
    assert png.headers["referrer-policy"] == "no-referrer"


async def test_public_page_masks_staff_email(client, db_session):
    content, share = await _share(client, scope="view")
    db_session.add(
        ContentComment(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=uuid.UUID(content["id"]),
            version=1,
            parent_id=None,
            body="staff note",
            anchor=None,
            author_user_id=None,
            author_name="someone@example.com",
            is_guest=False,
        )
    )
    await db_session.commit()

    page = await client.get(f"/api/public/review/{share['token']}")
    assert page.status_code == 200
    assert "@example.com" not in page.text
    staff = [c for c in page.json()["comments"]["items"] if not c["is_guest"]]
    assert staff[0]["author_name"] == "成员"

    listed = await client.get(f"/api/contents/{content['id']}/comments")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["author_name"] == "someone@example.com"


async def test_guest_comment_blank_body_rejected(client):
    _, share = await _share(client)
    blank = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"body": " ", "author_name": "访客"},
    )
    assert blank.status_code == 422
