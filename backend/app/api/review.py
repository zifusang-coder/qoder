import uuid
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.projects import _content_out
from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset
from app.models.project import Content, ContentVersion
from app.models.review import ContentComment, ReviewShare
from app.models.user import User
from app.permissions import editor_access, has_role, viewer_access
from app.services.audit import record
from app.services.ratelimit import GuestCommentLimiter, get_guest_limiter
from app.services.review import (
    CONTENT_STATUS_FLOW,
    SHARE_EXPIRY_DAYS,
    SHARE_SCOPES,
    build_anchor,
    build_file_url,
    build_share_token,
    image_refs,
    line_diff,
    load_owned_content,
    load_share,
    locate_anchor,
    touch_share,
    verify_file_ref,
)
from app.storage import StorageBackend, StorageError, StorageNotFound, get_storage

router = APIRouter(tags=["review"])
public_router = APIRouter(prefix="/public/review", tags=["review-public"])

PUBLIC_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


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


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["in_review", "approved"]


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


def _public_comment_out(comment: ContentComment, located: dict) -> CommentOut:
    out = _comment_out(comment, located)
    if not comment.is_guest and "@" in out.author_name:
        out = out.model_copy(update={"author_name": "成员"})
    return out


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
        author_name=(user.display_name or "成员")[:40],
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


@router.patch("/contents/{content_id}/status")
async def update_status(
    content_id: str,
    payload: StatusIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
):
    content = await load_owned_content(session, content_id, user)
    if payload.status == content.status:
        return _content_out(content)
    allowed = CONTENT_STATUS_FLOW.get(content.status, set())
    if payload.status not in allowed:
        raise AppError(
            "invalid_status_transition",
            f"不允许从 {content.status} 流转到 {payload.status}",
            409,
        )
    previous = content.status
    content.status = payload.status
    await record(
        session,
        tenant_id=user.tenant_id,
        action="content.review_status",
        actor=user,
        resource_type="content",
        resource_id=str(content.id),
        detail={"from": previous, "to": payload.status},
        request=request,
    )
    await session.commit()
    await session.refresh(content)
    return _content_out(content)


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


ShareScope = Literal["view", "comment"]


class ShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: ShareScope = "view"
    expires_in_days: Literal[1, 7, 30] = 7


class ShareOut(BaseModel):
    id: str
    token: str
    path: str
    scope: str
    expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    use_count: int
    expired: bool


class ShareList(BaseModel):
    items: list[ShareOut]


def _share_out(row: ReviewShare) -> ShareOut:
    # iat 取自创建时间，保证同一分享每次列举都签发同样的 token
    token = build_share_token(
        jti=row.token_jti,
        content_id=str(row.content_id),
        tenant_id=row.tenant_id,
        scope=row.scope,
        expires_at=row.expires_at,
        now=row.created_at,
    )
    expired = row.revoked_at is not None or row.expires_at <= datetime.now(UTC)
    return ShareOut(
        id=str(row.id),
        token=token,
        path=f"/review/{token}",
        scope=row.scope,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        last_used_at=row.last_used_at,
        use_count=row.use_count,
        expired=expired,
    )


async def _owned_share(
    session: AsyncSession, share_id: str, user: User
) -> ReviewShare:
    try:
        parsed = uuid.UUID(share_id)
    except (ValueError, TypeError):
        raise AppError("review_share_not_found", "审稿链接不存在", 404) from None
    row = (
        await session.execute(
            select(ReviewShare).where(
                ReviewShare.id == parsed,
                ReviewShare.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("review_share_not_found", "审稿链接不存在", 404)
    return row


@router.post(
    "/contents/{content_id}/review-shares",
    response_model=ShareOut,
    status_code=201,
)
async def create_share(
    content_id: str,
    payload: ShareIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ShareOut:
    content = await load_owned_content(session, content_id, user)
    if (
        payload.scope not in SHARE_SCOPES
        or payload.expires_in_days not in SHARE_EXPIRY_DAYS
    ):
        raise AppError("invalid_scope", "审稿链接参数不合法", 400)
    now = datetime.now(UTC)
    row = ReviewShare(
        tenant_id=user.tenant_id,
        content_id=content.id,
        scope=payload.scope,
        token_jti=uuid.uuid4().hex,
        expires_at=now + timedelta(days=payload.expires_in_days),
        created_by=str(user.id),
        use_count=0,
    )
    session.add(row)
    await session.flush()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="review_share.create",
        actor=user,
        resource_type="review_share",
        resource_id=str(row.id),
        detail={"scope": payload.scope, "expires_in_days": payload.expires_in_days},
        request=request,
    )
    await session.commit()
    await session.refresh(row)
    return _share_out(row)


@router.get("/contents/{content_id}/review-shares", response_model=ShareList)
async def list_shares(
    content_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ShareList:
    content = await load_owned_content(session, content_id, user)
    rows = (
        (
            await session.execute(
                select(ReviewShare)
                .where(
                    ReviewShare.content_id == content.id,
                    ReviewShare.tenant_id == user.tenant_id,
                )
                .order_by(ReviewShare.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return ShareList(items=[_share_out(row) for row in rows])


@router.delete("/review-shares/{share_id}", status_code=204)
async def revoke_share(
    share_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _owned_share(session, share_id, user)
    if row.created_by != str(user.id) and not has_role(user, "admin"):
        raise AppError("forbidden", "只能吊销自己创建的审稿链接", 403)
    row.revoked_at = datetime.now(UTC)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="review_share.revoke",
        actor=user,
        resource_type="review_share",
        resource_id=str(row.id),
        detail={"scope": row.scope},
        request=request,
    )
    await session.commit()
    return Response(status_code=204)


class PublicReviewOut(BaseModel):
    content_id: str
    title: str
    platform: str
    version: int
    body: str
    comments: CommentList
    files: dict[str, str]
    can_comment: bool
    share_scope: str


class GuestCommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    author_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)
    ]
    body: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


def _client_ip(request: Request) -> str:
    if request.client is None or not request.client.host:
        return "unknown"
    return request.client.host


@public_router.get("/{token}", response_model=PublicReviewOut)
async def public_review(
    token: str,
    response: Response,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PublicReviewOut:
    share, _payload = await load_share(session, token)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == share.content_id,
                Content.tenant_id == share.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("review_share_not_found", "审稿链接无效", 404)

    if content.current_version >= 1:
        version = (
            await session.execute(
                select(ContentVersion).where(
                    ContentVersion.content_id == content.id,
                    ContentVersion.version == content.current_version,
                )
            )
        ).scalar_one_or_none()
    else:
        version = None
    body = version.body if version is not None else ""
    version_no = version.version if version is not None else 0

    rows = (
        await session.execute(
            select(ContentComment)
            .where(
                ContentComment.content_id == content.id,
                ContentComment.tenant_id == content.tenant_id,
            )
            .order_by(ContentComment.created_at)
        )
    ).scalars().all()
    files = {
        ref: build_file_url(token=token, jti=share.token_jti, ref=ref)
        for ref in image_refs(body)
    }
    await touch_share(session, share)
    response.headers["Referrer-Policy"] = "no-referrer"
    return PublicReviewOut(
        content_id=str(content.id),
        title=content.title,
        platform=content.platform,
        version=version_no,
        body=body,
        comments=CommentList(
            items=[
                _public_comment_out(comment, locate_anchor(body, comment.anchor))
                for comment in rows
            ]
        ),
        files=files,
        can_comment=share.scope == "comment",
        share_scope=share.scope,
    )


@public_router.post(
    "/{token}/comments", response_model=CommentOut, status_code=201
)
async def public_comment(
    token: str,
    payload: GuestCommentIn,
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    limiter: GuestCommentLimiter = Depends(get_guest_limiter),  # noqa: B008
) -> CommentOut:
    share, _payload = await load_share(session, token)
    if share.scope != "comment":
        raise AppError(
            "review_share_scope_denied", "该链接只允许查看，不能评论", 403
        )
    ip = _client_ip(request)
    decision = await limiter.check(jti=share.token_jti, ip=ip)
    if not decision.allowed:
        raise AppError(
            "guest_comment_rate_limited",
            "评论过于频繁，请稍后再试",
            429,
            headers={"Retry-After": str(decision.retry_after)},
        )

    content = (
        await session.execute(
            select(Content).where(
                Content.id == share.content_id,
                Content.tenant_id == share.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None or content.current_version < 1:
        raise AppError("invalid_state", "内容还没有可审稿的版本", 409)
    body = (
        await session.execute(
            select(ContentVersion.body).where(
                ContentVersion.content_id == content.id,
                ContentVersion.version == content.current_version,
            )
        )
    ).scalar_one()

    await limiter.record(jti=share.token_jti, ip=ip)
    comment = ContentComment(
        tenant_id=content.tenant_id,
        content_id=content.id,
        version=content.current_version,
        parent_id=None,
        body=payload.body.strip(),
        anchor=None,
        author_user_id=None,
        author_name=payload.author_name.strip()[:40],
        is_guest=True,
    )
    session.add(comment)
    await session.commit()
    await session.refresh(comment)
    return _public_comment_out(comment, locate_anchor(body, None))


@public_router.get("/{token}/files")
async def public_file(
    token: str,
    ref: str,
    exp: int,
    sig: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    share, _payload = await load_share(session, token)
    if not verify_file_ref(share.token_jti, ref, exp, sig):
        raise AppError(
            "review_file_signature_invalid", "图片链接无效或已过期", 403
        )
    content = (
        await session.execute(
            select(Content).where(
                Content.id == share.content_id,
                Content.tenant_id == share.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("review_share_not_found", "审稿链接无效", 404)

    if ref.startswith("nm-asset:"):
        try:
            asset_id = uuid.UUID(ref[len("nm-asset:") :])
        except ValueError:
            raise AppError(
                "review_file_signature_invalid", "图片链接无效或已过期", 403
            ) from None
        asset = (
            await session.execute(
                select(Asset).where(
                    Asset.id == asset_id,
                    Asset.tenant_id == share.tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if asset is None:
            raise AppError("not_found", "图片不存在", 404)
        try:
            data = storage.read_asset(asset.tenant_id, asset.storage_key)
        except StorageNotFound:
            raise AppError("not_found", "图片不存在", 404) from None
        except (StorageError, OSError):
            raise AppError("asset_storage_failed", "图片读取失败", 500) from None
        return Response(
            content=data,
            media_type=asset.mime,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=900",
                "Referrer-Policy": "no-referrer",
            },
        )

    media_type = PUBLIC_IMAGE_TYPES.get(PurePosixPath(ref).suffix.lower())
    if media_type is None:
        raise AppError("unsupported_media_type", "不支持的文件类型", 415)
    try:
        data = storage.read_bytes(str(content.project_id), ref)
    except StorageNotFound:
        raise AppError("not_found", "图片不存在", 404) from None
    except StorageError:
        raise AppError("invalid_ref", "图片路径不合法", 400) from None
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=900",
            "Referrer-Policy": "no-referrer",
        },
    )
