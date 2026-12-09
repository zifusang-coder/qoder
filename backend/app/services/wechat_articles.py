"""公众号文章定位信息落库与留言同步编排。

发布成功后由 ``services.publish.execute_job`` 调用 ``record_published_article``
保存 msg_data_id 等定位信息；留言同步按文章逐篇拉取列表、upsert 本地评论，
仅在列表完整（未截断且条数覆盖 total）时才删除本地陈旧评论。
错误消息只含 errcode/errmsg 摘要，绝不记录 URL、token 或 openid。
"""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models.publish import PlatformAccount
from app.models.wechat import WechatArticle, WechatComment
from app.publish.credentials import load_credential
from app.services.wechat_comments import (
    WechatCommentError,
    comment_token,
    fetch_comments,
    parse_comment,
)
from app.services.wechat_metrics import METRIC_DENIED_CODES

logger = logging.getLogger(__name__)

MAX_URL = 1000
MAX_TITLE = 300
MAX_ARTICLES_PER_ACCOUNT = 50

# SQLite（测试环境）没有 advisory lock，用进程内锁兜底同账号串行；
# PostgreSQL 走会话级 advisory lock，跨进程/多 worker 也互斥。
_PROCESS_LOCKS: dict[int, asyncio.Lock] = {}


def advisory_key(tenant_id, account_id) -> int:
    """tenant_id + account_id 的稳定 64 位有符号整数键（负值也合法）。

    使用 blake2b 而不是内置 ``hash``：后者带进程随机盐，无法跨进程对齐；
    PostgreSQL 的 ``pg_advisory_lock(bigint)`` 与进程内字典都用这个键。
    """
    digest = hashlib.blake2b(
        f"{tenant_id}:{account_id}".encode(), digest_size=8
    ).digest()
    return int.from_bytes(digest, "big", signed=True)


def _process_lock(key: int) -> asyncio.Lock:
    lock = _PROCESS_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _PROCESS_LOCKS[key] = lock
    return lock


@asynccontextmanager
async def account_sync_lock(
    session: AsyncSession, tenant_id, account_id
) -> AsyncIterator[None]:
    """按（租户, 公众号账号）串行化留言同步，避免手动同步与 cron 并发写同一批留言。

    PostgreSQL 使用会话级 ``pg_advisory_lock``，锁挂在一条**独立**的异步连接上：
    ``session.commit()`` 会把 session 的连接归还连接池（之后该连接关闭），因此
    不能借用 ``session.connection()`` 持有跨多次 commit 的会话级锁。这里从
    session 绑定的 AsyncEngine 另取一条 AsyncConnection，在 finally 中解锁，
    异常路径同样释放。SQLite 等其它方言退化为模块级 ``asyncio.Lock``，仅保证
    同进程互斥，测试环境足够。
    """
    key = advisory_key(tenant_id, account_id)
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        async with session.bind.connect() as conn:
            await conn.execute(
                text("SELECT pg_advisory_lock(CAST(:key AS bigint))"),
                {"key": key},
            )
            try:
                yield
            finally:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(CAST(:key AS bigint))"),
                    {"key": key},
                )
        return
    async with _process_lock(key):
        yield


def _validate_article_url(article_url: str) -> str:
    """只接受 http(s) 文章链接，拒绝 javascript:/data: 等可执行 scheme。"""
    text_url = (article_url or "").strip()
    parsed = urlparse(text_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AppError(
            "invalid_article_url",
            "文章链接必须以 http:// 或 https:// 开头",
            422,
        )
    return text_url


def extract_publish_info(raw: dict) -> dict:
    """从 freepublish 返回体提取定位信息，容错多种嵌套形状。

    依次尝试 ``msg_data_id``、``article_detail.msg_data_id``、
    ``article_detail.item[0].msg_data_id``；全部缺失时返回空串。
    """
    detail = raw.get("article_detail") if isinstance(raw.get("article_detail"), dict) else {}
    items = detail.get("item") if isinstance(detail.get("item"), list) else []
    first = items[0] if items and isinstance(items[0], dict) else {}
    msg_data_id = (
        raw.get("msg_data_id")
        or detail.get("msg_data_id")
        or first.get("msg_data_id")
        or ""
    )
    return {
        "publish_id": str(raw.get("publish_id") or ""),
        "article_id": str(raw.get("article_id") or ""),
        "msg_data_id": str(msg_data_id or ""),
        "article_url": str(first.get("article_url") or raw.get("article_url") or ""),
    }


def _truncate(value: str, limit: int) -> str:
    return value[:limit]


async def record_published_article(
    session: AsyncSession,
    *,
    job,
    account: PlatformAccount,
    title: str,
    result,
) -> WechatArticle:
    """落库一次成功发布的文章定位信息；同一 publish_id 幂等 upsert。

    缺少 msg_data_id 时文章仍然落库，但留言能力标记为 unavailable。
    """
    raw = result.raw if isinstance(result.raw, dict) else {}
    info = extract_publish_info(
        {**raw, "publish_id": raw.get("publish_id") or result.external_id}
    )
    if not info["article_url"] and result.url:
        info["article_url"] = result.url
    publish_id = info["publish_id"] or None
    row = None
    if publish_id:
        row = (
            await session.execute(
                select(WechatArticle).where(
                    WechatArticle.tenant_id == account.tenant_id,
                    WechatArticle.account_id == account.id,
                    WechatArticle.publish_id == publish_id,
                )
            )
        ).scalar_one_or_none()
    if row is None:
        row = WechatArticle(
            tenant_id=account.tenant_id,
            account_id=account.id,
            job_id=getattr(job, "id", None),
        )
        session.add(row)
    row.job_id = getattr(job, "id", None) or row.job_id
    row.publish_id = publish_id
    row.article_id = info["article_id"] or None
    row.msg_data_id = info["msg_data_id"] or None
    row.article_url = _truncate(info["article_url"], MAX_URL)
    row.title = _truncate(title or "", MAX_TITLE)
    row.published_at = datetime.now(UTC)
    row.comment_capability = "unknown" if info["msg_data_id"] else "unavailable"
    await session.commit()
    return row


def _mark_account_comment(account: PlatformAccount, state: str) -> None:
    # 先拷贝再改键：在加载出的 dict 上原位改键，committed_state 持同一对象，
    # flush 的相等比较会判定“未变更”而不发 UPDATE，标记就落不了库
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    meta["comment_capability"] = state
    account.meta = meta


async def _sync_article_comments(
    session: AsyncSession,
    article: WechatArticle,
    account: PlatformAccount,
    *,
    now: datetime | None = None,
) -> dict:
    """同步单篇文章留言：upsert 有则更新，列表完整时删除本地陈旧行。"""
    moment = now or datetime.now(UTC)
    result = {"fetched": 0, "denied": False, "unsupported": False, "removed": 0}
    if not article.msg_data_id:
        article.comment_capability = "unavailable"
        await session.commit()
        result["unsupported"] = True
        return result
    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    async with httpx.AsyncClient() as client:
        # token 失败属于账号级错误（含 48001/40164/45009），直接上抛交给调用方
        # 映射；只有拉列表阶段的权限拒绝才降级为 denied，避免把 token 故障
        # 误记成每篇文章都「无留言能力」。
        token = await comment_token(client, creds)
        try:
            data = await fetch_comments(
                client, token, article.msg_data_id, index=article.article_index
            )
        except WechatCommentError as exc:
            if exc.errcode in METRIC_DENIED_CODES:
                article.comment_capability = "unavailable"
                _mark_account_comment(account, "unavailable")
                await session.commit()
                result["denied"] = True
                return result
            raise

    keep: set[str] = set()
    for item in data["items"]:
        parsed = parse_comment(item)
        comment_id = parsed["platform_comment_id"]
        if not comment_id:
            continue
        keep.add(comment_id)
        row = (
            await session.execute(
                select(WechatComment).where(
                    WechatComment.article_id == article.id,
                    WechatComment.platform_comment_id == comment_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = WechatComment(
                tenant_id=article.tenant_id,
                article_id=article.id,
                platform_comment_id=comment_id,
            )
            session.add(row)
        row.content = parsed["content"]
        row.platform_created_at = parsed["platform_created_at"]
        row.is_elected = parsed["is_elected"]
        row.reply_content = parsed["reply_content"]
        row.reply_at = parsed["reply_at"]
        row.synced_at = moment
        result["fetched"] += 1

    # 只有列表完整（未截断且条数覆盖 total）时才删除本地陈旧评论，
    # 防止 total 低报或分页提前结束导致误删仍然存在的留言
    if not data["truncated"] and len(data["items"]) >= data["total"]:
        stale = (
            await session.execute(
                select(WechatComment).where(WechatComment.article_id == article.id)
            )
        ).scalars().all()
        for row in stale:
            if row.platform_comment_id not in keep:
                await session.delete(row)
                result["removed"] += 1

    article.comment_capability = "available"
    article.synced_at = moment
    await session.commit()
    return result


async def sync_article_comments(
    session: AsyncSession,
    article: WechatArticle,
    account: PlatformAccount,
    *,
    now: datetime | None = None,
) -> dict:
    """同步单篇文章留言；唯一约束并发冲突时回滚并重试一次。"""
    article_id = article.id
    account_id = account.id
    try:
        return await _sync_article_comments(session, article, account, now=now)
    except IntegrityError:
        # 另一写入方抢先插入了同一 (article_id, platform_comment_id)：
        # 回滚后重新读取对象再同步一次，避免整个账号同步被中断。
        logger.warning("留言同步唯一约束冲突，重试一次 article=%s", article_id)
        await session.rollback()
        fresh_article = await session.get(
            WechatArticle, article_id, populate_existing=True
        )
        fresh_account = await session.get(
            PlatformAccount, account_id, populate_existing=True
        )
        if fresh_article is None or fresh_account is None:
            raise
        return await _sync_article_comments(
            session, fresh_article, fresh_account, now=now
        )


async def sync_recent_articles(
    session: AsyncSession,
    account: PlatformAccount,
    *,
    now: datetime | None = None,
    days: int = 30,
) -> dict:
    """同步最近 days 天内仍有留言能力的文章；权限拒绝即停止后续调用。

    手动关联的文章没有 ``published_at``，同样纳入每日同步，否则永远只能
    靠用户手动触发。
    """
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(days=days)
    articles = (
        (
            await session.execute(
                select(WechatArticle)
                .where(
                    WechatArticle.tenant_id == account.tenant_id,
                    WechatArticle.account_id == account.id,
                    WechatArticle.comment_capability != "unavailable",
                    or_(
                        WechatArticle.published_at.is_(None),
                        WechatArticle.published_at >= cutoff,
                    ),
                )
                .order_by(
                    WechatArticle.published_at.desc().nulls_last(),
                    WechatArticle.id.desc(),
                )
                .limit(MAX_ARTICLES_PER_ACCOUNT)
            )
        )
        .scalars()
        .all()
    )
    summary = {"articles": 0, "comments": 0, "denied": False, "unsupported": 0}
    for article in articles:
        result = await sync_article_comments(session, article, account, now=moment)
        summary["articles"] += 1
        summary["comments"] += result["fetched"]
        summary["denied"] = summary["denied"] or result["denied"]
        summary["unsupported"] += 1 if result["unsupported"] else 0
        if result["denied"]:
            # 账号级权限已确认不可用，继续调用只会重复失败
            break
    return summary


async def link_manual_article(
    session: AsyncSession,
    *,
    account: PlatformAccount,
    title: str,
    article_url: str,
    msg_data_id: str | None,
) -> WechatArticle:
    """人工补充已发布文章的定位信息（按 account + article_url 幂等 upsert）。"""
    url = _truncate(_validate_article_url(article_url), MAX_URL)
    row = (
        await session.execute(
            select(WechatArticle).where(
                WechatArticle.tenant_id == account.tenant_id,
                WechatArticle.account_id == account.id,
                WechatArticle.article_url == url,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = WechatArticle(
            tenant_id=account.tenant_id,
            account_id=account.id,
            article_url=url,
        )
        session.add(row)
    row.title = _truncate(title or "", MAX_TITLE)
    row.msg_data_id = (msg_data_id or "").strip() or None
    row.comment_capability = "unknown" if row.msg_data_id else "unavailable"
    await session.commit()
    return row