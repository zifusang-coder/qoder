import uuid

from sqlalchemy import select

from app.agent.contracts import ToolContext, ToolResult, ToolSpec
from app.agent.tools._common import int_arg, schema
from app.errors import AppError
from app.models.project import Project
from app.models.topic import TopicIdea, TrendItem


async def list_trends(ctx: ToolContext, args: dict) -> ToolResult:
    limit = int_arg(args, "limit", default=20, minimum=1, maximum=50)
    rows = (
        await ctx.session.execute(
            select(TrendItem)
            .order_by(TrendItem.fetched_at.desc(), TrendItem.rank)
            .limit(limit)
        )
    ).scalars().all()
    items = [
        {
            "platform": row.platform,
            "title": row.title,
            "url": row.url,
            "heat": row.heat,
        }
        for row in rows
    ]
    return ToolResult(summary=f"最近 {len(items)} 条热榜", data={"items": items})


async def list_topics(ctx: ToolContext, args: dict) -> ToolResult:
    limit = int_arg(args, "limit", default=20, minimum=1, maximum=50)
    rows = (
        await ctx.session.execute(
            select(TopicIdea)
            .where(TopicIdea.tenant_id == ctx.tenant_id)
            .order_by(TopicIdea.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    items = [
        {"id": str(row.id), "title": row.title, "status": row.status}
        for row in rows
    ]
    return ToolResult(summary=f"选题池有 {len(items)} 条", data={"items": items})


async def create_topic(ctx: ToolContext, args: dict) -> ToolResult:
    key = f"{ctx.run_id}:{ctx.step_index}"
    existing = (
        await ctx.session.execute(
            select(TopicIdea).where(
                TopicIdea.tenant_id == ctx.tenant_id,
                TopicIdea.meta["agent_key"].as_string() == key,
            )
        )
    ).scalars().first()
    if existing is not None:
        return ToolResult(
            summary=f"已存在选题：{existing.title[:60]}",
            data={"id": str(existing.id)},
        )
    title = str(args.get("title") or "").strip()
    if not title:
        raise AppError("invalid_arguments", "title 不能为空", 422)
    idea = TopicIdea(
        tenant_id=ctx.tenant_id,
        title=title[:300],
        angle=str(args.get("angle") or "").strip()[:2000],
        status="selected",
        meta={"agent_key": key},
        source_run_id=uuid.UUID(ctx.run_id),
    )
    ctx.session.add(idea)
    await ctx.session.commit()
    await ctx.session.refresh(idea)
    return ToolResult(
        summary=f"已加入选题池：{idea.title[:60]}",
        data={"id": str(idea.id)},
    )


async def promote_topic(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        topic_id = uuid.UUID(str(args.get("topic_id")))
    except (TypeError, ValueError):
        raise AppError("invalid_arguments", "topic_id 不合法", 422) from None
    idea = await ctx.session.get(TopicIdea, topic_id)
    if idea is None or idea.tenant_id != ctx.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    replayed = idea.project_id is not None
    if not replayed:
        project = Project(
            tenant_id=ctx.tenant_id,
            # Project.title 为 String(200)，TopicIdea.title 为 String(300)，需截断
            title=idea.title[:200],
            topic=idea.angle or idea.title,
            profile_id=idea.profile_id,
            status="draft",
        )
        ctx.session.add(project)
        await ctx.session.flush()
        idea.project_id = project.id
        # 仅首次转项目时改状态，重复调用不复活已归档选题
        idea.status = "selected"
    await ctx.session.commit()
    summary = (
        f"项目已存在：{idea.title[:60]}"
        if replayed
        else f"已建立项目：{idea.title[:60]}"
    )
    return ToolResult(
        summary=summary,
        data={"topic_id": str(idea.id), "project_id": str(idea.project_id)},
    )


SPECS = [
    ToolSpec(
        name="trend.list",
        description="列出最近抓取的公开平台热榜（微博/知乎/头条）。",
        input_schema=schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        risk="read",
        handler=list_trends,
    ),
    ToolSpec(
        name="topic.list",
        description="列出当前租户选题池。",
        input_schema=schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        risk="read",
        handler=list_topics,
    ),
    ToolSpec(
        name="topic.create",
        description="把一个选题写入选题池（状态为 selected）。",
        input_schema=schema(
            {
                "title": {"type": "string", "minLength": 1, "maxLength": 300},
                "angle": {"type": "string"},
            },
            required=["title"],
        ),
        risk="low",
        handler=create_topic,
    ),
    ToolSpec(
        name="topic.promote",
        description="把选题池中的选题转为项目草稿。",
        input_schema=schema(
            {"topic_id": {"type": "string"}}, required=["topic_id"]
        ),
        risk="low",
        handler=promote_topic,
    ),
]