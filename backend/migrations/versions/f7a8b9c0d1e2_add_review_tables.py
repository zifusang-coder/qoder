"""内容评论与免登录审稿链接（批次 2 Task 1）

Revision ID: f7a8b9c0d1e2
Revises: e8f7a6b5c4d3
Create Date: 2026-12-06
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f7a8b9c0d1e2"
down_revision = "e8f7a6b5c4d3"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "content_comments",
        sa.Column("content_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("anchor", _JSON, nullable=True),
        sa.Column("author_user_id", sa.Uuid(), nullable=True),
        sa.Column("author_name", sa.String(length=40), nullable=False),
        sa.Column("is_guest", sa.Boolean(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.String(length=36), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["content_id"],
            ["contents.id"],
            name=op.f("fk_content_comments_content_id_contents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["content_comments.id"],
            name=op.f("fk_content_comments_parent_id_content_comments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_content_comments")),
    )
    op.create_index(
        op.f("ix_content_comments_tenant_id"),
        "content_comments",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_content_comments_content_id"),
        "content_comments",
        ["content_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_content_comments_parent_id"),
        "content_comments",
        ["parent_id"],
        unique=False,
    )

    op.create_table(
        "review_shares",
        sa.Column("content_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("token_jti", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["content_id"],
            ["contents.id"],
            name=op.f("fk_review_shares_content_id_contents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_shares")),
    )
    op.create_index(
        op.f("ix_review_shares_tenant_id"),
        "review_shares",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_review_shares_content_id"),
        "review_shares",
        ["content_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_review_shares_token_jti"),
        "review_shares",
        ["token_jti"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_review_shares_token_jti"), table_name="review_shares")
    op.drop_index(op.f("ix_review_shares_content_id"), table_name="review_shares")
    op.drop_index(op.f("ix_review_shares_tenant_id"), table_name="review_shares")
    op.drop_table("review_shares")
    op.drop_index(op.f("ix_content_comments_parent_id"), table_name="content_comments")
    op.drop_index(op.f("ix_content_comments_content_id"), table_name="content_comments")
    op.drop_index(op.f("ix_content_comments_tenant_id"), table_name="content_comments")
    op.drop_table("content_comments")
