"""汇总需要人工关注的事项，供通知铃铛与 SSE 流共用。

平台错误文本可能回显凭据，通知只保留内容标题与平台信息，
详细原因仍留在各自页面的受控展示里。
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.agent import AgentApproval, AgentRun
from app.models.analytics import AnalyticsUnmatchedArticle
from app.models.media import MediaJob
from app.models.project import Content
from app.models.publish import PlatformAccount, PublishJob
from app.models.topic import TopicIdea, TrendSourceHealth
from app.models.workflow import WorkflowApproval, WorkflowRun
from app.services.backup import read_backup_health

FAILURE_WINDOW = timedelta(days=7)
FAILED_PUBLISH_STATUSES = ("precheck_failed", "export_failed", "publish_failed")
ITEM_LIMIT = 30
# 选题建议只是提示性的 info 项，单独限流以免挤掉待审批与失败项；
# 完整的选题列表在 /topics 页面。
TOPIC_FEED_LIMIT = 3
DETAIL_CHARS = 80
# 热榜来源健康是全租户共享的观测数据，连续失败达到阈值即升级为 error 项；
# 恢复通知只保留 24 小时，之后视为常态不再打扰。
TREND_FAILURE_THRESHOLD = 3
TREND_RECOVERY_WINDOW = timedelta(hours=24)
PLATFORM_LABELS = {
    "weibo": "微博",
    "zhihu": "知乎",
    "toutiao": "头条",
    "aggregator": "聚合源",
}

KINDS = (
    "approval",
    "review",
    "failure",
    "topic",
    "metrics_unmatched",
    "trend_source",
    "ops",
)


def _excerpt(text: str, limit: int = DETAIL_CHARS) -> str:
    cleaned = " ".join((text or "").split())
    return cleaned[:limit]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _item(
    *,
    kind: str,
    source: str,
    severity: str,
    title: str,
    detail: str,
    href: str,
    ref: Any,
    at: datetime | None,
) -> dict[str, Any]:
    return {
        "id": f"{kind}:{ref}",
        "kind": kind,
        "source": source,
        "severity": severity,
        "title": title,
        "detail": detail,
        "href": href,
        "created_at": _iso(at),
    }


async def _agent_approval_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(AgentApproval, AgentRun)
            .join(
                AgentRun,
                (AgentRun.id == AgentApproval.run_id)
                & (AgentRun.tenant_id == AgentApproval.tenant_id),
            )
            .where(
                AgentApproval.tenant_id == tenant_id,
                AgentApproval.status == "pending",
            )
            .order_by(AgentApproval.created_at.desc())
            .limit(ITEM_LIMIT)
        )
    ).all()
    items: list[dict] = []
    seen: set = set()
    for approval, run in rows:
        if run.id in seen:
            continue
        seen.add(run.id)
        team = run.mode == "team"
        items.append(
            _item(
                kind="approval",
                source="assistant",
                severity="warn",
                title="团队运行等待审批" if team else "AI 助理等待审批",
                detail=f"{approval.tool_name} · {_excerpt(run.goal)}",
                href=f"/assistant/teams/{run.id}" if team else "/assistant",
                ref=run.id,
                at=approval.created_at,
            )
        )
    return items


async def _workflow_approval_items(
    session: AsyncSession, tenant_id: str
) -> list[dict]:
    rows = (
        await session.execute(
            select(WorkflowApproval, WorkflowRun)
            .join(
                WorkflowRun,
                (WorkflowRun.id == WorkflowApproval.run_id)
                & (WorkflowRun.tenant_id == WorkflowApproval.tenant_id),
            )
            .where(
                WorkflowApproval.tenant_id == tenant_id,
                WorkflowApproval.status == "pending",
            )
            .order_by(WorkflowApproval.created_at.desc())
            .limit(ITEM_LIMIT)
        )
    ).all()
    items: list[dict] = []
    seen: set = set()
    for approval, run in rows:
        if run.id in seen:
            continue
        seen.add(run.id)
        label = approval.title or approval.node_id
        if approval.tool_name:
            label = f"{label} · {approval.tool_name}"
        items.append(
            _item(
                kind="approval",
                source="workflow",
                severity="warn",
                title="工作流等待审批",
                detail=label,
                href=f"/workflows/{run.workflow_id}/runs/{run.id}",
                ref=run.id,
                at=approval.created_at,
            )
        )
    return items


async def _review_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(PublishJob, Content)
            .join(
                Content,
                (Content.id == PublishJob.content_id)
                & (Content.tenant_id == PublishJob.tenant_id),
            )
            .where(
                PublishJob.tenant_id == tenant_id,
                PublishJob.status == "awaiting_review",
            )
            .order_by(PublishJob.updated_at.desc())
            .limit(ITEM_LIMIT)
        )
    ).all()
    return [
        _item(
            kind="review",
            source="publish",
            severity="warn",
            title="发布任务等待审核",
            detail=f"{_excerpt(content.title) or '未命名内容'} · {job.platform}",
            href="/publish",
            ref=job.id,
            at=job.updated_at,
        )
        for job, content in rows
    ]


async def _failure_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    cutoff = datetime.now(UTC) - FAILURE_WINDOW
    items: list[dict] = []

    publish_rows = (
        await session.execute(
            select(PublishJob, Content)
            .join(
                Content,
                (Content.id == PublishJob.content_id)
                & (Content.tenant_id == PublishJob.tenant_id),
            )
            .where(
                PublishJob.tenant_id == tenant_id,
                PublishJob.status.in_(FAILED_PUBLISH_STATUSES),
                PublishJob.updated_at >= cutoff,
            )
            .order_by(PublishJob.updated_at.desc())
            .limit(ITEM_LIMIT)
        )
    ).all()
    items.extend(
        _item(
            kind="failure",
            source="publish",
            severity="error",
            title="发布任务失败",
            detail=f"{_excerpt(content.title) or '未命名内容'} · {job.platform}",
            href="/publish",
            ref=job.id,
            at=job.updated_at,
        )
        for job, content in publish_rows
    )

    agent_rows = (
        await session.execute(
            select(AgentRun)
            .where(
                AgentRun.tenant_id == tenant_id,
                AgentRun.status == "failed",
                func.coalesce(AgentRun.finished_at, AgentRun.updated_at) >= cutoff,
            )
            .order_by(func.coalesce(AgentRun.finished_at, AgentRun.updated_at).desc())
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    items.extend(
        _item(
            kind="failure",
            source="assistant",
            severity="error",
            title="AI 助理运行失败",
            detail=_excerpt(run.goal),
            href="/assistant",
            ref=run.id,
            at=run.finished_at or run.updated_at,
        )
        for run in agent_rows
    )

    workflow_rows = (
        await session.execute(
            select(WorkflowRun)
            .where(
                WorkflowRun.tenant_id == tenant_id,
                WorkflowRun.status == "failed",
                func.coalesce(WorkflowRun.finished_at, WorkflowRun.updated_at)
                >= cutoff,
            )
            .order_by(
                func.coalesce(WorkflowRun.finished_at, WorkflowRun.updated_at).desc()
            )
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    items.extend(
        _item(
            kind="failure",
            source="workflow",
            severity="error",
            title="工作流运行失败",
            detail=f"运行 {str(run.id)[:8]}",
            href=f"/workflows/{run.workflow_id}/runs/{run.id}",
            ref=run.id,
            at=run.finished_at or run.updated_at,
        )
        for run in workflow_rows
    )

    media_rows = (
        await session.execute(
            select(MediaJob)
            .where(
                MediaJob.tenant_id == tenant_id,
                MediaJob.status == "failed",
                or_(
                    MediaJob.finished_at >= cutoff,
                    (MediaJob.finished_at.is_(None))
                    & (MediaJob.updated_at >= cutoff),
                ),
            )
            .order_by(func.coalesce(MediaJob.finished_at, MediaJob.updated_at).desc())
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    items.extend(
        _item(
            kind="failure",
            source="media",
            severity="error",
            title="媒体任务失败",
            detail=f"{job.skill_id}",
            href=f"/projects/{job.project_id}",
            ref=job.id,
            at=job.finished_at or job.updated_at,
        )
        for job in media_rows
    )
    return items


WECHAT_ERROR_LABELS = {
    "wechat_metrics_denied": "接口权限不足",
    "wechat_ip_not_allowed": "IP 白名单未放行",
    "wechat_rate_limited": "调用频率受限",
    "wechat_metrics_failed": "接口调用失败",
}


async def _wechat_metrics_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    """公众号指标回收失败项：只展示固定文案与账号名，不回显 token/URL。"""
    cutoff = datetime.now(UTC) - FAILURE_WINDOW
    rows = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.tenant_id == tenant_id,
                PlatformAccount.platform == "wechat",
                PlatformAccount.status == "active",
            )
        )
    ).scalars().all()
    items: list[dict] = []
    for account in rows:
        meta = account.meta if isinstance(account.meta, dict) else {}
        error = meta.get("metrics_last_error")
        if not isinstance(error, dict):
            continue
        try:
            at = datetime.fromisoformat(str(error.get("at")))
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if at < cutoff:
            continue
        code = str(error.get("code") or "")
        items.append(
            _item(
                kind="failure",
                source="wechat",
                severity="error",
                title="公众号数据回收失败",
                detail=f"{account.name} · {WECHAT_ERROR_LABELS.get(code, code)}",
                href="/analytics",
                ref=f"{account.id}:{code}",
                at=at,
            )
        )
    return items


def _sort_key(item: dict[str, Any]) -> str:
    return item["created_at"] or ""


async def _topic_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(TopicIdea)
            .where(
                TopicIdea.tenant_id == tenant_id,
                TopicIdea.status == "suggested",
                TopicIdea.created_at >= datetime.now(UTC) - FAILURE_WINDOW,
            )
            .order_by(TopicIdea.created_at.desc())
            .limit(min(ITEM_LIMIT, TOPIC_FEED_LIMIT))
        )
    ).scalars().all()
    return [
        _item(
            kind="topic",
            source="topic",
            severity="info",
            title="新的热点选题建议",
            detail=_excerpt(row.title),
            href="/topics",
            ref=row.id,
            at=row.created_at,
        )
        for row in rows
    ]


async def _unmatched_metrics_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(AnalyticsUnmatchedArticle)
            .where(
                AnalyticsUnmatchedArticle.tenant_id == tenant_id,
                AnalyticsUnmatchedArticle.resolved_at.is_(None),
            )
            .order_by(AnalyticsUnmatchedArticle.published_at.desc())
            .limit(min(ITEM_LIMIT, 5))
        )
    ).scalars().all()
    return [
        _item(
            kind="metrics_unmatched",
            source="metrics",
            severity="info",
            title="公众号数据未匹配文章",
            detail=_excerpt(row.title),
            href="/analytics",
            ref=row.id,
            at=row.created_at,
        )
        for row in rows
    ]


async def _metrics_disabled_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.tenant_id == tenant_id,
                PlatformAccount.platform == "wechat",
                PlatformAccount.status == "active",
            )
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    return [
        _item(
            kind="failure",
            source="metrics",
            severity="error",
            title="公众号数据回收已停用",
            detail=f"{account.name} · 权限不足，请在账号设置重测",
            href="/accounts",
            ref=account.id,
            at=account.updated_at,
        )
        for account in rows
        if isinstance(account.meta, dict)
        and account.meta.get("metrics_capability") == "unavailable"
    ]


async def _trend_source_items(session: AsyncSession) -> list[dict]:
    """热榜来源健康通知：全租户共享表，不做租户过滤。

    连续失败达到阈值升级为 error 项；恢复通知在 24 小时窗口内
    提示为 info 项。恢复时失败计数已清零，两种状态互斥。
    """
    rows = (
        await session.execute(select(TrendSourceHealth).limit(ITEM_LIMIT))
    ).scalars().all()
    items: list[dict] = []
    for row in rows:
        label = PLATFORM_LABELS.get(row.platform, row.platform)
        if row.consecutive_failures >= TREND_FAILURE_THRESHOLD:
            items.append(
                _item(
                    kind="trend_source",
                    source="trends",
                    severity="error",
                    title="热榜来源持续失败",
                    detail=f"{label} · 连续失败 {row.consecutive_failures} 次",
                    href="/topics",
                    ref=row.platform,
                    at=row.updated_at,
                )
            )
        elif (
            row.recovered_at is not None
            and row.recovered_at >= datetime.now(UTC) - TREND_RECOVERY_WINDOW
        ):
            items.append(
                _item(
                    kind="trend_source",
                    source="trends",
                    severity="info",
                    title="热榜来源已恢复",
                    detail=f"{label} · 已恢复抓取",
                    href="/topics",
                    ref=f"{row.platform}:recovered",
                    at=row.recovered_at,
                )
            )
    return items


async def _ops_items() -> list[dict]:
    """平台运维告警：备份新鲜度。仅平台管理员可见，且需显式启用检查。"""
    settings = get_settings()
    if not settings.backup_check_enabled:
        return []
    health = await asyncio.to_thread(
        read_backup_health,
        settings.backup_status_path,
        now=datetime.now(UTC),
        max_age_hours=settings.backup_max_age_hours,
    )
    if health.ok:
        return []
    if health.reason == "stale":
        detail = (
            f"最近成功备份 {health.age_hours:.1f} 小时前，"
            f"超过 {settings.backup_max_age_hours} 小时阈值"
        )
    elif health.reason == "missing":
        detail = "备份状态文件缺失，备份任务可能未安装"
    elif health.reason == "failed":
        detail = "最近一次备份失败，请查看备份日志"
    else:
        detail = "备份状态文件无法解析"
    title = "生产备份未更新" if health.reason in ("missing", "stale") else "生产备份失败"
    return [
        _item(
            kind="ops",
            source="backup",
            severity="error",
            title=title,
            detail=detail,
            href="/settings",
            ref="backup",
            # missing/unreadable/invalid 时没有 finished_at，用当前时间兜底，
            # 避免最严重的告警因 created_at 为空被排到最后。
            at=health.finished_at or datetime.now(UTC),
        )
    ]


def _finalize_items(items: list[dict]) -> dict[str, Any]:
    """排序、计数并按 ITEM_LIMIT 截断。

    counts 基于完整列表计算，不受截断影响；ops 告警不受限额约束，
    避免较早的备份告警被大量业务项挤出。
    """
    sorted_items = sorted(items, key=_sort_key, reverse=True)
    counts = {kind: 0 for kind in KINDS}
    for item in sorted_items:
        counts[item["kind"]] += 1
    limited = [i for i in sorted_items if i["kind"] != "ops"][:ITEM_LIMIT]
    limited += [i for i in sorted_items if i["kind"] == "ops"]
    # ops 在截断后追加，需重新排序，避免新的备份告警沉到底部。
    limited.sort(key=_sort_key, reverse=True)
    return {"items": limited, "counts": counts}


async def collect_notifications(
    session: AsyncSession, tenant_id: str, *, include_ops: bool = False
) -> dict[str, Any]:
    items: list[dict] = []
    items.extend(await _agent_approval_items(session, tenant_id))
    items.extend(await _workflow_approval_items(session, tenant_id))
    items.extend(await _review_items(session, tenant_id))
    items.extend(await _failure_items(session, tenant_id))
    items.extend(await _topic_items(session, tenant_id))
    items.extend(await _unmatched_metrics_items(session, tenant_id))
    items.extend(await _metrics_disabled_items(session, tenant_id))
    items.extend(await _wechat_metrics_items(session, tenant_id))
    items.extend(await _trend_source_items(session))
    if include_ops:
        items.extend(await _ops_items())
    return _finalize_items(items)
