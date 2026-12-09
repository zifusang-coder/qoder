"""公众号文章与留言 API：列表、同步、回复、精选、删除、开关与能力探测。"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.publish import PlatformAccount
from app.models.user import User
from app.models.wechat import WechatArticle, WechatComment
from app.permissions import admin_access, editor_access, viewer_access
from app.publish.base import PublishConfigError
from app.publish.credentials import load_credential
from app.services.audit import record_best_effort
from app.services.wechat_articles import (
    account_sync_lock,
    link_manual_article,
    sync_article_comments,
    sync_recent_articles,
)
from app.services.wechat_comments import (
    WechatCommentError,
    comment_action,
    comment_token,
    map_comment_error,
    parse_user_comment_id,
    probe_comment_capability,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/wechat", tags=["wechat-comments"])
MAX_ARTICLES = 100


class ArticleOut(BaseModel):
    id: str
    account_id: str
    job_id: str | None
    title: str
    article_url: str
    publish_id: str | None
    article_id: str | None
    msg_data_id: str | None
    published_at: datetime | None
    comment_capability: str
    synced_at: datetime | None
    comment_count: int = 0


class ArticleList(BaseModel):
    items: list[ArticleOut]


class CommentOut(BaseModel):
    id: str
    article_id: str
    nickname: str
    content: str
    platform_created_at: datetime | None
    is_elected: bool
    reply_content: str
    reply_at: datetime | None


class SyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: uuid.UUID | None = None
    article_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    article_url: str | None = Field(default=None, max_length=1000)
    title: str | None = Field(default=None, max_length=300)
    msg_data_id: str | None = Field(default=None, max_length=100)


class SyncOut(BaseModel):
    articles: int
    comments: int
    denied: bool = False
    unsupported: int = 0


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=600)


class ElectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    elected: bool


class SwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open: bool


class CommentTestOut(BaseModel):
    capability: str
    ok: bool


def _comment_out(row: WechatComment) -> CommentOut:
    return CommentOut(
        id=str(row.id),
        article_id=str(row.article_id),
        nickname=row.nickname or "读者",
        content=row.content,
        platform_created_at=row.platform_created_at,
        is_elected=row.is_elected,
        reply_content=row.reply_content,
        reply_at=row.reply_at,
    )


def _article_out(row: WechatArticle, comment_count: int) -> ArticleOut:
    return ArticleOut(
        id=str(row.id),
        account_id=str(row.account_id),
        job_id=str(row.job_id) if row.job_id else None,
        title=row.title,
        article_url=row.article_url,
        publish_id=row.publish_id,
        article_id=row.article_id,
        msg_data_id=row.msg_data_id,
        published_at=row.published_at,
        comment_capability=row.comment_capability,
        synced_at=row.synced_at,
        comment_count=comment_count,
    )


def _empty_summary() -> dict:
    return {"articles": 0, "comments": 0, "denied": False, "unsupported": 0}


def _merge_summary(summary: dict, result: dict) -> None:
    summary["articles"] += result["articles"]
    summary["comments"] += result["comments"]
    summary["denied"] = summary["denied"] or result["denied"]
    summary["unsupported"] += result["unsupported"]


async def _owned_article(
    session: AsyncSession, article_id: uuid.UUID, tenant_id: str
) -> WechatArticle:
    row = (
        await session.execute(
            select(WechatArticle).where(
                WechatArticle.id == article_id,
                WechatArticle.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("article_not_found", "文章不存在", 404)
    return row


async def _owned_comment(
    session: AsyncSession, comment_id: uuid.UUID, tenant_id: str
) -> WechatComment:
    row = (
        await session.execute(
            select(WechatComment).where(
                WechatComment.id == comment_id,
                WechatComment.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("comment_not_found", "留言不存在", 404)
    return row


async def _account_for(
    session: AsyncSession, article: WechatArticle, tenant_id: str
) -> PlatformAccount:
    account = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == article.account_id,
                PlatformAccount.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if account is None or account.status != "active":
        raise AppError("account_inactive", "公众号账号已停用", 409)
    return account


async def _run_comment_action(
    article: WechatArticle,
    account: PlatformAccount,
    action: str,
    *,
    user_comment_id: int | None = None,
    content: str | None = None,
) -> None:
    if not article.msg_data_id:
        raise AppError(
            "wechat_comment_unsupported",
            "该文章缺少留言定位信息，请先同步文章或手动关联",
            409,
        )
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from None
    try:
        async with httpx.AsyncClient() as client:
            token = await comment_token(client, creds)
            await comment_action(
                client,
                token,
                action,
                msg_data_id=article.msg_data_id,
                user_comment_id=user_comment_id,
                content=content,
                index=article.article_index,
            )
    except WechatCommentError as exc:
        raise map_comment_error(exc) from None


async def _resync(
    session: AsyncSession, article: WechatArticle, account: PlatformAccount
) -> None:
    """操作成功后重新拉取该文章留言；失败只回滚，不影响已成功的平台操作。"""
    try:
        async with account_sync_lock(
            session, article.tenant_id, article.account_id
        ):
            await sync_article_comments(session, article, account)
    except WechatCommentError:
        await session.rollback()
    except IntegrityError:
        # sync_article_comments 内部已重试一次，再次冲突说明仍有并发写入方；
        # 保留平台操作结果，仅放弃本次本地刷新。
        logger.warning("留言重同步并发冲突 article=%s", article.id)
        await session.rollback()


@router.get("/articles", response_model=ArticleList)
async def list_articles(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ArticleList:
    counts = (
        select(WechatComment.article_id, func.count().label("total"))
        .where(WechatComment.tenant_id == user.tenant_id)
        .group_by(WechatComment.article_id)
        .subquery()
    )
    cutoff = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await session.execute(
            select(WechatArticle, func.coalesce(counts.c.total, 0))
            .outerjoin(counts, counts.c.article_id == WechatArticle.id)
            .where(
                WechatArticle.tenant_id == user.tenant_id,
                or_(
                    WechatArticle.published_at.is_(None),
                    WechatArticle.published_at >= cutoff,
                ),
            )
            .order_by(
                WechatArticle.published_at.desc().nulls_last(),
                WechatArticle.created_at.desc(),
            )
            .limit(MAX_ARTICLES)
        )
    ).all()
    return ArticleList(
        items=[_article_out(article, int(total)) for article, total in rows]
    )


@router.post("/articles/sync", response_model=SyncOut)
async def sync_articles(
    request: Request,
    payload: SyncIn | None = None,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> SyncOut:
    data = payload or SyncIn()
    if data.article_url:
        return await _sync_manual(data, request, user, session)
    if data.article_id:
        return await _sync_single_article(data.article_id, request, user, session)
    if data.job_id:
        return await _sync_by_job(data.job_id, request, user, session)
    return await _sync_all_accounts(request, user, session)


async def _sync_manual(
    data: SyncIn, request: Request, user: User, session: AsyncSession
) -> SyncOut:
    if not data.account_id or not data.title:
        raise AppError("validation_error", "手动关联需要 account_id 与 title", 422)
    account = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == data.account_id,
                PlatformAccount.tenant_id == user.tenant_id,
                PlatformAccount.platform == "wechat",
            )
        )
    ).scalar_one_or_none()
    if account is None:
        raise AppError("account_not_found", "公众号账号不存在", 404)
    if account.status != "active":
        raise AppError("account_inactive", "公众号账号已停用", 409)
    summary = _empty_summary()
    try:
        async with account_sync_lock(session, account.tenant_id, account.id):
            article = await link_manual_article(
                session,
                account=account,
                title=data.title,
                article_url=data.article_url,
                msg_data_id=data.msg_data_id,
            )
            result = await sync_article_comments(session, article, account)
    except WechatCommentError as exc:
        raise map_comment_error(exc) from None
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from None
    summary["articles"] = 1
    summary["comments"] = result["fetched"]
    summary["denied"] = result["denied"]
    summary["unsupported"] = 1 if result["unsupported"] else 0
    await _record_sync(
        session,
        user=user,
        request=request,
        mode="manual",
        resource_id=str(article.id),
        summary=summary,
    )
    return SyncOut(**summary)


async def _sync_single_article(
    article_id: uuid.UUID, request: Request, user: User, session: AsyncSession
) -> SyncOut:
    article = await _owned_article(session, article_id, user.tenant_id)
    account = await _account_for(session, article, user.tenant_id)
    summary = _empty_summary()
    try:
        async with account_sync_lock(session, account.tenant_id, account.id):
            result = await sync_article_comments(session, article, account)
    except WechatCommentError as exc:
        raise map_comment_error(exc) from None
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from None
    summary["articles"] = 1
    summary["comments"] = result["fetched"]
    summary["denied"] = result["denied"]
    summary["unsupported"] = 1 if result["unsupported"] else 0
    await _record_sync(
        session,
        user=user,
        request=request,
        mode="single",
        resource_id=str(article.id),
        summary=summary,
    )
    return SyncOut(**summary)


async def _sync_by_job(
    job_id: uuid.UUID, request: Request, user: User, session: AsyncSession
) -> SyncOut:
    article = (
        await session.execute(
            select(WechatArticle).where(
                WechatArticle.job_id == job_id,
                WechatArticle.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if article is None:
        raise AppError(
            "wechat_comment_unsupported",
            "该任务没有可定位文章，请开启 freepublish 后发布或用 URL 手动关联",
            409,
        )
    return await _sync_single_article(article.id, request, user, session)


async def _sync_all_accounts(
    request: Request, user: User, session: AsyncSession
) -> SyncOut:
    accounts = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.tenant_id == user.tenant_id,
                PlatformAccount.platform == "wechat",
                PlatformAccount.status == "active",
            )
        )
    ).scalars().all()
    summary = _empty_summary()
    for account in accounts:
        try:
            async with account_sync_lock(session, account.tenant_id, account.id):
                result = await sync_recent_articles(session, account)
        except WechatCommentError as exc:
            raise map_comment_error(exc) from None
        except PublishConfigError as exc:
            raise AppError("account_misconfigured", str(exc), 409) from None
        _merge_summary(summary, result)
    await _record_sync(
        session,
        user=user,
        request=request,
        mode="all",
        resource_id="all",
        summary=summary,
    )
    return SyncOut(**summary)


async def _record_sync(
    session: AsyncSession,
    *,
    user: User,
    request: Request,
    mode: str,
    resource_id: str,
    summary: dict,
) -> None:
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.article.sync",
        actor=user,
        resource_type="wechat_article",
        resource_id=resource_id,
        detail={"mode": mode, **summary},
        request=request,
    )


@router.get("/articles/{article_id}/comments", response_model=list[CommentOut])
async def list_comments(
    article_id: uuid.UUID,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[CommentOut]:
    article = await _owned_article(session, article_id, user.tenant_id)
    rows = (
        await session.execute(
            select(WechatComment)
            .where(
                WechatComment.article_id == article.id,
                WechatComment.tenant_id == user.tenant_id,
            )
            .order_by(
                WechatComment.platform_created_at.asc().nulls_last(),
                WechatComment.id.asc(),
            )
        )
    ).scalars().all()
    return [_comment_out(row) for row in rows]


async def _comment_context(
    session: AsyncSession, comment_id: uuid.UUID, tenant_id: str
) -> tuple[WechatComment, WechatArticle, PlatformAccount]:
    row = await _owned_comment(session, comment_id, tenant_id)
    article = await _owned_article(session, row.article_id, tenant_id)
    account = await _account_for(session, article, tenant_id)
    return row, article, account


@router.post("/comments/{comment_id}/reply", response_model=CommentOut)
async def reply_comment(
    comment_id: uuid.UUID,
    payload: ReplyIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentOut:
    row, article, account = await _comment_context(
        session, comment_id, user.tenant_id
    )
    user_comment_id = parse_user_comment_id(row.platform_comment_id)
    await _run_comment_action(
        article,
        account,
        "reply",
        user_comment_id=user_comment_id,
        content=payload.content,
    )
    await _resync(session, article, account)
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.comment.reply",
        actor=user,
        resource_type="wechat_comment",
        resource_id=str(row.id),
        detail={"article_id": str(article.id), "comment_id": str(row.id)},
        request=request,
    )
    await session.refresh(row)
    return _comment_out(row)


@router.post("/comments/{comment_id}/elect", response_model=CommentOut)
async def elect_comment(
    comment_id: uuid.UUID,
    payload: ElectIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentOut:
    row, article, account = await _comment_context(
        session, comment_id, user.tenant_id
    )
    user_comment_id = parse_user_comment_id(row.platform_comment_id)
    action = "elect" if payload.elected else "unelect"
    await _run_comment_action(
        article, account, action, user_comment_id=user_comment_id
    )
    await _resync(session, article, account)
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action=f"wechat.comment.{action}",
        actor=user,
        resource_type="wechat_comment",
        resource_id=str(row.id),
        detail={"article_id": str(article.id), "comment_id": str(row.id)},
        request=request,
    )
    await session.refresh(row)
    return _comment_out(row)


@router.post("/comments/{comment_id}/delete", status_code=204)
async def delete_comment(
    comment_id: uuid.UUID,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row, article, account = await _comment_context(
        session, comment_id, user.tenant_id
    )
    user_comment_id = parse_user_comment_id(row.platform_comment_id)
    await _run_comment_action(
        article, account, "delete", user_comment_id=user_comment_id
    )
    await _resync(session, article, account)
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.comment.delete",
        actor=user,
        resource_type="wechat_comment",
        resource_id=str(comment_id),
        detail={"article_id": str(article.id), "comment_id": str(comment_id)},
        request=request,
    )
    return Response(status_code=204)


@router.post("/articles/{article_id}/comment-switch", response_model=ArticleOut)
async def comment_switch(
    article_id: uuid.UUID,
    payload: SwitchIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ArticleOut:
    article = await _owned_article(session, article_id, user.tenant_id)
    account = await _account_for(session, article, user.tenant_id)
    action = "open" if payload.open else "close"
    await _run_comment_action(article, account, action)
    await _resync(session, article, account)
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.comment.toggle",
        actor=user,
        resource_type="wechat_article",
        resource_id=str(article.id),
        detail={"article_id": str(article.id), "open": payload.open},
        request=request,
    )
    await session.refresh(article)
    total = (
        await session.execute(
            select(func.count())
            .select_from(WechatComment)
            .where(
                WechatComment.article_id == article.id,
                WechatComment.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one()
    return _article_out(article, int(total))


@router.post("/comment-test", response_model=CommentTestOut)
async def comment_test(
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentTestOut:
    article = (
        await session.execute(
            select(WechatArticle)
            .where(
                WechatArticle.tenant_id == user.tenant_id,
                WechatArticle.msg_data_id.is_not(None),
            )
            .order_by(WechatArticle.published_at.desc().nulls_last())
        )
    ).scalars().first()
    if article is None:
        raise AppError(
            "wechat_comment_no_article",
            "还没有可定位的公众号文章，请先发布或手动关联文章",
            409,
        )
    account = await _account_for(session, article, user.tenant_id)
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from None
    try:
        async with httpx.AsyncClient() as client:
            token = await comment_token(client, creds)
            capability = await probe_comment_capability(
                client, token, article.msg_data_id
            )
    except WechatCommentError as exc:
        raise map_comment_error(exc) from None
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    meta["comment_capability"] = capability
    account.meta = meta
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="account.comment_test",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"capability": capability},
        request=request,
    )
    return CommentTestOut(capability=capability, ok=capability == "available")