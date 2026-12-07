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
