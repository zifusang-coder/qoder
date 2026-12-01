import uuid

from sqlalchemy import select

from app.models.agent import AgentRun
from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Project
from app.models.topic import TopicIdea
from app.services.topics import cleanup_run_topics

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"


async def test_cleanup_matches_run_and_children_but_keeps_promoted(db_session):
    run_id = uuid.uuid4()
    child_run = AgentRun(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=uuid.uuid4(),
        goal="子运行",
        workflow_run_id=run_id,
    )
    db_session.add(child_run)
    await db_session.flush()
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="已转项目", status="draft")
    db_session.add(project)
    await db_session.flush()

    parent_topic = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="父运行选题",
        status="selected",
        source_run_id=run_id,
    )
    child_topic = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="子运行选题",
        status="selected",
        source_run_id=child_run.id,
    )
    promoted = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="已转项目选题",
        status="selected",
        source_run_id=run_id,
        project_id=project.id,
    )
    other_run = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="别的运行",
        status="selected",
        source_run_id=uuid.uuid4(),
    )
    other_tenant = TopicIdea(
        tenant_id=OTHER_TENANT,
        title="别的租户",
        status="selected",
        source_run_id=run_id,
    )
    db_session.add_all(
        [parent_topic, child_topic, promoted, other_run, other_tenant]
    )
    await db_session.commit()

    deleted = await cleanup_run_topics(
        db_session, run_id=run_id, tenant_id=DEFAULT_TENANT_ID
    )

    assert deleted == 2
    rows = (
        await db_session.execute(
            select(TopicIdea).where(
                TopicIdea.tenant_id.in_([DEFAULT_TENANT_ID, OTHER_TENANT])
            )
        )
    ).scalars().all()
    assert {row.title for row in rows} == {
        "已转项目选题",
        "别的运行",
        "别的租户",
    }
