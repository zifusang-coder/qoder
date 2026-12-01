import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped


class AnalyticsSnapshot(TenantScoped):
    __tablename__ = "analytics_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "content_id",
            "platform",
            "captured_at",
            name="uq_analytics_snapshots_tenant_content_platform_date",
        ),
        Index(
            "ix_analytics_snapshots_tenant_content_captured",
            "tenant_id",
            "content_id",
            "captured_at",
        ),
    )

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contents.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(32))
    captured_at: Mapped[date] = mapped_column(Date)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    likes: Mapped[int] = mapped_column(BigInteger, default=0)
    comments: Mapped[int] = mapped_column(BigInteger, default=0)
    shares: Mapped[int] = mapped_column(BigInteger, default=0)
    saves: Mapped[int] = mapped_column(BigInteger, default=0)
    followers_delta: Mapped[int] = mapped_column(BigInteger, default=0)
    raw: Mapped[dict] = mapped_column(JSONType, default=dict)


class AnalyticsImportProfile(TenantScoped):
    __tablename__ = "analytics_import_profiles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "platform",
            "name",
            name="uq_analytics_import_profiles_tenant_platform_name",
        ),
        Index(
            "uq_analytics_import_profiles_tenant_platform_default",
            "tenant_id",
            "platform",
            unique=True,
            postgresql_where=text("is_default"),
            sqlite_where=text("is_default"),
        ),
    )

    name: Mapped[str] = mapped_column(String(50))
    platform: Mapped[str] = mapped_column(String(32))
    mappings: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class AnalyticsUnmatchedArticle(TenantScoped):
    __tablename__ = "analytics_unmatched_articles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "platform",
            "title",
            "published_at",
            name="uq_analytics_unmatched_article",
        ),
    )

    platform: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(300))
    published_at: Mapped[date] = mapped_column(Date)
    metrics: Mapped[dict] = mapped_column(JSONType, default=dict)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    resolved_content_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by: Mapped[str] = mapped_column(String(255), default="")
