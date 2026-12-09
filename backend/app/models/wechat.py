import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, UtcDateTime


class WechatTheme(TenantScoped):
    __tablename__ = "wechat_themes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_wechat_themes_tenant_name"),
    )

    name: Mapped[str] = mapped_column(String(50))
    tokens: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class WechatArticle(TenantScoped):
    __tablename__ = "wechat_articles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "account_id", "publish_id",
            name="uq_wechat_articles_publish",
        ),
        Index("ix_wechat_articles_tenant_published", "tenant_id", "published_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("platform_accounts.id", ondelete="CASCADE"),
        index=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("publish_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    publish_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    article_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    msg_data_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    article_index: Mapped[int] = mapped_column(Integer, default=0)
    article_url: Mapped[str] = mapped_column(String(1000), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    published_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    comment_capability: Mapped[str] = mapped_column(String(16), default="unknown")
    synced_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class WechatComment(TenantScoped):
    __tablename__ = "wechat_comments"
    __table_args__ = (
        UniqueConstraint(
            "article_id", "platform_comment_id", name="uq_wechat_comments_platform"
        ),
        Index("ix_wechat_comments_tenant_article", "tenant_id", "article_id"),
    )

    article_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wechat_articles.id", ondelete="CASCADE"),
        index=True,
    )
    platform_comment_id: Mapped[str] = mapped_column(String(64))
    nickname: Mapped[str] = mapped_column(String(64), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    platform_created_at: Mapped[datetime | None] = mapped_column(
        UtcDateTime, nullable=True
    )
    is_elected: Mapped[bool] = mapped_column(Boolean, default=False)
    reply_content: Mapped[str] = mapped_column(Text, default="")
    reply_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    synced_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
