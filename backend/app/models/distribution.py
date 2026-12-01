"""分发域模型：一份内容版本到 N 个平台账号的任务与目标。"""

import uuid

from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped


class DistributionTask(TenantScoped):
    __tablename__ = "distribution_tasks"
    __table_args__ = (
        Index("ix_distribution_tasks_tenant_created", "tenant_id", "created_at"),
    )

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("contents.id", ondelete="CASCADE"),
        index=True,
    )
    content_version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(32), default="draft")
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True))
    summary: Mapped[dict] = mapped_column(JSONType, default=dict)


class DistributionTarget(TenantScoped):
    __tablename__ = "distribution_targets"
    __table_args__ = (
        UniqueConstraint(
            "task_id",
            "platform",
            "account_id",
            name="uq_distribution_targets_task_platform_account",
        ),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("distribution_tasks.id", ondelete="CASCADE"),
        index=True,
    )
    platform: Mapped[str] = mapped_column(String(32))
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("platform_accounts.id", ondelete="RESTRICT"),
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("publish_jobs.id", ondelete="RESTRICT"),
    )
    status: Mapped[str] = mapped_column(String(32), default="draft")
    error_code: Mapped[str] = mapped_column(String(64), default="")
