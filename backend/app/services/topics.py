import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentRun
from app.models.topic import TopicIdea
from app.services.audit import record_best_effort


async def cleanup_run_topics(
    session: AsyncSession, *, run_id: uuid.UUID, tenant_id: str
) -> int:
    """删除本次运行（含其 agent 子运行）写入、且未转项目的选题。"""
    child_ids = (
        (
            await session.execute(
                select(AgentRun.id).where(
                    AgentRun.tenant_id == tenant_id,
                    AgentRun.workflow_run_id == run_id,
                )
            )
        )
        .scalars()
        .all()
    )
    result = await session.execute(
        delete(TopicIdea).where(
            TopicIdea.tenant_id == tenant_id,
            TopicIdea.source_run_id.in_([run_id, *child_ids]),
            TopicIdea.project_id.is_(None),
        )
    )
    return result.rowcount or 0


async def audit_cleanup(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    tenant_id: str,
    deleted: int,
    reason: str,
) -> None:
    if deleted == 0:
        return
    await record_best_effort(
        session,
        tenant_id=tenant_id,
        action="topic.cleanup",
        actor="system",
        resource_type="workflow_run",
        resource_id=str(run_id),
        detail={"deleted": deleted, "reason": reason},
    )
