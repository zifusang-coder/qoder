import uuid

import pytest
from sqlalchemy import select

from app.agent.contracts import ToolContext
from app.agent.registry import get_tool_registry
from app.agent.tools import topics as topics_tools
from app.config import get_settings
from app.errors import AppError
from app.models.project import Project
from app.models.topic import TopicIdea
from app.skills.registry import get_registry
from app.storage import get_storage

OTHER_TENANT = "bbbbbbbb-2222-2222-2222-222222222222"


def _ctx(db_session, tenant_id: str) -> ToolContext:
    return ToolContext(
        session=db_session,
        tenant_id=tenant_id,
        user_id=uuid.uuid4(),
        run_id=str(uuid.uuid4()),
        step_index=1,
        gateway=None,  # type: ignore[arg-type]
        storage=get_storage(),
        registry=get_registry(),
        queue=None,
        settings=get_settings(),
    )


def test_registry_contains_topic_tools():
    names = set(get_tool_registry().names())
    assert {"trend.list", "topic.list", "topic.create", "topic.promote"} <= names


async def test_topic_create_tool(db_session, tenant_factory):
    tenant = await tenant_factory()
    ctx = _ctx(db_session, tenant.id)
    result = await topics_tools.create_topic(
        ctx, {"title": "AI 选题", "angle": "三条路线"}
    )
    assert "AI 选题" in result.summary
    idea = (
        await db_session.execute(
            select(TopicIdea).where(TopicIdea.tenant_id == tenant.id)
        )
    ).scalar_one()
    assert idea.angle == "三条路线"
    assert idea.source_run_id == uuid.UUID(ctx.run_id)
    assert result.data["id"] == str(idea.id)


async def test_topic_create_replay_guard_dedupes_same_run_step(
    db_session, tenant_factory
):
    tenant = await tenant_factory()
    ctx = _ctx(db_session, tenant.id)
    first = await topics_tools.create_topic(ctx, {"title": "重放选题", "angle": "角度"})
    second = await topics_tools.create_topic(ctx, {"title": "重放选题", "angle": "角度"})
    ideas = (
        await db_session.execute(
            select(TopicIdea).where(TopicIdea.tenant_id == tenant.id)
        )
    ).scalars().all()
    assert len(ideas) == 1
    assert second.data["id"] == first.data["id"]
    assert "已存在选题" in second.summary
    assert ideas[0].meta["agent_key"] == f"{ctx.run_id}:{ctx.step_index}"


async def test_topic_list_is_tenant_scoped(db_session, tenant_factory):
    tenant = await tenant_factory()
    db_session.add_all(
        [
            TopicIdea(tenant_id=tenant.id, title="本租户选题"),
            TopicIdea(tenant_id=OTHER_TENANT, title="别人家的选题"),
        ]
    )
    await db_session.commit()
    result = await topics_tools.list_topics(_ctx(db_session, tenant.id), {})
    assert len(result.data["items"]) == 1
    assert result.data["items"][0]["title"] == "本租户选题"


async def test_topic_promote_creates_project_and_truncates_title(db_session):
    long_title = "长" * 250
    idea = TopicIdea(tenant_id=OTHER_TENANT, title=long_title, angle="切入角度")
    db_session.add(idea)
    await db_session.commit()

    result = await topics_tools.promote_topic(
        _ctx(db_session, OTHER_TENANT), {"topic_id": str(idea.id)}
    )
    project = (
        await db_session.execute(
            select(Project).where(Project.id == uuid.UUID(result.data["project_id"]))
        )
    ).scalar_one()
    assert project.tenant_id == OTHER_TENANT
    assert project.title == long_title[:200]
    assert project.topic == "切入角度"
    assert project.status == "draft"
    await db_session.refresh(idea)
    assert idea.project_id == project.id
    assert idea.status == "selected"
    # 摘要不能把 300 字限制的标题整段塞进 agent 消息
    assert len(result.summary) <= 80


async def test_topic_promote_cross_tenant_is_not_found(db_session):
    idea = TopicIdea(tenant_id=OTHER_TENANT, title="别人的选题")
    db_session.add(idea)
    await db_session.commit()
    with pytest.raises(AppError) as exc:
        await topics_tools.promote_topic(
            _ctx(db_session, "cccccccc-3333-3333-3333-333333333333"),
            {"topic_id": str(idea.id)},
        )
    assert exc.value.code == "not_found"
    assert exc.value.status == 404
    assert (await db_session.execute(select(Project))).scalars().all() == []