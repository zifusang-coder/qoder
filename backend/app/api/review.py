import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.project import ContentVersion
from app.models.review import ContentComment
from app.models.user import User
from app.permissions import editor_access, has_role, viewer_access
from app.services.review import (
    build_anchor,
    line_diff,
    load_owned_content,
    locate_anchor,
)

router = APIRouter(tags=["review"])
public_router = APIRouter(prefix="/public/review", tags=["review-public"])


class AnchorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: int = Field(ge=0)
    end: int = Field(gt=0)


class CommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=2000)
    version: int | None = Field(default=None, ge=1)
    parent_id: str | None = None
    anchor: AnchorIn | None = None


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolved: bool


class CommentOut(BaseModel):
    id: str
    content_id: str
    version: int
    parent_id: str | None
    body: str
    anchor: dict | None
    effective_anchor: dict | None
    anchor_status: str
    author_name: str
    is_guest: bool
    resolved_at: datetime | None
    created_at: datetime


class CommentList(BaseModel):
    items: list[CommentOut]


class DiffSegmentOut(BaseModel):
    op: Literal["equal", "insert", "delete", "replace"]
    old_start: int
    old_end: int
    new_start: int
    new_end: int
    old_lines: list[str]
    new_lines: list[str]


class VersionDiffOut(BaseModel):
    a: int
    b: int
    segments: list[DiffSegmentOut]


async def _version_body(
    session: AsyncSession, content_id: uuid.UUID, version: int
) -> str:
    row = (
        await session.execute(
            select(ContentVersion.body).where(
                ContentVersion.content_id == content_id,
                ContentVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("version_not_found", "版本不存在", 404)
    return row


def _comment_out(comment: ContentComment, located: dict) -> CommentOut:
    effective = (
        {"start": located["start"], "end": located["end"]}
        if located["start"] is not None
        else None
    )
    return CommentOut(
        id=str(comment.id),
        content_id=str(comment.content_id),
        version=comment.version,
        parent_id=str(comment.parent_id) if comment.parent_id else None,
        body=comment.body,
        anchor=comment.anchor or None,
        effective_anchor=effective,
        anchor_status=located["status"],
        author_name=comment.author_name,
        is_guest=comment.is_guest,
        resolved_at=comment.resolved_at,
        created_at=comment.created_at,
    )


async def _owned_comment(
    session: AsyncSession, comment_id: str, user: User
) -> ContentComment:
    try:
        parsed = uuid.UUID(comment_id)
    except (ValueError, TypeError):
        raise AppError("comment_not_found", "评论不存在", 404) from None
    comment = (
        await session.execute(
            select(ContentComment).where(
                ContentComment.id == parsed,
                ContentComment.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if comment is None:
        raise AppError("comment_not_found", "评论不存在", 404)
    return comment


@router.get("/contents/{content_id}/comments", response_model=CommentList)
async def list_comments(
    content_id: str,
    version: int | None = Query(default=None, ge=1),
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentList:
    content = await load_owned_content(session, content_id, user)
    stmt = select(ContentComment).where(
        ContentComment.content_id == content.id,
        ContentComment.tenant_id == user.tenant_id,
    )
    if version is not None:
        stmt = stmt.where(ContentComment.version == version)
    rows = (
        await session.execute(stmt.order_by(ContentComment.created_at))
    ).scalars().all()
    bodies: dict[int, str] = {}
    for comment in rows:
        if comment.version not in bodies:
            bodies[comment.version] = await _version_body(
                session, content.id, comment.version
            )
    return CommentList(
        items=[_comment_out(c, locate_anchor(bodies[c.version], c.anchor)) for c in rows]
    )


@router.post(
    "/contents/{content_id}/comments",
    response_model=CommentOut,
    status_code=201,
)
async def create_comment(
    content_id: str,
    payload: CommentIn,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentOut:
    content = await load_owned_content(session, content_id, user)
    version_no = payload.version or content.current_version
    if version_no < 1:
        raise AppError("empty_content", "内容还没有可评论的版本", 409)
    body = await _version_body(session, content.id, version_no)

    parent_id: uuid.UUID | None = None
    if payload.parent_id:
        try:
            parent_id = uuid.UUID(payload.parent_id)
        except (ValueError, TypeError):
            raise AppError("invalid_parent", "回复目标不存在", 400) from None
        parent = (
            await session.execute(
                select(ContentComment).where(
                    ContentComment.id == parent_id,
                    ContentComment.content_id == content.id,
                    ContentComment.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if parent is None:
            raise AppError("invalid_parent", "回复目标不存在", 400)
        if parent.parent_id is not None:
            raise AppError("invalid_parent", "只支持一层回复", 400)

    anchor = (
        build_anchor(body, payload.anchor.start, payload.anchor.end)
        if payload.anchor is not None
        else None
    )
    comment = ContentComment(
        tenant_id=user.tenant_id,
        content_id=content.id,
        version=version_no,
        parent_id=parent_id,
        body=payload.body.strip(),
        anchor=anchor,
        author_user_id=user.id,
        author_name=(user.display_name or user.email)[:40],
        is_guest=False,
    )
    session.add(comment)
    await session.commit()
    await session.refresh(comment)
    return _comment_out(comment, locate_anchor(body, anchor))


@router.patch("/comments/{comment_id}", response_model=CommentOut)
async def resolve_comment(
    comment_id: str,
    payload: ResolveIn,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentOut:
    comment = await _owned_comment(session, comment_id, user)
    if payload.resolved:
        comment.resolved_at = datetime.now(UTC)
        comment.resolved_by = str(user.id)
    else:
        comment.resolved_at = None
        comment.resolved_by = ""
    await session.commit()
    await session.refresh(comment)
    body = await _version_body(session, comment.content_id, comment.version)
    return _comment_out(comment, locate_anchor(body, comment.anchor))


@router.delete("/comments/{comment_id}", status_code=204)
async def delete_comment(
    comment_id: str,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    comment = await _owned_comment(session, comment_id, user)
    is_author = comment.author_user_id == user.id
    if not is_author and not has_role(user, "admin"):
        raise AppError("forbidden", "只能删除自己的评论", 403)
    await session.delete(comment)
    await session.commit()
    return Response(status_code=204)


@router.get(
    "/contents/{content_id}/versions/{a}/diff/{b}",
    response_model=VersionDiffOut,
)
async def version_diff(
    content_id: str,
    a: int,
    b: int,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> VersionDiffOut:
    content = await load_owned_content(session, content_id, user)
    old = await _version_body(session, content.id, a)
    new = await _version_body(session, content.id, b)
    return VersionDiffOut(a=a, b=b, segments=line_diff(old, new))
