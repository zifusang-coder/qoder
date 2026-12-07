import uuid

from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "评论测试"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={
            "platform": "wechat",
            "title": "初稿",
            "body": "第一段需要补充数据。\n第二段正常。",
        },
    )
    assert content.status_code == 201
    return content.json()


async def _comment(client, content_id: str, **overrides) -> dict:
    payload = {"body": "这里需要补充数据", "version": 1}
    payload.update(overrides)
    return (await client.post(f"/api/contents/{content_id}/comments", json=payload)).json()


async def test_comment_anchor_and_counts(client):
    content = await _content(client)
    body = "第一段需要补充数据。\n第二段正常。"
    start = body.index("需要补充数据")
    created = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={
            "body": "请补充数据来源",
            "version": 1,
            "anchor": {"start": start, "end": start + 6},
        },
    )
    assert created.status_code == 201
    item = created.json()
    assert item["anchor"]["quote"] == "需要补充数据"
    assert item["effective_anchor"] == {"start": start, "end": start + 6}
    assert item["anchor_status"] == "exact"
    assert item["author_name"] == "Tester"
    assert item["is_guest"] is False

    listed = await client.get(f"/api/contents/{content['id']}/comments?version=1")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [item["id"]]

    contents = await client.get(f"/api/projects/{content['project_id']}/contents")
    assert contents.json()[0]["unresolved_comments"] == 1

    resolved = await client.patch(f"/api/comments/{item['id']}", json={"resolved": True})
    assert resolved.status_code == 200
    assert resolved.json()["resolved_at"] is not None

    contents = await client.get(f"/api/projects/{content['project_id']}/contents")
    assert contents.json()[0]["unresolved_comments"] == 0


async def test_reply_only_one_level_and_same_content(client):
    content = await _content(client)
    top = await _comment(client, content["id"])
    reply = await _comment(client, content["id"], parent_id=top["id"], body="收到")
    assert reply["parent_id"] == top["id"]

    nested = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "三层回复", "version": 1, "parent_id": reply["id"]},
    )
    assert nested.status_code == 400
    assert nested.json()["code"] == "invalid_parent"


async def test_comment_limits_and_roles(client, db_session):
    content = await _content(client)
    too_long = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "x" * 2001, "version": 1},
    )
    assert too_long.status_code == 422

    bad_anchor = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "越界", "version": 1, "anchor": {"start": 0, "end": 999}},
    )
    assert bad_anchor.status_code == 400
    assert bad_anchor.json()["code"] == "invalid_anchor"

    await db_session.execute(
        Content.__table__.update()
        .where(Content.id == uuid.UUID(content["id"]))
        .values(tenant_id="other-tenant")
    )
    await db_session.commit()
    cross = await client.get(f"/api/contents/{content['id']}/comments")
    assert cross.status_code == 404


async def test_delete_comment_author_or_admin(client, db_session):
    content = await _content(client)
    mine = await _comment(client, content["id"])
    assert (await client.delete(f"/api/comments/{mine['id']}")).status_code == 204

    other = await _comment(client, content["id"])
    row = (
        await db_session.execute(
            Content.__table__.select().where(
                Content.id == uuid.UUID(content["id"])
            )
        )
    ).one()
    assert row.tenant_id == DEFAULT_TENANT_ID

    from app.models.review import ContentComment

    stored = (
        await db_session.execute(
            ContentComment.__table__.select().where(
                ContentComment.id == uuid.UUID(other["id"])
            )
        )
    ).one()
    assert stored.author_name == "Tester"


async def test_version_diff_endpoint(client):
    content = await _content(client)
    await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "第二版", "body": "第一段需要补充数据。\n第二段改写。"},
    )
    diff = await client.get(f"/api/contents/{content['id']}/versions/1/diff/2")
    assert diff.status_code == 200
    payload = diff.json()
    assert payload["a"] == 1
    assert payload["b"] == 2
    assert [s["op"] for s in payload["segments"]] == ["equal", "replace"]

    missing = await client.get(f"/api/contents/{content['id']}/versions/1/diff/9")
    assert missing.status_code == 404
    assert missing.json()["code"] == "version_not_found"
