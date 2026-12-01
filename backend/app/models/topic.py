import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    JSONType,
    TenantScoped,
    TimestampMixin,
    UtcDateTime,
    UUIDMixin,
)


class TrendItem(Base, UUIDMixin, TimestampMixin):
    """公共热榜条目：全租户共享只读，不挂 tenant_id。"""

    __tablename__ = "trend_items"
    __table_args__ = (
        UniqueConstraint(
            "platform", "external_id", name="uq_trend_items_platform_external"
        ),
    )

    platform: Mapped[str] = mapped_column(String(32), index=True)
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(300))
    url: Mapped[str] = mapped_column(String(500), default="")
    heat: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    extra: Mapped[dict] = mapped_column(JSONType, default=dict)


class TrendWatch(TenantScoped):
    __tablename__ = "trend_watches"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "keyword", "platform", name="uq_trend_watches_keyword"
        ),
    )

    keyword: Mapped[str] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(32), default="")
    min_heat: Mapped[float] = mapped_column(Float, default=0.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class TopicIdea(TenantScoped):
    __tablename__ = "topic_ideas"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "source_trend_id",
            "watch_id",
            name="uq_topic_ideas_source",
        ),
        Index("ix_topic_ideas_source_run_id", "source_run_id"),
    )

    title: Mapped[str] = mapped_column(String(300))
    angle: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="suggested")
    source_trend_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trend_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    watch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trend_watches.id", ondelete="SET NULL"),
        nullable=True,
    )
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )