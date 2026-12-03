import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.errors import AppError
from app.models.profile import Profile
from app.models.project import Project
from app.models.topic import TopicIdea, TrendItem, TrendSourceHealth, TrendWatch
from app.models.user import User
from app.permissions import editor_access, viewer_access
from app.services.audit import record

trends_router = APIRouter(prefix="/trends", tags=["trends"])
router = APIRouter(prefix="/topics", tags=["topics"])

TOPIC_STATUSES = {"suggested", "selected", "archived"}
# 官方三源 + 可选聚合源；aggregator 仅在配置 trends_aggregator_url 时启用
TREND_SOURCE_PLATFORMS = ("weibo", "zhihu", "toutiao", "aggregator")


def _active_source_platforms() -> tuple[str, ...]:
    if get_settings().trends_aggregator_url.strip():
        return TREND_SOURCE_PLATFORMS
    return TREND_SOURCE_PLATFORMS[:3]


class WatchIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=64)
    platform: str = Field(default="", max_length=32)
    min_heat: float = Field(default=0, ge=0)


class WatchOut(BaseModel):
    id: str
    keyword: str
    platform: str
    min_heat: float
    enabled: bool


class WatchList(BaseModel):
    items: list[WatchOut]


class TrendOut(BaseModel):
    id: str
    platform: str
    title: str
    url: str
    heat: float | None
    rank: int | None
    fetched_at: datetime
    matched: bool


class TrendList(BaseModel):
    items: list[TrendOut]


class TrendSourceOut(BaseModel):
    platform: str
    status: Literal["normal", "degraded", "failed", "unknown"]
    consecutive_failures: int
    last_success_at: datetime | None
    last_error_code: str


class TrendSourceList(BaseModel):
    items: list[TrendSourceOut]


class TopicIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    angle: str = ""
    profile_id: uuid.UUID | None = None
    source_trend_id: uuid.UUID | None = None


class TopicPatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    status: str | None = None
    angle: str | None = None


class TopicOut(BaseModel):
    id: str
    title: str
    angle: str
    status: str
    project_id: str | None
    source_trend_id: str | None
    created_at: datetime


class TopicList(BaseModel):
    items: list[TopicOut]


class PromoteOut(BaseModel):
    topic_id: str
    project_id: str


def source_status(consecutive_failures: int) -> str:
    """由连续失败次数推导来源健康状态：0→normal、1-2→degraded、≥3→failed。"""
    if consecutive_failures <= 0:
        return "normal"
    if consecutive_failures < 3:
        return "degraded"
    return "failed"


def _parse_uuid(value: str, message: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        raise AppError("not_found", message, 404) from None


def _topic_out(idea: TopicIdea) -> TopicOut:
    return TopicOut(
        id=str(idea.id),
        title=idea.title,
        angle=idea.angle,
        status=idea.status,
        project_id=str(idea.project_id) if idea.project_id else None,
        source_trend_id=str(idea.source_trend_id) if idea.source_trend_id else None,
        created_at=idea.created_at,
    )


def _watch_out(watch: TrendWatch) -> WatchOut:
    return WatchOut(
        id=str(watch.id),
        keyword=watch.keyword,
        platform=watch.platform,
        min_heat=watch.min_heat,
        enabled=watch.enabled,
    )


async def _owned_watch(
    session: AsyncSession, watch_id: str, user: User
) -> TrendWatch:
    watch = await session.get(
        TrendWatch, _parse_uuid(watch_id, "关键词规则不存在")
    )
    if watch is None or watch.tenant_id != user.tenant_id:
        raise AppError("not_found", "关键词规则不存在", 404)
    return watch


async def _owned_topic(
    session: AsyncSession, topic_id: str, user: User
) -> TopicIdea:
    idea = await session.get(TopicIdea, _parse_uuid(topic_id, "选题不存在"))
    if idea is None or idea.tenant_id != user.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    return idea


@trends_router.get("", response_model=TrendList)
async def list_trends(
    platform: str = "",
    hours: int = 24,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TrendList:
    hours = max(1, min(168, hours))
    statement = select(TrendItem).where(
        TrendItem.fetched_at >= datetime.now(UTC) - timedelta(hours=hours)
    )
    if platform:
        statement = statement.where(TrendItem.platform == platform)
    rows = (
        await session.execute(
            statement.order_by(TrendItem.fetched_at.desc(), TrendItem.rank).limit(100)
        )
    ).scalars().all()
    watches = (
        await session.execute(
            select(TrendWatch).where(
                TrendWatch.tenant_id == user.tenant_id,
                TrendWatch.enabled.is_(True),
            )
        )
    ).scalars().all()
    items = []
    for row in rows:
        matched = any(
            watch.keyword.lower() in row.title.lower()
            and (not watch.platform or watch.platform == row.platform)
            for watch in watches
        )
        items.append(
            TrendOut(
                id=str(row.id),
                platform=row.platform,
                title=row.title,
                url=row.url,
                heat=row.heat,
                rank=row.rank,
                fetched_at=row.fetched_at,
                matched=matched,
            )
        )
    return TrendList(items=items)


@trends_router.get("/sources", response_model=TrendSourceList)
async def list_trend_sources(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TrendSourceList:
    platforms = _active_source_platforms()
    rows = (
        await session.execute(
            select(TrendSourceHealth).where(
                TrendSourceHealth.platform.in_(platforms)
            )
        )
    ).scalars().all()
    health = {row.platform: row for row in rows}
    items = []
    for platform in platforms:
        if (row := health.get(platform)) is not None:
            items.append(
                TrendSourceOut(
                    platform=platform,
                    status=source_status(row.consecutive_failures),
                    consecutive_failures=row.consecutive_failures,
                    last_success_at=row.last_success_at,
                    last_error_code=row.last_error_code,
                )
            )
        else:
            items.append(
                TrendSourceOut(
                    platform=platform,
                    status="unknown",
                    consecutive_failures=0,
                    last_success_at=None,
                    last_error_code="",
                )
            )
    return TrendSourceList(items=items)


@trends_router.get("/watches", response_model=WatchList)
async def list_watches(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WatchList:
    rows = (
        await session.execute(
            select(TrendWatch)
            .where(TrendWatch.tenant_id == user.tenant_id)
            .order_by(TrendWatch.created_at.desc())
        )
    ).scalars().all()
    return WatchList(items=[_watch_out(row) for row in rows])


@trends_router.post("/watches", response_model=WatchOut, status_code=201)
async def create_watch(
    payload: WatchIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WatchOut:
    keyword = payload.keyword.strip()
    if not keyword:
        raise AppError("invalid_arguments", "关键词不能为空", 422)
    watch = TrendWatch(
        tenant_id=user.tenant_id,
        keyword=keyword,
        platform=payload.platform.strip(),
        min_heat=payload.min_heat,
    )
    session.add(watch)
    try:
        await session.flush()
        await record(
            session,
            tenant_id=user.tenant_id,
            action="trend.watch.create",
            actor=user,
            resource_type="trend_watch",
            resource_id=str(watch.id),
            detail={"keyword": watch.keyword, "platform": watch.platform},
            request=request,
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError("already_exists", "该关键词已存在", 409) from None
    await session.refresh(watch)
    return _watch_out(watch)


@trends_router.delete("/watches/{watch_id}", status_code=204)
async def delete_watch(
    watch_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    watch = await _owned_watch(session, watch_id, user)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="trend.watch.delete",
        actor=user,
        resource_type="trend_watch",
        resource_id=str(watch.id),
        detail={"keyword": watch.keyword},
        request=request,
    )
    await session.delete(watch)
    await session.commit()
    return Response(status_code=204)


@router.get("", response_model=TopicList)
async def list_topics(
    status: str = "",
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicList:
    statement = select(TopicIdea).where(TopicIdea.tenant_id == user.tenant_id)
    if status:
        statement = statement.where(TopicIdea.status == status)
    rows = (
        await session.execute(
            statement.order_by(TopicIdea.created_at.desc()).limit(200)
        )
    ).scalars().all()
    return TopicList(items=[_topic_out(row) for row in rows])


@router.post("", response_model=TopicOut, status_code=201)
async def create_topic(
    payload: TopicIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicOut:
    title = payload.title.strip()
    if not title:
        raise AppError("invalid_arguments", "标题不能为空", 422)
    if payload.profile_id is not None:
        profile = await session.get(Profile, payload.profile_id)
        if profile is None or profile.tenant_id != user.tenant_id:
            raise AppError("not_found", "画像不存在", 404)
    if payload.source_trend_id is not None:
        # 热点条目全租户共享，只校验存在性，不校验 tenant
        trend = await session.get(TrendItem, payload.source_trend_id)
        if trend is None:
            raise AppError("not_found", "热点条目不存在", 404)
    idea = TopicIdea(
        tenant_id=user.tenant_id,
        title=title,
        angle=payload.angle.strip(),
        profile_id=payload.profile_id,
        source_trend_id=payload.source_trend_id,
        status="selected",
    )
    session.add(idea)
    await session.flush()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.create",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"title": idea.title[:80]},
        request=request,
    )
    await session.commit()
    await session.refresh(idea)
    return _topic_out(idea)


@router.patch("/{topic_id}", response_model=TopicOut)
async def update_topic(
    topic_id: str,
    payload: TopicPatch,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicOut:
    idea = await _owned_topic(session, topic_id, user)
    changed: list[str] = []
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise AppError("invalid_arguments", "标题不能为空", 422)
        if title != idea.title:
            changed.append("title")
        idea.title = title
    if payload.status is not None:
        if payload.status not in TOPIC_STATUSES:
            raise AppError("invalid_arguments", "状态不合法", 422)
        if payload.status != idea.status:
            changed.append("status")
        idea.status = payload.status
    if payload.angle is not None:
        angle = payload.angle.strip()
        if angle != idea.angle:
            changed.append("angle")
        idea.angle = angle
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.update",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"status": idea.status, "fields": changed},
        request=request,
    )
    await session.commit()
    await session.refresh(idea)
    return _topic_out(idea)


@router.delete("/{topic_id}", status_code=204)
async def delete_topic(
    topic_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    idea = await _owned_topic(session, topic_id, user)
    title = idea.title
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.delete",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"title": title[:80]},
        request=request,
    )
    await session.delete(idea)
    await session.commit()
    return Response(status_code=204)


@router.post("/{topic_id}/promote", response_model=PromoteOut)
async def promote_topic(
    topic_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PromoteOut:
    idea = await _owned_topic(session, topic_id, user)
    if idea.project_id is not None:
        await record(
            session,
            tenant_id=user.tenant_id,
            action="topic.promote",
            actor=user,
            resource_type="topic_idea",
            resource_id=str(idea.id),
            detail={"project_id": str(idea.project_id)},
            request=request,
        )
        await session.commit()
        return PromoteOut(topic_id=str(idea.id), project_id=str(idea.project_id))
    project = Project(
        tenant_id=user.tenant_id,
        # Project.title 为 String(200)，TopicIdea.title 为 String(300)，需截断
        title=idea.title[:200],
        topic=idea.angle or idea.title,
        profile_id=idea.profile_id,
        status="draft",
    )
    session.add(project)
    await session.flush()
    idea.project_id = project.id
    idea.status = "selected"
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.promote",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"project_id": str(project.id)},
        request=request,
    )
    await session.commit()
    return PromoteOut(topic_id=str(idea.id), project_id=str(project.id))