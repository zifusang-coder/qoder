"""add wechat articles and comments

Revision ID: c4d5e6f7a8b9
Revises: b3a4c5d6e7f8
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "c4d5e6f7a8b9"
down_revision = "b3a4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "wechat_articles",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("publish_id", sa.String(length=100), nullable=True),
        sa.Column("article_id", sa.String(length=100), nullable=True),
        sa.Column("msg_data_id", sa.String(length=100), nullable=True),
        sa.Column(
            "article_index", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "article_url",
            sa.String(length=1000),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "title", sa.String(length=300), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "comment_capability",
            sa.String(length=16),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["platform_accounts.id"],
            name=op.f("fk_wechat_articles_account_id_platform_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["publish_jobs.id"],
            name=op.f("fk_wechat_articles_job_id_publish_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_wechat_articles")),
        sa.UniqueConstraint(
            "tenant_id",
            "account_id",
            "publish_id",
            name="uq_wechat_articles_publish",
        ),
    )
    op.create_index(
        op.f("ix_wechat_articles_account_id"),
        "wechat_articles",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wechat_articles_job_id"), "wechat_articles", ["job_id"], unique=False
    )
    op.create_index(
        op.f("ix_wechat_articles_tenant_published"),
        "wechat_articles",
        ["tenant_id", "published_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wechat_articles_tenant_id"),
        "wechat_articles",
        ["tenant_id"],
        unique=False,
    )
    op.create_table(
        "wechat_comments",
        sa.Column("article_id", sa.Uuid(), nullable=False),
        sa.Column("platform_comment_id", sa.String(length=64), nullable=False),
        sa.Column(
            "nickname", sa.String(length=64), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("content", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("platform_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_elected", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "reply_content", sa.Text(), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("reply_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["wechat_articles.id"],
            name=op.f("fk_wechat_comments_article_id_wechat_articles"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_wechat_comments")),
        sa.UniqueConstraint(
            "article_id", "platform_comment_id", name="uq_wechat_comments_platform"
        ),
    )
    op.create_index(
        op.f("ix_wechat_comments_article_id"),
        "wechat_comments",
        ["article_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wechat_comments_tenant_article"),
        "wechat_comments",
        ["tenant_id", "article_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_wechat_comments_tenant_id"),
        "wechat_comments",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_wechat_comments_tenant_id"), table_name="wechat_comments")
    op.drop_index(
        op.f("ix_wechat_comments_tenant_article"), table_name="wechat_comments"
    )
    op.drop_index(op.f("ix_wechat_comments_article_id"), table_name="wechat_comments")
    op.drop_table("wechat_comments")
    op.drop_index(op.f("ix_wechat_articles_tenant_id"), table_name="wechat_articles")
    op.drop_index(
        op.f("ix_wechat_articles_tenant_published"), table_name="wechat_articles"
    )
    op.drop_index(op.f("ix_wechat_articles_job_id"), table_name="wechat_articles")
    op.drop_index(op.f("ix_wechat_articles_account_id"), table_name="wechat_articles")
    op.drop_table("wechat_articles")
