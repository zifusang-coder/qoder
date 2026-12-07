from sqlalchemy import select

from app.models.audit import AuditLog
from app.services.precheck import run_precheck


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "状态测试"})
    return (
        await client.post(
            f"/api/projects/{project.json()['id']}/contents",
            json={"platform": "zhihu", "title": "稿件", "body": "正文" * 50},
        )
    ).json()


async def test_status_flow_and_audit(client, db_session):
    content = await _content(client)
    to_review = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "in_review"}
    )
    assert to_review.status_code == 200
    assert to_review.json()["status"] == "in_review"

    approved = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "approved"}
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    back = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "in_review"}
    )
    assert back.status_code == 200

    rows = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "content.review_status")
        )
    ).scalars().all()
    assert len(rows) == 3
    assert all(row.resource_id == content["id"] for row in rows)


async def test_invalid_status_transition(client):
    content = await _content(client)
    response = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "approved"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_status_transition"

    invalid = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "published"}
    )
    assert invalid.status_code == 422


def test_precheck_warns_when_not_approved():
    body = "这是一段足够长的正文。" * 30
    draft = run_precheck(
        body, platform="wechat", taboos=[], title="标题", content_status="draft"
    )
    assert "content_not_approved" in [i["rule"] for i in draft["issues"]]
    assert draft["passed"] is True

    approved = run_precheck(
        body, platform="wechat", taboos=[], title="标题", content_status="approved"
    )
    assert "content_not_approved" not in [i["rule"] for i in approved["issues"]]

    legacy = run_precheck(body, platform="wechat", taboos=[], title="标题")
    assert "content_not_approved" not in [i["rule"] for i in legacy["issues"]]


async def test_publish_job_and_list_carry_unresolved_count(client, db_session):
    content = await _content(client)
    comment = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "待处理", "version": 1},
    )
    assert comment.status_code == 201
    job = await client.post(
        "/api/publish/jobs",
        json={"content_id": content["id"], "platform": "zhihu"},
    )
    assert job.status_code == 201
    assert job.json()["unresolved_comments"] == 1

    listed = await client.get("/api/publish/jobs")
    assert listed.json()["items"][0]["unresolved_comments"] == 1

    await client.patch(
        f"/api/comments/{comment.json()['id']}", json={"resolved": True}
    )
    refreshed = await client.get(f"/api/publish/jobs/{job.json()['id']}")
    assert refreshed.json()["unresolved_comments"] == 0
