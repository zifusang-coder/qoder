# 批次 2（审稿协作）实施计划：行内评论、免登录审稿、版本对比与审稿状态

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让一篇内容支持团队行内评论、外部免登录审稿、跨版本定位与对比，以及 `draft → in_review → approved` 审稿状态流转；审稿状态只作为发布前警告，不阻断发布。

**Architecture:** 新增租户级 `content_comments` 与 `review_shares` 两表；评论锚点存 `{start,end,quote,prefix,suffix}`，读取时用纯函数重新定位并标记 `exact/shifted/moved/lost`。审稿链接使用独立 JWT（`typ=review_share`）+ 数据库行支持吊销，公开路由挂在 `/api/public/review` 下，不经过登录依赖；图片通过短时效 HMAC 签名 URL 提供。前端在项目详情内嵌审稿工作台，并新增登录外壳之外的 `/review/:token` 页面。

**Tech Stack:** FastAPI + async SQLAlchemy 2.0 + Pydantic v2 + Alembic + arq（无需新增定时任务）；React 19 + react-router 7 + TanStack Query + vitest；Python `difflib`、`hmac`、`jwt`（PyJWT）。

**Spec:** `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §5.2（另见 §6、§8、§9、§10、§11）

## Global Constraints

- 所有新表继承 `TenantScoped`；所有读写按 `tenant_id` 过滤，跨租户一律返回 404（`content_not_found` / `comment_not_found` / `review_share_not_found`）。
- 角色：查看评论 / 版本 diff / 审稿链接列表 = viewer+；创建评论、解决评论、状态流转、创建/吊销审稿链接 = editor+；删除他人评论 = admin+，作者可删自己的；品牌与租户数据不暴露给访客。
- 评论：`body` 1–2000 字；锚点 `quote` ≤300 字，`prefix` / `suffix` 各 ≤50 字；回复只允许一层（`parent_id` 必须指向顶层评论）。
- 审稿令牌：JWT HS256，payload 必须含 `typ="review_share"`、`jti`、`cid`、`tid`、`scope`、`iat`、`exp`；有效期只允许 1 / 7 / 30 天；数据库记录可吊销；过期或吊销返回 410 `review_share_expired`。
- 访客评论：仅 `scope="comment"` 令牌可发；只允许顶层评论；每令牌每 IP 每分钟 5 条、每小时 30 条，超限 429 `guest_comment_rate_limited`；昵称 ≤40 字；纯文本存储，前端渲染转义。
- 图片签名：`HMAC-SHA256(sha256(master_key + ":review-file"), f"{jti}\n{ref}\n{exp}")`，TTL 900 秒，`hmac.compare_digest` 校验；只对正文图片引用签发，跳过 `http(s)://`、`data:`、`nm-asset:`、`/api/`。
- 版本对比：`difflib.SequenceMatcher` 行级；两侧正文 UTF-8 字节合计 > 200000 返回 422 `diff_too_large`。
- 审稿状态：只允许 `draft → in_review → approved` 与 `approved → in_review`；其他流转 409 `invalid_status_transition`；发布前检查新增 warn 规则 `content_not_approved`，绝不阻断发布。
- 审计：仅 `review_share.create` / `review_share.revoke` / `content.review_status` 写审计；审计 detail 不得包含令牌、签名、正文或昵称；访客访问与评论只计数不逐条审计。
- 凭据、令牌、`.env` 内容不得出现在响应、日志、审计 detail、通知或错误信息中；不得修改 `.env`；不得删除 Docker 卷；不得 force-push / amend；不得触碰 `82.157.177.14`（劳务派遣项目）。
- 后端命令一律 `cd backend && uv run ...`；前端命令在 `web/` 下执行。

---

## File Structure

**后端新增**

| 文件 | 责任 |
|---|---|
| `backend/app/models/review.py` | `ContentComment`、`ReviewShare` 两个租户级模型 |
| `backend/migrations/versions/f7a8b9c0d1e2_add_review_tables.py` | 建表与索引，`down_revision = "e8f7a6b5c4d3"` |
| `backend/app/services/review.py` | 锚点构建/重定位、行级 diff、令牌签发/校验、分享读取、图片签名、未解决计数、内容归属校验、状态流转表 |
| `backend/app/api/review.py` | 登录态评论 / 状态 / 审稿链接路由 + `public_router` |
| `backend/tests/test_review_models.py` | 级联、唯一约束、租户列 |
| `backend/tests/test_review_services.py` | 纯函数与签名测试 |
| `backend/tests/test_review_comments.py` | 评论 CRUD、计数、隔离、角色 |
| `backend/tests/test_review_shares.py` | 链接创建/列表/吊销/过期/隔离 |
| `backend/tests/test_review_public.py` | 公开页、访客评论、限流、签名文件 |
| `backend/tests/test_review_status.py` | 状态流转、审计、precheck 警告、JobOut 计数 |

**后端修改**

| 文件 | 变更 |
|---|---|
| `backend/app/api/projects.py` | `ContentOut.unresolved_comments`；列表批量计数 |
| `backend/app/api/publish.py` | `JobOut.unresolved_comments`；列表/详情计数；precheck 传 `content_status` |
| `backend/app/agent/tools/publish.py` | precheck 传 `content_status` |
| `backend/app/services/precheck.py` | 新增可选参数与 `content_not_approved` 规则 |
| `backend/app/api/review.py` + `backend/app/main.py` | 注册 `router` 与 `public_router` |
| `backend/tests/conftest.py` | `get_guest_limiter` 内存覆盖 |
| `backend/tests/test_precheck.py`、`backend/tests/test_e2e.py` | API 级 precheck 警告数 +1 的断言更新 |

**前端新增**

| 文件 | 责任 |
|---|---|
| `web/src/review.ts` | 类型、`locateAnchor`、`groupThreads`、`unresolvedCount`、`applyImageFiles`、`nextStatuses`、`diffRows` |
| `web/src/__tests__/review.test.ts` | 上述纯函数单测 |
| `web/src/components/AnchoredBody.tsx` | 正文渲染、锚点高亮、选中文字回传偏移 |
| `web/src/components/ReviewWorkspace.tsx` | 版本选择、评论面板、状态操作、嵌入 diff/share |
| `web/src/components/VersionDiffView.tsx` | 版本对比视图 |
| `web/src/components/SharePanel.tsx` | 审稿链接创建、复制、吊销 |
| `web/src/pages/Review.tsx` | 免登录审稿页 |

**前端修改**

| 文件 | 变更 |
|---|---|
| `web/src/types.ts` | `Content.unresolved_comments?`、`Job.unresolved_comments?`、状态标签 |
| `web/src/App.tsx` | `/review/:token` 放在 `ProtectedLayout` 之外 |
| `web/src/pages/ProjectDetail.tsx` | 内容卡片「审稿」入口与未解决评论角标 |
| `web/src/pages/Publish.tsx` | 任务待处理评论角标与跳转 |

**文档**

| 文件 | 变更 |
|---|---|
| `docs/review-collaboration.md` | 新建：能力、API、权限、限流、错误码、令牌与签名说明、验收步骤 |
| `README.md` | 协作闭环一行补充审稿能力 |

---

### Task 1: 数据模型与迁移

**Files:**
- Create: `backend/app/models/review.py`
- Create: `backend/migrations/versions/f7a8b9c0d1e2_add_review_tables.py`
- Test: `backend/tests/test_review_models.py`

**Interfaces:**
- Produces:
  - `ContentComment`：`id: UUID`、`tenant_id: str`、`content_id: UUID`、`version: int`、`parent_id: UUID | None`、`body: str`、`anchor: dict | None`、`author_user_id: UUID | None`、`author_name: str`、`is_guest: bool`、`resolved_at: datetime | None`、`resolved_by: str`
  - `ReviewShare`：`id: UUID`、`tenant_id: str`、`content_id: UUID`、`scope: str`、`token_jti: str`（唯一）、`expires_at: datetime`、`revoked_at: datetime | None`、`created_by: str`、`last_used_at: datetime | None`、`use_count: int`
- 后续任务统一 import `from app.models.review import ContentComment, ReviewShare`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_models.py`：

```python
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, ContentVersion, Project
from app.models.review import ContentComment, ReviewShare


async def _content(db_session) -> Content:
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="审稿测试")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform="wechat",
        title="初稿",
        current_version=1,
        status="draft",
    )
    db_session.add(content)
    await db_session.flush()
    db_session.add(
        ContentVersion(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            version=1,
            title="初稿",
            body="第一段正文",
        )
    )
    await db_session.commit()
    return content


async def test_comment_cascade_with_content(db_session):
    content = await _content(db_session)
    top = ContentComment(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        version=1,
        body="这里需要补数据",
        anchor={"start": 0, "end": 3, "quote": "第一段", "prefix": "", "suffix": ""},
        author_name="Tester",
    )
    db_session.add(top)
    await db_session.flush()
    db_session.add(
        ContentComment(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            version=1,
            parent_id=top.id,
            body="已补",
            author_name="编辑 B",
        )
    )
    await db_session.commit()

    await db_session.delete(content)
    await db_session.commit()
    remaining = (
        await db_session.execute(
            ContentComment.__table__.select().where(
                ContentComment.content_id == content.id
            )
        )
    ).all()
    assert remaining == []


async def test_review_share_jti_is_unique(db_session):
    content = await _content(db_session)
    expires = datetime.now(UTC) + timedelta(days=7)
    db_session.add(
        ReviewShare(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            scope="view",
            token_jti="same-jti",
            expires_at=expires,
            created_by="u1",
        )
    )
    await db_session.commit()
    db_session.add(
        ReviewShare(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            scope="comment",
            token_jti="same-jti",
            expires_at=expires,
            created_by="u2",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_tenant_columns_are_indexed(db_session):
    indexes = {
        index.name
        for table in (ContentComment.__table__, ReviewShare.__table__)
        for index in table.indexes
    }
    assert "ix_content_comments_tenant_id" in indexes
    assert "ix_content_comments_content_id" in indexes
    assert "ix_review_shares_tenant_id" in indexes
    assert "ix_review_shares_token_jti" in indexes
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_models.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'app.models.review'`

- [ ] **Step 3: 实现模型**

`backend/app/models/review.py`：

```python
import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, UtcDateTime


class ContentComment(TenantScoped):
    __tablename__ = "content_comments"

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("contents.id", ondelete="CASCADE"),
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("content_comments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    body: Mapped[str] = mapped_column(Text)
    anchor: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    author_name: Mapped[str] = mapped_column(String(40), default="")
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    resolved_by: Mapped[str] = mapped_column(String(36), default="")


class ReviewShare(TenantScoped):
    __tablename__ = "review_shares"

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("contents.id", ondelete="CASCADE"),
        index=True,
    )
    scope: Mapped[str] = mapped_column(String(16))
    token_jti: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    last_used_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0)
```

`backend/migrations/versions/f7a8b9c0d1e2_add_review_tables.py`：

```python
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
```

- [ ] **Step 4: 运行测试与迁移校验**

Run: `cd backend && uv run pytest tests/test_review_models.py -q`
Expected: 3 passed

Run: `cd backend && uv run alembic heads`
Expected: `f7a8b9c0d1e2 (head)`

- [ ] **Step 5: 提交**

```bash
git add backend/app/models/review.py backend/migrations/versions/f7a8b9c0d1e2_add_review_tables.py backend/tests/test_review_models.py
git commit -m "feat(review): add comment and review share models with migration"
```

---

### Task 2: 审稿纯函数服务

**Files:**
- Create: `backend/app/services/review.py`
- Test: `backend/tests/test_review_services.py`

**Interfaces:**
- Produces:
  - 常量：`BODY_MAX = 2000`、`QUOTE_MAX = 300`、`CONTEXT_CHARS = 50`、`DIFF_MAX_BYTES = 200_000`、`FILE_URL_TTL = 900`、`CONTENT_STATUS_FLOW: dict[str, set[str]]`
  - `build_anchor(body: str, start: int, end: int) -> dict`（越界或超过 300 字抛 `AppError("invalid_anchor", ..., 400)`）
  - `locate_anchor(body: str, anchor: dict | None) -> dict` → `{"start": int | None, "end": int | None, "status": "exact" | "shifted" | "moved" | "lost"}`
  - `line_diff(old: str, new: str) -> list[dict]`（超过 200KB 抛 `AppError("diff_too_large", ..., 422)`）
  - `image_refs(body: str) -> list[str]`
  - `sign_file_ref(jti: str, ref: str, exp: int) -> str`
  - `verify_file_ref(jti: str, ref: str, exp: int, sig: str, *, now: datetime | None = None) -> bool`
  - `build_file_url(*, token: str, jti: str, ref: str, ttl: int = FILE_URL_TTL, now: datetime | None = None) -> str`
  - `build_share_token(*, jti, content_id, tenant_id, scope, expires_at, now=None) -> str`
  - `decode_share_token(token: str) -> dict`
  - `load_share(session, token) -> tuple[ReviewShare, dict]`
  - `touch_share(session, share) -> None`
  - `load_owned_content(session, content_id: str, user: User) -> Content`
  - `unresolved_counts(session, tenant_id: str, content_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]`

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_services.py`：

```python
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.config import get_settings
from app.errors import AppError
from app.services.review import (
    build_anchor,
    build_file_url,
    build_share_token,
    decode_share_token,
    image_refs,
    line_diff,
    locate_anchor,
    sign_file_ref,
    verify_file_ref,
)


def test_build_anchor_keeps_context():
    body = "前言" * 20 + "需要修改的句子" + "后文" * 20
    start = body.index("需要修改")
    anchor = build_anchor(body, start, start + 6)
    assert anchor["quote"] == "需要修改的句"
    assert anchor["prefix"] == "前言" * 5
    assert anchor["suffix"] == "子" + "后文" * 4


def test_build_anchor_rejects_empty_and_oversized():
    with pytest.raises(AppError) as empty:
        build_anchor("abc", 1, 1)
    assert empty.value.code == "invalid_anchor"
    with pytest.raises(AppError):
        build_anchor("x" * 400, 0, 301)


def test_locate_anchor_exact_shifted_moved_lost():
    body = "开头" + "目标句子" + "结尾"
    anchor = {"start": 2, "end": 6, "quote": "目标句子", "prefix": "开头", "suffix": "结尾"}
    assert locate_anchor(body, anchor) == {"start": 2, "end": 6, "status": "exact"}

    shifted = dict(anchor, start=0, end=0)
    assert locate_anchor("新增内容" + body, shifted) == {
        "start": 6,
        "end": 10,
        "status": "shifted",
    }

    moved = dict(anchor, start=0, end=0)
    far = "目标句子" + "x" * 500 + body
    assert locate_anchor(far, moved)["status"] == "shifted"

    far_unique = "前" * 500 + body
    assert locate_anchor(far_unique, moved) == {
        "start": 500,
        "end": 504,
        "status": "moved",
    }

    assert locate_anchor("完全不同的正文", anchor) == {
        "start": None,
        "end": None,
        "status": "lost",
    }


def test_locate_anchor_rejects_duplicate_quote_after_window():
    anchor = {"start": 0, "end": 2, "quote": "重复", "prefix": "", "suffix": ""}
    body = "x" * 500 + "重复" + "y" * 500 + "重复"
    assert locate_anchor(body, anchor)["status"] == "lost"


def test_line_diff_segments():
    old = "第一行\n第二行\n第三行"
    new = "第一行\n第二行改了\n第三行\n第四行"
    segments = line_diff(old, new)
    assert [s["op"] for s in segments] == ["equal", "replace", "equal", "insert"]
    replace = segments[1]
    assert replace["old_lines"] == ["第二行"]
    assert replace["new_lines"] == ["第二行改了"]
    insert = segments[3]
    assert insert["new_lines"] == ["第四行"]
    assert insert["new_start"] == 4


def test_line_diff_rejects_oversized():
    with pytest.raises(AppError) as exc:
        line_diff("x" * 120_000, "y" * 120_000)
    assert exc.value.code == "diff_too_large"
    assert exc.value.status == 422


def test_image_refs_skips_remote_and_asset_protocols():
    body = (
        "![a](images/a.png)\n"
        "![b](https://cdn.example.com/b.png)\n"
        "![c](nm-asset:abc)\n"
        "![d](images/a.png)\n"
        "![e](data:image/png;base64,xxx)\n"
        "![f](/api/projects/x/files)\n"
    )
    assert image_refs(body) == ["images/a.png"]


def test_share_token_roundtrip_and_expiry():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    token = build_share_token(
        jti="j1",
        content_id="c1",
        tenant_id="t1",
        scope="view",
        expires_at=now + timedelta(days=7),
        now=now,
    )
    payload = decode_share_token(token)
    assert payload["typ"] == "review_share"
    assert payload["jti"] == "j1"
    assert payload["cid"] == "c1"
    assert payload["tid"] == "t1"
    assert payload["scope"] == "view"

    expired = build_share_token(
        jti="j2",
        content_id="c1",
        tenant_id="t1",
        scope="comment",
        expires_at=now - timedelta(seconds=1),
        now=now - timedelta(days=1),
    )
    with pytest.raises(AppError) as exc:
        decode_share_token(expired)
    assert exc.value.code == "review_share_expired"
    assert exc.value.status == 410

    wrong_typ = jwt.encode(
        {
            "typ": "access",
            "jti": "j3",
            "cid": "c1",
            "tid": "t1",
            "scope": "view",
            "iat": now,
            "exp": now + timedelta(days=1),
        },
        get_settings().jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as bad:
        decode_share_token(wrong_typ)
    assert bad.value.code == "review_share_not_found"


def test_file_signature_binds_jti_ref_and_expiry():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    exp = int(now.timestamp()) + 900
    sig = sign_file_ref("j1", "images/a.png", exp)
    assert verify_file_ref("j1", "images/a.png", exp, sig, now=now)
    assert not verify_file_ref("j2", "images/a.png", exp, sig, now=now)
    assert not verify_file_ref("j1", "images/b.png", exp, sig, now=now)
    assert not verify_file_ref("j1", "images/a.png", exp - 1000, sig, now=now)
    url = build_file_url(
        token="tok", jti="j1", ref="images/a b.png", ttl=900, now=now
    )
    assert url.startswith("/api/public/review/tok/files?ref=images%2Fa%20b.png&exp=")
    assert "sig=" in url
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_services.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'app.services.review'`

- [ ] **Step 3: 实现服务**

`backend/app/services/review.py`：

```python
import difflib
import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import jwt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import AppError
from app.models.project import Content
from app.models.review import ContentComment, ReviewShare
from app.models.user import User

BODY_MAX = 2000
QUOTE_MAX = 300
CONTEXT_CHARS = 50
DIFF_MAX_BYTES = 200_000
FILE_URL_TTL = 900
SHARE_SCOPES = {"view", "comment"}
SHARE_EXPIRY_DAYS = {1, 7, 30}
CONTENT_STATUS_FLOW: dict[str, set[str]] = {
    "draft": {"in_review"},
    "in_review": {"approved"},
    "approved": {"in_review"},
}

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_SKIP_PREFIXES = ("http://", "https://", "data:", "nm-asset:", "/api/")


def build_anchor(body: str, start: int, end: int) -> dict:
    if start < 0 or end <= start or end > len(body):
        raise AppError("invalid_anchor", "评论定位超出正文范围", 400)
    if end - start > QUOTE_MAX:
        raise AppError(
            "invalid_anchor", f"选中文本过长，最多 {QUOTE_MAX} 字", 400
        )
    return {
        "start": start,
        "end": end,
        "quote": body[start:end],
        "prefix": body[max(0, start - CONTEXT_CHARS) : start],
        "suffix": body[end : end + CONTEXT_CHARS],
    }


def locate_anchor(body: str, anchor: dict | None) -> dict:
    lost = {"start": None, "end": None, "status": "lost"}
    if not isinstance(anchor, dict):
        return lost
    quote_text = anchor.get("quote")
    if not isinstance(quote_text, str) or not quote_text:
        return lost

    start = anchor.get("start")
    end = anchor.get("end")
    if (
        isinstance(start, int)
        and isinstance(end, int)
        and 0 <= start < end <= len(body)
        and body[start:end] == quote_text
    ):
        return {"start": start, "end": end, "status": "exact"}

    center = start if isinstance(start, int) and start >= 0 else 0
    window_start = max(0, center - 200)
    window_end = min(len(body), center + len(quote_text) + 200)
    pos = body.find(quote_text, window_start, window_end)
    if pos != -1:
        return {"start": pos, "end": pos + len(quote_text), "status": "shifted"}

    first = body.find(quote_text)
    if first != -1 and body.find(quote_text, first + 1) == -1:
        return {"start": first, "end": first + len(quote_text), "status": "moved"}
    return lost


def line_diff(old: str, new: str) -> list[dict]:
    if len(old.encode("utf-8")) + len(new.encode("utf-8")) > DIFF_MAX_BYTES:
        raise AppError(
            "diff_too_large", "正文过大，请改用版本切换查看", 422
        )
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    segments: list[dict] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        segments.append(
            {
                "op": tag,
                "old_start": i1 + 1,
                "old_end": i2,
                "new_start": j1 + 1,
                "new_end": j2,
                "old_lines": old_lines[i1:i2],
                "new_lines": new_lines[j1:j2],
            }
        )
    return segments


def image_refs(body: str) -> list[str]:
    refs: list[str] = []
    for src in _IMAGE_RE.findall(body):
        if src.startswith(_SKIP_PREFIXES) or src in refs:
            continue
        refs.append(src)
    return refs


def _file_key() -> bytes:
    return hashlib.sha256(
        f"{get_settings().master_key}:review-file".encode()
    ).digest()


def sign_file_ref(jti: str, ref: str, exp: int) -> str:
    message = f"{jti}\n{ref}\n{exp}".encode()
    return hmac.new(_file_key(), message, hashlib.sha256).hexdigest()


def verify_file_ref(
    jti: str, ref: str, exp: int, sig: str, *, now: datetime | None = None
) -> bool:
    current = now or datetime.now(UTC)
    if exp <= int(current.timestamp()):
        return False
    return hmac.compare_digest(sign_file_ref(jti, ref, exp), sig or "")


def build_file_url(
    *,
    token: str,
    jti: str,
    ref: str,
    ttl: int = FILE_URL_TTL,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    exp = int(current.timestamp()) + ttl
    sig = sign_file_ref(jti, ref, exp)
    return (
        f"/api/public/review/{token}/files"
        f"?ref={quote(ref, safe='')}&exp={exp}&sig={sig}"
    )


def build_share_token(
    *,
    jti: str,
    content_id: str,
    tenant_id: str,
    scope: str,
    expires_at: datetime,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    payload = {
        "typ": "review_share",
        "jti": jti,
        "cid": content_id,
        "tid": tenant_id,
        "scope": scope,
        "iat": current,
        "exp": expires_at,
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm="HS256")


def decode_share_token(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            options={"require": ["typ", "jti", "cid", "tid", "scope", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise AppError("review_share_expired", "审稿链接已过期", 410) from None
    except jwt.PyJWTError:
        raise AppError("review_share_not_found", "审稿链接无效", 404) from None
    if payload.get("typ") != "review_share":
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    if payload.get("scope") not in SHARE_SCOPES:
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    return payload


async def load_share(
    session: AsyncSession, token: str
) -> tuple[ReviewShare, dict]:
    payload = decode_share_token(token)
    share = (
        await session.execute(
            select(ReviewShare).where(ReviewShare.token_jti == payload["jti"])
        )
    ).scalar_one_or_none()
    if (
        share is None
        or share.tenant_id != payload["tid"]
        or str(share.content_id) != payload["cid"]
    ):
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    now = datetime.now(UTC)
    if share.revoked_at is not None or share.expires_at <= now:
        raise AppError("review_share_expired", "审稿链接已失效", 410)
    return share, payload


async def touch_share(session: AsyncSession, share: ReviewShare) -> None:
    share.last_used_at = datetime.now(UTC)
    share.use_count = (share.use_count or 0) + 1
    await session.commit()


async def load_owned_content(
    session: AsyncSession, content_id: str, user: User
) -> Content:
    try:
        parsed = uuid.UUID(content_id)
    except (ValueError, TypeError):
        raise AppError("content_not_found", "内容不存在", 404) from None
    content = (
        await session.execute(
            select(Content).where(
                Content.id == parsed, Content.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("content_not_found", "内容不存在", 404)
    return content


async def unresolved_counts(
    session: AsyncSession, tenant_id: str, content_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not content_ids:
        return {}
    rows = await session.execute(
        select(ContentComment.content_id, func.count())
        .where(
            ContentComment.tenant_id == tenant_id,
            ContentComment.content_id.in_(content_ids),
            ContentComment.parent_id.is_(None),
            ContentComment.resolved_at.is_(None),
        )
        .group_by(ContentComment.content_id)
    )
    return {content_id: int(count) for content_id, count in rows}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_review_services.py -q`
Expected: 9 passed

- [ ] **Step 5: 提交**

```bash
git add backend/app/services/review.py backend/tests/test_review_services.py
git commit -m "feat(review): add anchor, diff, token and signed file helpers"
```

---

### Task 3: 评论 API 与内容未解决计数

**Files:**
- Create: `backend/app/api/review.py`
- Modify: `backend/app/main.py:10-34,99-123`（导入并注册 `review`）
- Modify: `backend/app/api/projects.py:99-107,225-230,435-451`
- Test: `backend/tests/test_review_comments.py`

**Interfaces:**
- Consumes: Task 1 模型、Task 2 `build_anchor` / `locate_anchor` / `load_owned_content` / `unresolved_counts`
- Produces:
  - `router = APIRouter(tags=["review"])`；`public_router = APIRouter(prefix="/public/review", tags=["review-public"])`（Task 5 填充公开路由）
  - `GET /contents/{id}/comments?version=` → `CommentList`
  - `POST /contents/{id}/comments` → 201 `CommentOut`
  - `PATCH /comments/{id}` body `{"resolved": bool}` → `CommentOut`
  - `DELETE /comments/{id}` → 204
  - `GET /contents/{id}/versions/{a}/diff/{b}` → `VersionDiffOut`（`a`/`b` 为版本号；版本不存在 404 `version_not_found`；正文过大 422 `diff_too_large`）
  - `ContentOut.unresolved_comments: int = 0`

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_comments.py`：

```python
import uuid

from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "评论测试"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={
            "platform": "wechat",
            "title": "初稿",
            "body": "第一段需要补充数据。\n第二段正常。",
        },
    )
    assert content.status_code == 201
    return content.json()


async def _comment(client, content_id: str, **overrides) -> dict:
    payload = {"body": "这里需要补充数据", "version": 1}
    payload.update(overrides)
    return (await client.post(f"/api/contents/{content_id}/comments", json=payload)).json()


async def test_comment_anchor_and_counts(client):
    content = await _content(client)
    body = "第一段需要补充数据。\n第二段正常。"
    start = body.index("需要补充数据")
    created = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={
            "body": "请补充数据来源",
            "version": 1,
            "anchor": {"start": start, "end": start + 6},
        },
    )
    assert created.status_code == 201
    item = created.json()
    assert item["anchor"]["quote"] == "需要补充数据"
    assert item["effective_anchor"] == {"start": start, "end": start + 6}
    assert item["anchor_status"] == "exact"
    assert item["author_name"] == "Tester"
    assert item["is_guest"] is False

    listed = await client.get(f"/api/contents/{content['id']}/comments?version=1")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [item["id"]]

    contents = await client.get(f"/api/projects/{content['project_id']}/contents")
    assert contents.json()[0]["unresolved_comments"] == 1

    resolved = await client.patch(f"/api/comments/{item['id']}", json={"resolved": True})
    assert resolved.status_code == 200
    assert resolved.json()["resolved_at"] is not None

    contents = await client.get(f"/api/projects/{content['project_id']}/contents")
    assert contents.json()[0]["unresolved_comments"] == 0
```

```python
async def test_reply_only_one_level_and_same_content(client):
    content = await _content(client)
    top = await _comment(client, content["id"])
    reply = await _comment(client, content["id"], parent_id=top["id"], body="收到")
    assert reply["parent_id"] == top["id"]

    nested = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "三层回复", "version": 1, "parent_id": reply["id"]},
    )
    assert nested.status_code == 400
    assert nested.json()["code"] == "invalid_parent"


async def test_comment_limits_and_roles(client, db_session):
    content = await _content(client)
    too_long = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "x" * 2001, "version": 1},
    )
    assert too_long.status_code == 422

    bad_anchor = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "越界", "version": 1, "anchor": {"start": 0, "end": 999}},
    )
    assert bad_anchor.status_code == 400
    assert bad_anchor.json()["code"] == "invalid_anchor"

    await db_session.execute(
        Content.__table__.update()
        .where(Content.id == uuid.UUID(content["id"]))
        .values(tenant_id="other-tenant")
    )
    await db_session.commit()
    cross = await client.get(f"/api/contents/{content['id']}/comments")
    assert cross.status_code == 404
```

```python
async def test_delete_comment_author_or_admin(client, db_session):
    content = await _content(client)
    mine = await _comment(client, content["id"])
    assert (await client.delete(f"/api/comments/{mine['id']}")).status_code == 204

    other = await _comment(client, content["id"])
    row = (
        await db_session.execute(
            Content.__table__.select().where(
                Content.id == uuid.UUID(content["id"])
            )
        )
    ).one()
    assert row.tenant_id == DEFAULT_TENANT_ID

    from app.models.review import ContentComment

    stored = (
        await db_session.execute(
            ContentComment.__table__.select().where(
                ContentComment.id == uuid.UUID(other["id"])
            )
        )
    ).one()
    assert stored.author_name == "Tester"
```

```python
async def test_version_diff_endpoint(client):
    content = await _content(client)
    await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "第二版", "body": "第一段需要补充数据。\n第二段改写。"},
    )
    diff = await client.get(f"/api/contents/{content['id']}/versions/1/diff/2")
    assert diff.status_code == 200
    payload = diff.json()
    assert payload["a"] == 1
    assert payload["b"] == 2
    assert [s["op"] for s in payload["segments"]] == ["equal", "replace"]

    missing = await client.get(f"/api/contents/{content['id']}/versions/1/diff/9")
    assert missing.status_code == 404
    assert missing.json()["code"] == "version_not_found"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_comments.py -q`
Expected: FAIL，404（路由未注册）

- [ ] **Step 3: 实现评论 API 与内容计数**

`backend/app/api/review.py`（Task 3 只含登录态部分，公开路由占位）：

```python
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.project import ContentVersion
from app.models.review import ContentComment
from app.models.user import User
from app.permissions import editor_access, has_role, viewer_access
from app.services.review import (
    build_anchor,
    line_diff,
    load_owned_content,
    locate_anchor,
)
router = APIRouter(tags=["review"])
public_router = APIRouter(prefix="/public/review", tags=["review-public"])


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


@router.get(
    "/contents/{content_id}/comments", response_model=CommentList
)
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
        author_name=(user.display_name or user.email)[:40],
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
```

`ContentOut` 修改（`backend/app/api/projects.py`）：

```python
class ContentOut(BaseModel):
    id: str
    project_id: str
    platform: str
    kind: str
    title: str
    current_version: int
    status: str
    unresolved_comments: int = 0
```

```python
def _content_out(c: Content, unresolved_comments: int = 0) -> ContentOut:
    return ContentOut(
        id=str(c.id), project_id=str(c.project_id), platform=c.platform, kind=c.kind,
        title=c.title, current_version=c.current_version, status=c.status,
        unresolved_comments=unresolved_comments,
    )
```

`list_contents` 批量计数：

```python
from app.services.review import unresolved_counts
...
    rows = (...).scalars().all()
    counts = await unresolved_counts(
        session, user.tenant_id, [row.id for row in rows]
    )
    return [_content_out(c, counts.get(c.id, 0)) for c in rows]
```

注册路由 `backend/app/main.py`：在 `from app.api import (...)` 中加 `review`，并新增：

```python
app.include_router(review.router, prefix="/api")
app.include_router(review.public_router, prefix="/api")
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && uv run pytest tests/test_review_comments.py tests/test_projects.py -q`
Expected: 全部通过

- [ ] **Step 5: 提交**

```bash
git add backend/app/api/review.py backend/app/api/projects.py backend/app/main.py backend/tests/test_review_comments.py
git commit -m "feat(review): add comment API and unresolved counts"
```

---

### Task 4: 审稿链接 API

**Files:**
- Modify: `backend/app/api/review.py`（追加分享模型与路由）
- Test: `backend/tests/test_review_shares.py`

**Interfaces:**
- Consumes: Task 2 `build_share_token`、`load_owned_content`；Task 1 `ReviewShare`
- Produces:
  - `POST /contents/{id}/review-shares` body `{"scope": "view"|"comment", "expires_in_days": 1|7|30}` → 201 `ShareOut`（含 `token`、`path`）
  - `GET /contents/{id}/review-shares` → `ShareList`
  - `DELETE /review-shares/{id}` → 204
  - 审计 `review_share.create` / `review_share.revoke`，detail 仅 `scope` / `expires_in_days`

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_shares.py`：

```python
import uuid
from datetime import UTC, datetime, timedelta

from app.models.base import DEFAULT_TENANT_ID
from app.models.review import ReviewShare
from app.services.review import decode_share_token


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "分享测试"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={"platform": "wechat", "title": "初稿", "body": "正文"},
    )
    return content.json()


async def test_create_list_and_revoke_share(client, db_session):
    content = await _content(client)
    created = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "comment", "expires_in_days": 7},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["scope"] == "comment"
    assert body["token"]
    assert body["path"] == f"/review/{body['token']}"
    assert body["expired"] is False

    payload = decode_share_token(body["token"])
    assert payload["cid"] == content["id"]
    assert payload["tid"] == DEFAULT_TENANT_ID

    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [body["id"]]
    assert listed.json()["items"][0]["token"] == body["token"]

    revoked = await client.delete(f"/api/review-shares/{body['id']}")
    assert revoked.status_code == 204
    again = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert again.json()["items"][0]["revoked_at"] is not None
    assert again.json()["items"][0]["expired"] is True


async def test_share_validation_and_roles(client, db_session):
    content = await _content(client)
    bad_scope = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "edit", "expires_in_days": 7},
    )
    assert bad_scope.status_code == 422

    bad_days = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": "view", "expires_in_days": 3},
    )
    assert bad_days.status_code == 422

    foreign = await client.post(
        f"/api/contents/{uuid.uuid4()}/review-shares",
        json={"scope": "view"},
    )
    assert foreign.status_code == 404


async def test_expired_share_is_marked_expired(client, db_session):
    content = await _content(client)
    created = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 1},
        )
    ).json()
    row = (
        await db_session.execute(
            ReviewShare.__table__.select().where(
                ReviewShare.id == uuid.UUID(created["id"])
            )
        )
    ).one()
    await db_session.execute(
        ReviewShare.__table__.update()
        .where(ReviewShare.id == row.id)
        .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()
    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.json()["items"][0]["expired"] is True


async def test_revoke_requires_creator_or_admin(client, db_session):
    content = await _content(client)
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view"},
        )
    ).json()
    await db_session.execute(
        ReviewShare.__table__.update()
        .where(ReviewShare.id == uuid.UUID(share["id"]))
        .values(created_by="someone-else")
    )
    await db_session.commit()
    denied = await client.delete(f"/api/review-shares/{share['id']}")
    assert denied.status_code == 403
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_shares.py -q`
Expected: FAIL（404，路由未注册）

- [ ] **Step 3: 实现分享 API**

在 `backend/app/api/review.py` 追加：

```python
from datetime import timedelta

from app.models.review import ReviewShare
from app.services.audit import record
from app.services.review import (
    SHARE_EXPIRY_DAYS,
    SHARE_SCOPES,
    build_share_token,
    load_owned_content,
)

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
    token = build_share_token(
        jti=row.token_jti,
        content_id=str(row.content_id),
        tenant_id=row.tenant_id,
        scope=row.scope,
        expires_at=row.expires_at,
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
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ShareOut:
    content = await load_owned_content(session, content_id, user)
    if payload.scope not in SHARE_SCOPES or payload.expires_in_days not in SHARE_EXPIRY_DAYS:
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


@router.get(
    "/contents/{content_id}/review-shares", response_model=ShareList
)
async def list_shares(
    content_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ShareList:
    content = await load_owned_content(session, content_id, user)
    rows = (
        await session.execute(
            select(ReviewShare)
            .where(
                ReviewShare.content_id == content.id,
                ReviewShare.tenant_id == user.tenant_id,
            )
            .order_by(ReviewShare.created_at.desc())
        )
    ).scalars().all()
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
```

注意同时把 `from datetime import UTC, datetime` 与 `timedelta` 补进文件头（Task 3 已有 `UTC, datetime`，这里追加 `timedelta`）。

- [ ] **Step 4: 运行测试**

Run: `cd backend && uv run pytest tests/test_review_shares.py -q`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add backend/app/api/review.py backend/tests/test_review_shares.py
git commit -m "feat(review): add review share creation, listing and revocation"
```

---

### Task 5: 公开审稿 API、访客评论限流与签名图片

**Files:**
- Modify: `backend/app/services/ratelimit.py`（新增 `GuestCommentLimiter` 与 `get_guest_limiter`）
- Modify: `backend/app/api/review.py`（填充 `public_router`）
- Modify: `backend/tests/conftest.py`（`get_guest_limiter` 内存覆盖）
- Test: `backend/tests/test_review_public.py`

**Interfaces:**
- Consumes: Task 2 `load_share`、`touch_share`、`build_file_url`、`verify_file_ref`、`image_refs`；Task 3 `CommentOut`；Task 4 `load_share` 数据
- Produces:
  - `GuestCommentLimiter(store, minute_limit=5, hour_limit=30, clock=time.time)`，方法 `check(*, jti, ip) -> RateLimitDecision`、`record(*, jti, ip)`
  - `get_guest_limiter() -> GuestCommentLimiter`
  - `GET /public/review/{token}` → `PublicReviewOut`，响应头 `Referrer-Policy: no-referrer`
  - `POST /public/review/{token}/comments` → 201 `CommentOut`
  - `GET /public/review/{token}/files?ref=&exp=&sig=` → 文件字节流

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_public.py`：

```python
from app.storage import get_storage


async def _share(client, *, scope="comment") -> tuple[dict, dict]:
    project = await client.post("/api/projects", json={"title": "公开审稿"})
    content = await client.post(
        f"/api/projects/{project.json()['id']}/contents",
        json={
            "platform": "wechat",
            "title": "待审稿",
            "body": "第一段。\n![图](images/cover.png)\n第二段。",
        },
    )
    content = content.json()
    share = await client.post(
        f"/api/contents/{content['id']}/review-shares",
        json={"scope": scope, "expires_in_days": 7},
    )
    return content, share.json()


async def test_public_page_updates_usage_and_signs_images(client):
    content, share = await _share(client, scope="view")
    storage = get_storage()
    storage.save_bytes(
        str(content["project_id"]), "images/cover.png", b"\x89PNG\r\n\x1a\n"
    )
    response = await client.get(f"/api/public/review/{share['token']}")
    assert response.status_code == 200
    assert response.headers["referrer-policy"] == "no-referrer"
    body = response.json()
    assert body["title"] == "待审稿"
    assert body["can_comment"] is False
    assert body["version"] == 1
    assert "images/cover.png" in body["files"]
    assert body["files"]["images/cover.png"].startswith(
        f"/api/public/review/{share['token']}/files?ref="
    )

    listed = await client.get(f"/api/contents/{content['id']}/review-shares")
    assert listed.json()["items"][0]["use_count"] == 1


async def test_view_scope_cannot_comment(client):
    _, share = await _share(client, scope="view")
    denied = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "访客", "body": "我有意见"},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "review_share_scope_denied"


async def test_guest_comment_and_rate_limit(client, guest_limiter):
    content, share = await _share(client)
    for index in range(5):
        created = await client.post(
            f"/api/public/review/{share['token']}/comments",
            json={"author_name": f"访客{index}", "body": f"第 {index} 条意见"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["is_guest"] is True
        assert created.json()["anchor"] is None

    blocked = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "访客6", "body": "第六条"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "guest_comment_rate_limited"

    page = await client.get(f"/api/public/review/{share['token']}")
    assert len(page.json()["comments"]["items"]) == 5


async def test_guest_comment_validation(client):
    _, share = await _share(client)
    empty = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": " ", "body": "内容"},
    )
    assert empty.status_code == 422
    long_name = await client.post(
        f"/api/public/review/{share['token']}/comments",
        json={"author_name": "名" * 41, "body": "内容"},
    )
    assert long_name.status_code == 422


async def test_signed_file_and_tamper(client):
    content, share = await _share(client, scope="view")
    storage = get_storage()
    storage.save_bytes(
        str(content["project_id"]), "images/cover.png", b"\x89PNG\r\n\x1a\n"
    )
    page = (await client.get(f"/api/public/review/{share['token']}")).json()
    url = page["files"]["images/cover.png"]
    fetched = await client.get(url)
    assert fetched.status_code == 200
    assert fetched.headers["x-content-type-options"] == "nosniff"
    assert fetched.content.startswith(b"\x89PNG")

    tampered = url.replace("cover.png", "other.png")
    bad = await client.get(tampered)
    assert bad.status_code == 403
    assert bad.json()["code"] == "review_file_signature_invalid"


async def test_expired_and_revoked_share_return_410(client):
    _, share = await _share(client, scope="view")
    await client.delete(f"/api/review-shares/{share['id']}")
    revoked = await client.get(f"/api/public/review/{share['token']}")
    assert revoked.status_code == 410
    assert revoked.json()["code"] == "review_share_expired"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_public.py -q`
Expected: FAIL（`guest_limiter` fixture 不存在 / 公开路由 404）

- [ ] **Step 3: 实现限流器与公开路由**

`backend/app/services/ratelimit.py` 追加：

```python
@dataclass(frozen=True)
class GuestCommentLimiter:
    store: RateLimitStore = field(repr=False)
    minute_limit: int = 5
    hour_limit: int = 30
    clock: Callable[[], float] = field(default=time.time, repr=False)

    async def check(self, *, jti: str, ip: str) -> RateLimitDecision:
        now = self.clock()
        minute_bucket = int(now // 60)
        hour_bucket = int(now // 3600)
        if await self.store.get(self._key(jti, ip, "m", minute_bucket)) >= self.minute_limit:
            return RateLimitDecision(False, max(1, 60 - int(now % 60)))
        if await self.store.get(self._key(jti, ip, "h", hour_bucket)) >= self.hour_limit:
            return RateLimitDecision(False, max(1, 3600 - int(now % 3600)))
        return RateLimitDecision(True)

    async def record(self, *, jti: str, ip: str) -> None:
        now = self.clock()
        await self.store.incr(self._key(jti, ip, "m", int(now // 60)), 60)
        await self.store.incr(self._key(jti, ip, "h", int(now // 3600)), 3600)

    @staticmethod
    def _key(jti: str, ip: str, window: str, bucket: int) -> str:
        return f"rl:guest:{jti}:{ip}:{window}:{bucket}"


@lru_cache
def get_guest_limiter() -> GuestCommentLimiter:
    settings = get_settings()
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    return GuestCommentLimiter(RedisRateLimitStore(client))
```

`backend/tests/conftest.py` 在 `login_limiter` 之后追加：

```python
from app.services.ratelimit import (
    GuestCommentLimiter,
    InMemoryRateLimitStore,
    get_guest_limiter,
)


@pytest.fixture(autouse=True)
def guest_limiter():
    limiter = GuestCommentLimiter(InMemoryRateLimitStore())
    app.dependency_overrides[get_guest_limiter] = lambda: limiter
    yield limiter
    app.dependency_overrides.pop(get_guest_limiter, None)
```

`backend/app/api/review.py` 追加公开部分：

```python
import mimetypes

from fastapi import Request
from app.services.ratelimit import GuestCommentLimiter, get_guest_limiter
from app.services.review import (
    build_file_url,
    image_refs,
    load_share,
    locate_anchor,
    touch_share,
    verify_file_ref,
)
from app.storage import StorageError, StorageNotFound, get_storage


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

    author_name: str = Field(min_length=1, max_length=40)
    body: str = Field(min_length=1, max_length=2000)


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
                _comment_out(comment, locate_anchor(body, comment.anchor))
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
    return _comment_out(comment, locate_anchor(body, None))


@public_router.get("/{token}/files")
async def public_file(
    token: str,
    ref: str,
    exp: int,
    sig: str,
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
    try:
        data = get_storage().read_bytes(str(content.project_id), ref)
    except StorageNotFound:
        raise AppError("not_found", "图片不存在", 404) from None
    except StorageError:
        raise AppError("invalid_ref", "图片路径不合法", 400) from None
    media_type = mimetypes.guess_type(ref)[0] or "application/octet-stream"
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=900",
        },
    )
```

同时补 `from app.models.project import Content, ContentVersion`。

- [ ] **Step 4: 运行测试**

Run: `cd backend && uv run pytest tests/test_review_public.py -q`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add backend/app/services/ratelimit.py backend/app/api/review.py backend/tests/conftest.py backend/tests/test_review_public.py
git commit -m "feat(review): add public review page, guest comments and signed files"
```

---

### Task 6: 审稿状态流转、发布前警告与发布任务计数

**Files:**
- Modify: `backend/app/api/review.py`（状态路由）
- Modify: `backend/app/services/precheck.py:17-24`
- Modify: `backend/app/api/publish.py:122-150,169-235,338-383,515-580`
- Modify: `backend/app/agent/tools/publish.py:216-218`
- Modify: `backend/tests/test_precheck.py:316,516,548` 与 `backend/tests/test_e2e.py:135`
- Test: `backend/tests/test_review_status.py`

**Interfaces:**
- Consumes: Task 2 `CONTENT_STATUS_FLOW`；Task 3 `unresolved_counts`
- Produces:
  - `PATCH /contents/{id}/status` body `{"status": "in_review" | "approved"}`；返回 `ContentOut`
  - `JobOut.unresolved_comments: int = 0`
  - `run_precheck(..., content_status: str | None = None)` 新增 warn 规则 `content_not_approved`

- [ ] **Step 1: 写失败测试**

`backend/tests/test_review_status.py`：

```python
import uuid

from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.project import Content
from app.services.precheck import run_precheck


async def _content(client) -> dict:
    project = await client.post("/api/projects", json={"title": "状态测试"})
    return (
        await client.post(
            f"/api/projects/{project.json()['id']}/contents",
            json={"platform": "wechat", "title": "稿件", "body": "正文" * 50},
        )
    ).json()


async def test_status_flow_and_audit(client, db_session):
    content = await _content(client)
    to_review = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "in_review"}
    )
    assert to_review.status_code == 200
    assert to_review.json()["status"] == "in_review"

    approved = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "approved"}
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    back = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "in_review"}
    )
    assert back.status_code == 200

    rows = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "content.review_status")
        )
    ).scalars().all()
    assert len(rows) == 3
    assert all(row.resource_id == content["id"] for row in rows)


async def test_invalid_status_transition(client):
    content = await _content(client)
    response = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "approved"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_status_transition"

    invalid = await client.patch(
        f"/api/contents/{content['id']}/status", json={"status": "published"}
    )
    assert invalid.status_code == 422


def test_precheck_warns_when_not_approved():
    body = "这是一段足够长的正文。" * 30
    draft = run_precheck(
        body, platform="wechat", taboos=[], title="标题", content_status="draft"
    )
    assert "content_not_approved" in [i["rule"] for i in draft["issues"]]
    assert draft["passed"] is True

    approved = run_precheck(
        body, platform="wechat", taboos=[], title="标题", content_status="approved"
    )
    assert "content_not_approved" not in [i["rule"] for i in approved["issues"]]

    legacy = run_precheck(body, platform="wechat", taboos=[], title="标题")
    assert "content_not_approved" not in [i["rule"] for i in legacy["issues"]]


async def test_publish_job_and_list_carry_unresolved_count(client, db_session):
    content = await _content(client)
    comment = await client.post(
        f"/api/contents/{content['id']}/comments",
        json={"body": "待处理", "version": 1},
    )
    assert comment.status_code == 201
    job = await client.post(
        "/api/publish/jobs",
        json={"content_id": content["id"], "platform": "wechat"},
    )
    assert job.status_code == 201
    assert job.json()["unresolved_comments"] == 1

    listed = await client.get("/api/publish/jobs")
    assert listed.json()["items"][0]["unresolved_comments"] == 1

    await client.patch(
        f"/api/comments/{comment.json()['id']}", json={"resolved": True}
    )
    refreshed = await client.get(f"/api/publish/jobs/{job.json()['id']}")
    assert refreshed.json()["unresolved_comments"] == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_status.py -q`
Expected: FAIL（404 / `content_not_approved` 缺失 / 字段缺失）

- [ ] **Step 3: 实现状态、precheck 与计数**

`backend/app/api/review.py` 追加：

（`record` 已在 Task 4 导入；这里只需在文件头把 `CONTENT_STATUS_FLOW` 并入已有的 `from app.services.review import (...)`，并新增 `from app.api.projects import _content_out`。）

```python
from app.api.projects import _content_out


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["in_review", "approved"]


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
```

`precheck.py`：

```python
def run_precheck(
    body: str,
    *,
    platform: str,
    taboos: list[str],
    title: str = "",
    content_status: str | None = None,
) -> dict:
    ...
    if content_status is not None and content_status not in {"approved", "published"}:
        issues.append(
            _issue("warn", "content_not_approved", "稿件尚未通过审稿")
        )
```

`publish.py` 调用处：

```python
report = run_precheck(
    version.body,
    title=version.title,
    platform=job.platform,
    taboos=taboos,
    content_status=content.status,
)
```

`agent/tools/publish.py`：

```python
report = run_precheck(
    version.body,
    platform=job.platform,
    taboos=taboos,
    title=version.title,
    content_status=content.status,
)
```

`JobOut` 与计数（`backend/app/api/publish.py`，文件头追加 `from app.services.review import unresolved_counts`）：

```python
class JobOut(BaseModel):
    ...
    checks: dict
    unresolved_comments: int = 0
    created_at: datetime
    updated_at: datetime
```

```python
def _out(
    job: PublishJob,
    content_kind: str = "",
    *,
    project_id: str = "",
    content_title: str = "",
    content_excerpt: str = "",
    content_cover: str | None = None,
    account_name: str | None = None,
    unresolved_comments: int = 0,
) -> JobOut:
    return JobOut(
        ...,
        unresolved_comments=unresolved_comments,
        created_at=_utc(job.created_at),
        updated_at=_utc(job.updated_at),
    )
```

`create_job` 的返回（原 `return _out(job, content.kind)`）改为：

```python
    counts = await unresolved_counts(session, user.tenant_id, [content.id])
    return _out(
        job, content.kind, unresolved_comments=counts.get(content.id, 0)
    )
```

```python
def _list_out(..., *, unresolved_comments: int = 0) -> JobOut:
    ...
    return _out(
        job,
        content.kind,
        ...,
        unresolved_comments=unresolved_comments,
    )
```

```python
async def _job_out(session, job, content_kind=None) -> JobOut:
    ...
    counts = await unresolved_counts(session, job.tenant_id, [job.content_id])
    return _out(
        job, kind, unresolved_comments=counts.get(job.content_id, 0)
    )
```

`list_jobs`：

```python
    rows = (await session.execute(stmt)).all()
    counts = await unresolved_counts(
        session, user.tenant_id, [content.id for _, content, _, _ in rows]
    )
    return JobList(
        items=[
            _list_out(
                *row, unresolved_comments=counts.get(row[1].id, 0)
            )
            for row in rows
        ],
        total=total,
    )
```

更新既有 API 级断言：

- `tests/test_precheck.py` 第 316 行 `assert body["warnings"] == 1` → `== 2`（新增 `content_not_approved`）。
- 第 516 行 `assert body["warnings"] == 1` → `== 2`。
- 第 548 行 `assert body["warnings"] == 0` → `== 1`，并追加
  `assert "content_not_approved" in _issue_rules(_report_from(body))`。
- `tests/test_e2e.py` 第 135 行 `assert precheck["warnings"] == 0` → `== 1`。

- [ ] **Step 4: 运行测试**

Run: `cd backend && uv run pytest tests/test_review_status.py tests/test_precheck.py tests/test_publish.py tests/test_e2e.py -q`
Expected: 全部通过

- [ ] **Step 5: 提交**

```bash
git add backend/app/api/review.py backend/app/services/precheck.py backend/app/api/publish.py backend/app/agent/tools/publish.py backend/tests/test_review_status.py backend/tests/test_precheck.py backend/tests/test_e2e.py
git commit -m "feat(review): add review status flow, precheck warning and job comment counts"
```

---

### Task 7: 前端类型与审稿纯函数

**Files:**
- Create: `web/src/review.ts`
- Create: `web/src/__tests__/review.test.ts`
- Modify: `web/src/types.ts:52-60,84-110,479-483`

**Interfaces:**
- Produces:
  - `Anchor`、`AnchorLocation`、`CommentItem`、`CommentList`、`CommentThread`、`ReviewShare`、`ReviewShareCreated`、`ReviewShareList`、`DiffSegment`、`VersionDiff`、`PublicReview`
  - `locateAnchor(body, anchor)`（与后端规则一致：exact → 200 字窗口 → 唯一全文 → lost）
  - `groupThreads(items)`、`unresolvedCount(items)`、`applyImageFiles(body, files)`、`nextStatuses(status)`、`diffRows(segments)`

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/review.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import {
  applyImageFiles,
  diffRows,
  groupThreads,
  locateAnchor,
  nextStatuses,
  unresolvedCount,
  type Anchor,
  type CommentItem,
} from "../review";

function comment(overrides: Partial<CommentItem>): CommentItem {
  return {
    id: "c1",
    content_id: "ct1",
    version: 1,
    parent_id: null,
    body: "意见",
    anchor: null,
    effective_anchor: null,
    anchor_status: "lost",
    author_name: "Tester",
    is_guest: false,
    resolved_at: null,
    created_at: "2026-12-06T08:00:00Z",
    ...overrides,
  };
}

const anchor: Anchor = {
  start: 2,
  end: 6,
  quote: "目标句子",
  prefix: "开头",
  suffix: "结尾",
};

describe("locateAnchor", () => {
  it("returns exact when offsets still match", () => {
    expect(locateAnchor("开头目标句子结尾", anchor)).toEqual({
      start: 2,
      end: 6,
      status: "exact",
    });
  });

  it("finds a shifted quote inside the local window", () => {
    expect(locateAnchor("新增内容开头目标句子结尾", anchor)).toEqual({
      start: 6,
      end: 10,
      status: "shifted",
    });
  });

  it("finds a unique quote anywhere in the body", () => {
    const moved = locateAnchor("前".repeat(500) + "开头目标句子结尾", anchor);
    expect(moved).toEqual({ start: 500, end: 504, status: "moved" });
  });

  it("marks lost when quote is missing or duplicated outside window", () => {
    expect(locateAnchor("完全不同的正文", anchor).status).toBe("lost");
    expect(
      locateAnchor("x".repeat(500) + "目标句子" + "y".repeat(500) + "目标句子", anchor)
        .status,
    ).toBe("lost");
  });

  it("handles null anchor", () => {
    expect(locateAnchor("正文", null)).toEqual({
      start: null,
      end: null,
      status: "lost",
    });
  });
});

describe("groupThreads", () => {
  it("groups one-level replies under their parent", () => {
    const top = comment({ id: "top" });
    const reply = comment({ id: "reply", parent_id: "top" });
    const orphan = comment({ id: "orphan", parent_id: "missing" });
    const threads = groupThreads([top, reply, orphan]);
    expect(threads).toHaveLength(1);
    expect(threads[0].comment.id).toBe("top");
    expect(threads[0].replies.map((item) => item.id)).toEqual(["reply"]);
  });

  it("counts unresolved top-level comments only", () => {
    const items = [
      comment({ id: "a" }),
      comment({ id: "b", resolved_at: "2026-12-06T09:00:00Z" }),
      comment({ id: "c", parent_id: "a" }),
    ];
    expect(unresolvedCount(items)).toBe(1);
  });
});

describe("applyImageFiles", () => {
  it("rewrites only known local image refs", () => {
    const body =
      "![封面](images/a.png)\n![远程](https://x/y.png)\n![图](images/a.png \"标题\")";
    const output = applyImageFiles(body, { "images/a.png": "/signed/a" });
    expect(output).toContain("![封面](/signed/a)");
    expect(output).toContain("https://x/y.png");
    expect(output).toContain('![图](/signed/a "标题")');
  });
});

describe("nextStatuses", () => {
  it("mirrors the backend transition table", () => {
    expect(nextStatuses("draft")).toEqual(["in_review"]);
    expect(nextStatuses("in_review")).toEqual(["approved"]);
    expect(nextStatuses("approved")).toEqual(["in_review"]);
    expect(nextStatuses("published")).toEqual([]);
  });
});

describe("diffRows", () => {
  it("flattens segments into line rows", () => {
    const rows = diffRows([
      {
        op: "equal",
        old_start: 1,
        old_end: 1,
        new_start: 1,
        new_end: 1,
        old_lines: ["标题"],
        new_lines: ["标题"],
      },
      {
        op: "replace",
        old_start: 2,
        old_end: 2,
        new_start: 2,
        new_end: 2,
        old_lines: ["旧句"],
        new_lines: ["新句"],
      },
      {
        op: "insert",
        old_start: 3,
        old_end: 2,
        new_start: 3,
        new_end: 3,
        old_lines: [],
        new_lines: ["新增"],
      },
    ]);
    expect(rows.map((row) => [row.kind, row.text])).toEqual([
      ["equal", "标题"],
      ["delete", "旧句"],
      ["insert", "新句"],
      ["insert", "新增"],
    ]);
    expect(rows[0].oldLine).toBe(1);
    expect(rows[3].newLine).toBe(3);
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd web && npm test -- review.test.ts`
Expected: FAIL，`Failed to resolve import "../review"`

- [ ] **Step 3: 实现类型与纯函数**

`web/src/review.ts`：

```ts
export interface Anchor {
  start: number;
  end: number;
  quote: string;
  prefix: string;
  suffix: string;
}

export type AnchorStatus = "exact" | "shifted" | "moved" | "lost";

export interface AnchorLocation {
  start: number | null;
  end: number | null;
  status: AnchorStatus;
}

export interface CommentItem {
  id: string;
  content_id: string;
  version: number;
  parent_id: string | null;
  body: string;
  anchor: Anchor | null;
  effective_anchor: { start: number; end: number } | null;
  anchor_status: AnchorStatus;
  author_name: string;
  is_guest: boolean;
  resolved_at: string | null;
  created_at: string;
}

export interface CommentList {
  items: CommentItem[];
}

export interface CommentThread {
  comment: CommentItem;
  replies: CommentItem[];
}

export interface ReviewShare {
  id: string;
  token: string;
  path: string;
  scope: string;
  expires_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
  use_count: number;
  expired: boolean;
}

export interface ReviewShareList {
  items: ReviewShare[];
}

export interface ReviewShareCreated extends ReviewShare {}

export interface DiffSegment {
  op: "equal" | "insert" | "delete" | "replace";
  old_start: number;
  old_end: number;
  new_start: number;
  new_end: number;
  old_lines: string[];
  new_lines: string[];
}

export interface VersionDiff {
  a: number;
  b: number;
  segments: DiffSegment[];
}

export interface PublicReview {
  content_id: string;
  title: string;
  platform: string;
  version: number;
  body: string;
  comments: CommentList;
  files: Record<string, string>;
  can_comment: boolean;
  share_scope: string;
}

const LOST: AnchorLocation = { start: null, end: null, status: "lost" };

export function locateAnchor(
  body: string,
  anchor: Anchor | null,
): AnchorLocation {
  if (!anchor || !anchor.quote) return LOST;
  if (
    anchor.start >= 0 &&
    anchor.end > anchor.start &&
    anchor.end <= body.length &&
    body.slice(anchor.start, anchor.end) === anchor.quote
  ) {
    return { start: anchor.start, end: anchor.end, status: "exact" };
  }
  const center = anchor.start >= 0 ? anchor.start : 0;
  const windowStart = Math.max(0, center - 200);
  const windowEnd = Math.min(body.length, center + anchor.quote.length + 200);
  const shifted = body.indexOf(anchor.quote, windowStart);
  if (shifted !== -1 && shifted + anchor.quote.length <= windowEnd) {
    return {
      start: shifted,
      end: shifted + anchor.quote.length,
      status: "shifted",
    };
  }
  const first = body.indexOf(anchor.quote);
  const second = first === -1 ? -1 : body.indexOf(anchor.quote, first + 1);
  if (first !== -1 && second === -1) {
    return { start: first, end: first + anchor.quote.length, status: "moved" };
  }
  return LOST;
}

export function groupThreads(items: CommentItem[]): CommentThread[] {
  const threads = new Map<string, CommentThread>();
  for (const item of items) {
    if (item.parent_id === null) {
      threads.set(item.id, { comment: item, replies: [] });
    }
  }
  for (const item of items) {
    if (item.parent_id !== null) {
      threads.get(item.parent_id)?.replies.push(item);
    }
  }
  return Array.from(threads.values());
}

export function unresolvedCount(items: CommentItem[]): number {
  return items.filter((item) => item.parent_id === null && item.resolved_at === null)
    .length;
}

const IMAGE_RE = /!\[([^\]]*)\]\(\s*([^)\s]+)([^)]*)\)/g;

export function applyImageFiles(
  body: string,
  files: Record<string, string>,
): string {
  return body.replace(IMAGE_RE, (full, alt: string, src: string, tail: string) => {
    const url = files[src];
    return url ? `![${alt}](${url}${tail})` : full;
  });
}

const STATUS_FLOW: Record<string, string[]> = {
  draft: ["in_review"],
  in_review: ["approved"],
  approved: ["in_review"],
};

export function nextStatuses(status: string): string[] {
  return STATUS_FLOW[status] ?? [];
}

export interface DiffRow {
  kind: "equal" | "insert" | "delete";
  text: string;
  oldLine: number | null;
  newLine: number | null;
}

export function diffRows(segments: DiffSegment[]): DiffRow[] {
  const rows: DiffRow[] = [];
  for (const segment of segments) {
    if (segment.op === "equal") {
      segment.old_lines.forEach((text, index) => {
        rows.push({
          kind: "equal",
          text,
          oldLine: segment.old_start + index,
          newLine: segment.new_start + index,
        });
      });
    } else {
      segment.old_lines.forEach((text, index) => {
        rows.push({
          kind: "delete",
          text,
          oldLine: segment.old_start + index,
          newLine: null,
        });
      });
      segment.new_lines.forEach((text, index) => {
        rows.push({
          kind: "insert",
          text,
          oldLine: null,
          newLine: segment.new_start + index,
        });
      });
    }
  }
  return rows;
}
```

`web/src/types.ts` 修改：

```ts
export interface Content {
  ...
  status: string;
  unresolved_comments?: number;
}
```

```ts
export interface Job {
  ...
  checks: JobChecks;
  unresolved_comments?: number;
  created_at: string;
  updated_at: string;
}
```

```ts
export const CONTENT_STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  in_review: "审稿中",
  approved: "已通过",
  published: "已发布",
  archived: "已归档",
};
```

- [ ] **Step 4: 运行测试**

Run: `cd web && npm test -- review.test.ts`
Expected: 11 passed

- [ ] **Step 5: 提交**

```bash
git add web/src/review.ts web/src/__tests__/review.test.ts web/src/types.ts
git commit -m "feat(review): add review types and client-side anchor helpers"
```

---

### Task 8: 项目详情审稿工作台（评论 + 状态）

**Files:**
- Create: `web/src/components/AnchoredBody.tsx`
- Create: `web/src/components/ReviewWorkspace.tsx`
- Modify: `web/src/pages/ProjectDetail.tsx:1-35,71,918-1030,1082-1113`
- Test: `web/src/__tests__/review.test.ts`（复用 Task 7）

**Interfaces:**
- Consumes: Task 7 类型与 `locateAnchor`、`groupThreads`、`unresolvedCount`、`nextStatuses`
- Produces:
  - `AnchoredBody({ body, comments, selectedId, onSelect, onSelectText })`
  - `ReviewWorkspace({ content, canWrite })`
  - ProjectDetail 内容卡片新增「审稿」按钮与未解决评论角标

- [ ] **Step 1: 写组件与集成**

`web/src/components/AnchoredBody.tsx`：

```tsx
import { useMemo, useRef } from "react";
import { locateAnchor, type CommentItem } from "../review";

interface Props {
  body: string;
  comments: CommentItem[];
  selectedId: string;
  onSelect: (id: string) => void;
  onSelectText: (range: { start: number; end: number } | null) => void;
}

function selectionOffsets(container: HTMLElement | null) {
  if (!container) return null;
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return null;
  const pre = document.createRange();
  pre.selectNodeContents(container);
  pre.setEnd(range.startContainer, range.startOffset);
  const start = pre.toString().length;
  const end = start + range.toString().length;
  return end > start ? { start, end } : null;
}

export default function AnchoredBody({
  body,
  comments,
  selectedId,
  onSelect,
  onSelectText,
}: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const segments = useMemo(() => {
    const marks = comments
      .map((comment) => ({ comment, loc: locateAnchor(body, comment.anchor) }))
      .filter((item) => item.loc.start !== null && item.loc.end !== null)
      .sort((a, b) => (a.loc.start ?? 0) - (b.loc.start ?? 0));
    const parts: { text: string; id: string }[] = [];
    let cursor = 0;
    for (const { comment, loc } of marks) {
      const start = loc.start as number;
      const end = loc.end as number;
      if (start < cursor) continue;
      if (start > cursor) parts.push({ text: body.slice(cursor, start), id: "" });
      parts.push({ text: body.slice(start, end), id: comment.id });
      cursor = end;
    }
    if (cursor < body.length) parts.push({ text: body.slice(cursor), id: "" });
    return parts;
  }, [body, comments]);

  return (
    <div
      ref={ref}
      className="max-h-80 overflow-auto whitespace-pre-wrap rounded border border-line bg-white p-3 text-sm leading-6 text-ink-700"
      onMouseUp={() => onSelectText(selectionOffsets(ref.current))}
    >
      {segments.map((segment, index) =>
        segment.id ? (
          <mark
            key={`${segment.id}-${index}`}
            onClick={() => onSelect(segment.id)}
            className={
              selectedId === segment.id
                ? "cursor-pointer rounded bg-brand-200 px-0.5"
                : "cursor-pointer rounded bg-honey-100 px-0.5"
            }
          >
            {segment.text}
          </mark>
        ) : (
          <span key={`text-${index}`}>{segment.text}</span>
        ),
      )}
      {body.length === 0 && <span className="text-ink-500">（空正文）</span>}
    </div>
  );
}
```

`web/src/components/ReviewWorkspace.tsx`：

```tsx
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../client";
import {
  groupThreads,
  nextStatuses,
  unresolvedCount,
  type CommentItem,
  type CommentList,
} from "../review";
import {
  contentStatusLabel,
  errorText,
  type Content,
  type Version,
  type VersionList,
} from "../types";
import AnchoredBody from "./AnchoredBody";

interface Props {
  content: Content;
  canWrite: boolean;
}

const STATUS_ACTION_LABELS: Record<string, string> = {
  in_review: "提交审稿",
  approved: "标记通过",
};

export default function ReviewWorkspace({ content, canWrite }: Props) {
  const qc = useQueryClient();
  const [version, setVersion] = useState<number | null>(null);
  const [selectedComment, setSelectedComment] = useState("");
  const [range, setRange] = useState<{ start: number; end: number } | null>(null);
  const [draft, setDraft] = useState("");
  const [replyTo, setReplyTo] = useState<CommentItem | null>(null);
  const [showResolved, setShowResolved] = useState(false);

  const versions = useQuery({
    queryKey: ["versions", content.id],
    queryFn: () => api<VersionList>(`/contents/${content.id}/versions`),
  });

  useEffect(() => {
    if (version === null && versions.data?.items.length) {
      setVersion(versions.data.items[0].version);
    }
  }, [version, versions.data]);

  const activeVersion = version ?? content.current_version;
  const comments = useQuery({
    queryKey: ["comments", content.id, activeVersion],
    queryFn: () =>
      api<CommentList>(
        `/contents/${content.id}/comments?version=${activeVersion}`,
      ),
    enabled: activeVersion > 0,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["comments", content.id] });
    qc.invalidateQueries({ queryKey: ["contents", content.project_id] });
  };

  const create = useMutation({
    mutationFn: () =>
      api<CommentItem>(`/contents/${content.id}/comments`, {
        method: "POST",
        body: JSON.stringify({
          body: draft,
          version: activeVersion,
          parent_id: replyTo?.id ?? undefined,
          anchor: replyTo ? undefined : range ?? undefined,
        }),
      }),
    onSuccess: () => {
      setDraft("");
      setRange(null);
      setReplyTo(null);
      invalidate();
    },
  });

  const resolve = useMutation({
    mutationFn: (item: CommentItem) =>
      api<CommentItem>(`/comments/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ resolved: item.resolved_at === null }),
      }),
    onSuccess: invalidate,
  });

  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/comments/${id}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });

  const transition = useMutation({
    mutationFn: (status: string) =>
      api<Content>(`/contents/${content.id}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["contents", content.project_id] });
    },
  });

  const items = comments.data?.items ?? [];
  const threads = groupThreads(items);
  const pending = unresolvedCount(items);
  const body =
    versions.data?.items.find((item) => item.version === activeVersion)?.body ??
    "";

  return (
    <div className="mt-4 space-y-3 border-t border-line pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-ink-500">审稿状态</span>
          <span className="badge bg-brand-50 text-brand-700">
            {contentStatusLabel(content.status)}
          </span>
          <span className="text-xs text-ink-500">{pending} 条待处理评论</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {nextStatuses(content.status).map((status) => (
            <button
              key={status}
              type="button"
              className="btn-secondary text-xs"
              disabled={!canWrite || transition.isPending}
              onClick={() => transition.mutate(status)}
              title={!canWrite ? "只读成员不能修改审稿状态" : undefined}
            >
              {STATUS_ACTION_LABELS[status] ?? status}
            </button>
          ))}
        </div>
      </div>
      {transition.isError && (
        <p className="text-sm text-coral-600">{errorText(transition.error)}</p>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <label className="text-xs text-ink-500">
          查看版本
          <select
            className="ml-2 input text-sm text-ink-900"
            value={activeVersion}
            onChange={(event) => {
              setVersion(Number(event.target.value));
              setRange(null);
              setReplyTo(null);
            }}
          >
            {(versions.data?.items ?? []).map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1 text-xs text-ink-500">
          <input
            type="checkbox"
            checked={showResolved}
            onChange={(event) => setShowResolved(event.target.checked)}
          />
          显示已解决
        </label>
      </div>

      {comments.isLoading && <p className="text-sm text-ink-500">评论加载中…</p>}
      {comments.isError && (
        <p className="text-sm text-coral-600">{errorText(comments.error)}</p>
      )}
      {activeVersion > 0 ? (
        <AnchoredBody
          body={body}
          comments={items}
          selectedId={selectedComment}
          onSelect={setSelectedComment}
          onSelectText={setRange}
        />
      ) : (
        <p className="text-sm text-ink-500">内容还没有版本，无法审稿。</p>
      )}
      {range && !replyTo && (
        <p className="text-xs text-brand-700">
          已选中第 {range.start}–{range.end} 字，可添加行内评论。
        </p>
      )}

      <div className="space-y-2 rounded border border-line bg-white p-3">
        {replyTo && (
          <p className="text-xs text-ink-500">
            回复 {replyTo.author_name}
            <button
              type="button"
              className="ml-2 text-brand-700"
              onClick={() => setReplyTo(null)}
            >
              取消回复
            </button>
          </p>
        )}
        <textarea
          className="input min-h-20 text-sm text-ink-900"
          maxLength={2000}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder={range ? "针对选中文字写评论…" : "写评论或回复…"}
        />
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-ink-500">{draft.length}/2000</span>
          <button
            type="button"
            className="btn-primary text-xs"
            disabled={!canWrite || !draft.trim() || create.isPending || activeVersion < 1}
            onClick={() => create.mutate()}
          >
            {create.isPending ? "提交中…" : replyTo ? "发送回复" : "添加评论"}
          </button>
        </div>
        {create.isError && (
          <p className="text-sm text-coral-600">{errorText(create.error)}</p>
        )}
      </div>

      <div className="space-y-2">
        {threads
          .filter(
            (thread) =>
              showResolved ||
              thread.comment.resolved_at === null ||
              thread.replies.some((item) => item.resolved_at === null),
          )
          .map((thread) => (
            <div key={thread.comment.id} className="rounded border border-line bg-white p-3">
              <CommentRow
                item={thread.comment}
                selected={selectedComment === thread.comment.id}
                onSelect={() => setSelectedComment(thread.comment.id)}
                onReply={() => {
                  setReplyTo(thread.comment);
                  setRange(null);
                }}
                onResolve={() => resolve.mutate(thread.comment)}
                onDelete={() => remove.mutate(thread.comment.id)}
                canWrite={canWrite}
              />
              {thread.replies.map((reply) => (
                <div key={reply.id} className="mt-2 border-l-2 border-line pl-3">
                  <CommentRow
                    item={reply}
                    selected={selectedComment === reply.id}
                    onSelect={() => setSelectedComment(reply.id)}
                    onResolve={() => resolve.mutate(reply)}
                    onDelete={() => remove.mutate(reply.id)}
                    canWrite={canWrite}
                  />
                </div>
              ))}
            </div>
          ))}
        {threads.length === 0 && !comments.isLoading && (
          <p className="text-sm text-ink-500">还没有评论。</p>
        )}
      </div>
    </div>
  );
}

function CommentRow({
  item,
  selected,
  onSelect,
  onReply,
  onResolve,
  onDelete,
  canWrite,
}: {
  item: CommentItem;
  selected: boolean;
  onSelect: () => void;
  onReply?: () => void;
  onResolve: () => void;
  onDelete: () => void;
  canWrite: boolean;
}) {
  return (
    <div className={selected ? "rounded bg-brand-50/60 p-2" : "p-2"}>
      <button type="button" className="text-left" onClick={onSelect}>
        <p className="text-xs text-ink-500">
          {item.author_name}
          {item.is_guest ? " · 访客" : ""} · v{item.version} ·{" "}
          {item.anchor_status === "lost" ? "已失效定位" : `锚点 ${item.anchor_status}`}
          {item.resolved_at ? " · 已解决" : ""}
        </p>
        <p className="mt-1 whitespace-pre-wrap text-sm text-ink-700">{item.body}</p>
      </button>
      {canWrite && (
        <div className="mt-1 flex flex-wrap gap-3 text-xs">
          {onReply && (
            <button type="button" className="text-brand-700" onClick={onReply}>
              回复
            </button>
          )}
          <button type="button" className="text-ink-500" onClick={onResolve}>
            {item.resolved_at ? "重新打开" : "标记解决"}
          </button>
          <button type="button" className="text-coral-600" onClick={onDelete}>
            删除
          </button>
        </div>
      )}
    </div>
  );
}
```

ProjectDetail 集成：

```tsx
import ReviewWorkspace from "../components/ReviewWorkspace";
```

状态新增（放在 `openVersions` 附近）：

```tsx
const [reviewContentId, setReviewContentId] = useState("");
```

内容卡片操作区加按钮（放在「查看版本」按钮之后）：

```tsx
<button
  type="button"
  className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700"
  onClick={() =>
    setReviewContentId(reviewContentId === content.id ? "" : content.id)
  }
>
  {reviewContentId === content.id ? "收起审稿" : "审稿"}
</button>
```

内容标题下方统计行追加角标：

```tsx
{(content.unresolved_comments ?? 0) > 0 && (
  <span className="ml-2 badge bg-honey-100 text-honey-700">
    {content.unresolved_comments} 条待处理
  </span>
)}
```

在版本展开区之后（`openVersions === content.id` 块结束处）插入：

```tsx
{reviewContentId === content.id && (
  <ReviewWorkspace content={content} canWrite={canWrite} />
)}
```

- [ ] **Step 2: 运行类型检查与构建**

Run: `cd web && npm run build`
Expected: 构建通过

Run: `cd web && npm test -- review.test.ts`
Expected: 11 passed

- [ ] **Step 3: 提交**

```bash
git add web/src/components/AnchoredBody.tsx web/src/components/ReviewWorkspace.tsx web/src/pages/ProjectDetail.tsx
git commit -m "feat(review): add inline review workspace to project detail"
```

---

### Task 9: 版本对比与审稿链接面板

**Files:**
- Create: `web/src/components/VersionDiffView.tsx`
- Create: `web/src/components/SharePanel.tsx`
- Modify: `web/src/components/ReviewWorkspace.tsx`（嵌入两个组件）
- Test: `web/src/__tests__/review.test.ts`（`diffRows` 已覆盖）

**Interfaces:**
- Consumes: Task 7 `diffRows`、`VersionDiff`、`ReviewShareList`、`ReviewShareCreated`；Task 4 API
- Produces:
  - `VersionDiffView({ contentId, versions })`
  - `SharePanel({ contentId, canWrite })`

- [ ] **Step 1: 实现两个组件**

`web/src/components/VersionDiffView.tsx`：

```tsx
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../client";
import { diffRows, type VersionDiff } from "../review";
import { errorText, type Version } from "../types";

interface Props {
  contentId: string;
  versions: Version[];
}

export default function VersionDiffView({ contentId, versions }: Props) {
  const sorted = [...versions].sort((a, b) => b.version - a.version);
  const [b, setB] = useState<number>(sorted[0]?.version ?? 1);
  const older = sorted.find((item) => item.version < b);
  const [a, setA] = useState<number>(older?.version ?? b);
  const enabled = a !== b && a > 0 && b > 0;
  const diff = useQuery({
    queryKey: ["diff", contentId, a, b],
    queryFn: () =>
      api<VersionDiff>(`/contents/${contentId}/versions/${a}/diff/${b}`),
    enabled,
  });

  if (sorted.length < 2) {
    return <p className="text-sm text-ink-500">至少需要两个版本才能对比。</p>;
  }

  const rows = diffRows(diff.data?.segments ?? []);

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <label>
          旧版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={a}
            onChange={(event) => setA(Number(event.target.value))}
          >
            {sorted.map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        <label>
          新版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={b}
            onChange={(event) => setB(Number(event.target.value))}
          >
            {sorted.map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        {a === b && <span>请选择两个不同版本</span>}
      </div>
      {diff.isLoading && <p className="text-sm text-ink-500">对比加载中…</p>}
      {diff.isError && (
        <p className="text-sm text-coral-600">{errorText(diff.error)}</p>
      )}
      {diff.isSuccess && (
        <div className="max-h-72 overflow-auto rounded border border-line bg-white font-mono text-xs">
          {rows.map((row, index) => (
            <div
              key={index}
              className={
                row.kind === "insert"
                  ? "bg-brand-50 px-2 py-0.5 text-brand-800"
                  : row.kind === "delete"
                    ? "bg-coral-50 px-2 py-0.5 text-coral-700 line-through"
                    : "px-2 py-0.5 text-ink-700"
              }
            >
              <span className="mr-2 select-none text-ink-300">
                {row.oldLine ?? ""}/{row.newLine ?? ""}
              </span>
              {row.text || " "}
            </div>
          ))}
          {rows.length === 0 && <p className="p-2 text-ink-500">两个版本内容一致。</p>}
        </div>
      )}
    </div>
  );
}
```

`web/src/components/SharePanel.tsx`：

```tsx
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../client";
import type {
  ReviewShare,
  ReviewShareCreated,
  ReviewShareList,
} from "../review";
import { errorText } from "../types";

interface Props {
  contentId: string;
  canWrite: boolean;
}

export default function SharePanel({ contentId, canWrite }: Props) {
  const qc = useQueryClient();
  const [scope, setScope] = useState("comment");
  const [days, setDays] = useState(7);
  const [copied, setCopied] = useState("");
  const [notice, setNotice] = useState("");

  const shares = useQuery({
    queryKey: ["review-shares", contentId],
    queryFn: () =>
      api<ReviewShareList>(`/contents/${contentId}/review-shares`),
  });

  const create = useMutation({
    mutationFn: () =>
      api<ReviewShareCreated>(`/contents/${contentId}/review-shares`, {
        method: "POST",
        body: JSON.stringify({ scope, expires_in_days: days }),
      }),
    onSuccess: () => {
      setNotice("");
      qc.invalidateQueries({ queryKey: ["review-shares", contentId] });
    },
  });

  const revoke = useMutation({
    mutationFn: (id: string) =>
      api<void>(`/review-shares/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["review-shares", contentId] });
    },
  });

  const copy = async (share: ReviewShare) => {
    const url = `${location.origin}${share.path}`;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(share.id);
      window.setTimeout(() => setCopied(""), 2000);
    } catch {
      setNotice(`复制失败，请手动复制：${url}`);
    }
  };

  return (
    <div className="space-y-2 rounded border border-line bg-white p-3">
      <h4 className="text-sm font-medium">免登录审稿链接</h4>
      {canWrite && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
          <label>
            权限
            <select
              className="ml-1 input text-sm text-ink-900"
              value={scope}
              onChange={(event) => setScope(event.target.value)}
            >
              <option value="view">仅查看</option>
              <option value="comment">可评论</option>
            </select>
          </label>
          <label>
            有效期
            <select
              className="ml-1 input text-sm text-ink-900"
              value={days}
              onChange={(event) => setDays(Number(event.target.value))}
            >
              <option value={1}>1 天</option>
              <option value={7}>7 天</option>
              <option value={30}>30 天</option>
            </select>
          </label>
          <button
            type="button"
            className="btn-primary text-xs"
            disabled={create.isPending}
            onClick={() => create.mutate()}
          >
            {create.isPending ? "生成中…" : "生成链接"}
          </button>
        </div>
      )}
      {create.isError && (
        <p className="text-sm text-coral-600">{errorText(create.error)}</p>
      )}
      {shares.isError && (
        <p className="text-sm text-coral-600">{errorText(shares.error)}</p>
      )}
      {shares.data?.items.length === 0 && (
        <p className="text-sm text-ink-500">还没有审稿链接。</p>
      )}
      {shares.data?.items.map((share) => (
        <div
          key={share.id}
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-line px-2 py-1.5 text-xs"
        >
          <span className="text-ink-500">
            {share.scope === "comment" ? "可评论" : "仅查看"} ·{" "}
            {new Date(share.expires_at).toLocaleString()} · 使用 {share.use_count} 次
            {share.expired ? " · 已失效" : ""}
          </span>
          <span className="flex gap-2">
            <button
              type="button"
              className="text-brand-700 disabled:opacity-50"
              disabled={share.expired}
              onClick={() => void copy(share)}
            >
              {copied === share.id ? "已复制" : "复制链接"}
            </button>
            {canWrite && !share.revoked_at && (
              <button
                type="button"
                className="text-coral-600"
                disabled={revoke.isPending}
                onClick={() => revoke.mutate(share.id)}
              >
                吊销
              </button>
            )}
          </span>
        </div>
      ))}
      {notice && <p className="text-xs text-honey-700">{notice}</p>}
    </div>
  );
}
```

`web/src/components/ReviewWorkspace.tsx` 修改：

```tsx
import SharePanel from "./SharePanel";
import VersionDiffView from "./VersionDiffView";
```

在 `AnchoredBody` 之后、评论输入框之前插入：

```tsx
<VersionDiffView contentId={content.id} versions={versions.data?.items ?? []} />
<SharePanel contentId={content.id} canWrite={canWrite} />
```

- [ ] **Step 2: 运行测试与构建**

Run: `cd web && npm run build`
Expected: 构建通过

Run: `cd web && npm test -- review.test.ts`
Expected: 11 passed

- [ ] **Step 3: 提交**

```bash
git add web/src/components/VersionDiffView.tsx web/src/components/SharePanel.tsx web/src/components/ReviewWorkspace.tsx
git commit -m "feat(review): add version diff view and review share panel"
```

---

### Task 10: 免登录审稿页面

**Files:**
- Create: `web/src/pages/Review.tsx`
- Modify: `web/src/App.tsx:1-43,160-166`
- Test: `web/src/__tests__/review.test.ts`（`applyImageFiles` 已覆盖）

**Interfaces:**
- Consumes: Task 7 `PublicReview`、`groupThreads`、`unresolvedCount`、`applyImageFiles`；Task 5 公开 API
- Produces: 路由 `/review/:token` 位于 `ProtectedLayout` 之外，无登录依赖

- [ ] **Step 1: 实现页面与路由**

`web/src/pages/Review.tsx`：

```tsx
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../client";
import {
  applyImageFiles,
  groupThreads,
  unresolvedCount,
  type CommentItem,
  type PublicReview,
} from "../review";
import { errorText } from "../types";
import { markdownToWechat } from "../wechat";

export default function Review() {
  const { token = "" } = useParams();
  const qc = useQueryClient();
  const [nickname, setNickname] = useState("");
  const [body, setBody] = useState("");
  const [showResolved, setShowResolved] = useState(false);

  useEffect(() => {
    document.title = "内容审稿";
    let meta = document.querySelector('meta[name="referrer"]');
    if (!meta) {
      meta = document.createElement("meta");
      meta.setAttribute("name", "referrer");
      document.head.appendChild(meta);
    }
    meta.setAttribute("content", "no-referrer");
  }, []);

  const review = useQuery({
    queryKey: ["public-review", token],
    queryFn: () =>
      api<PublicReview>(`/public/review/${encodeURIComponent(token)}`),
    retry: false,
  });

  const submit = useMutation({
    mutationFn: () =>
      api<CommentItem>(
        `/public/review/${encodeURIComponent(token)}/comments`,
        {
          method: "POST",
          body: JSON.stringify({ author_name: nickname, body }),
        },
      ),
    onSuccess: () => {
      setBody("");
      qc.invalidateQueries({ queryKey: ["public-review", token] });
    },
  });

  if (review.isLoading) {
    return <main className="p-8 text-center text-sm text-ink-500">加载中…</main>;
  }

  if (review.isError) {
    const error = review.error;
    const message =
      error instanceof ApiError && error.code === "review_share_expired"
        ? "审稿链接已过期或被吊销，请联系内容负责人重新生成。"
        : errorText(error);
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-xl font-semibold">无法打开审稿链接</h1>
        <p className="text-sm text-coral-600">{message}</p>
        <Link className="text-sm text-brand-700" to="/login">
          返回登录
        </Link>
      </main>
    );
  }

  const data = review.data;
  const items = data.comments.items;
  const threads = groupThreads(items).filter(
    (thread) =>
      showResolved ||
      thread.comment.resolved_at === null ||
      thread.replies.some((reply) => reply.resolved_at === null),
  );
  const html = markdownToWechat(applyImageFiles(data.body, data.files));

  return (
    <main className="mx-auto max-w-3xl space-y-4 p-4 sm:p-6">
      <header className="space-y-1">
        <p className="text-xs text-ink-500">
          审稿链接 · {data.share_scope === "comment" ? "可评论" : "仅查看"}
        </p>
        <h1 className="text-xl font-semibold">{data.title || "未命名内容"}</h1>
        <p className="text-xs text-ink-500">
          第 v{data.version} 版 · {unresolvedCount(items)} 条待处理评论
        </p>
      </header>

      <article
        className="card prose-sm max-w-none p-4"
        dangerouslySetInnerHTML={{ __html: html }}
      />

      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h2 className="font-medium">评论</h2>
          <label className="flex items-center gap-1 text-xs text-ink-500">
            <input
              type="checkbox"
              checked={showResolved}
              onChange={(event) => setShowResolved(event.target.checked)}
            />
            显示已解决
          </label>
        </div>
        {threads.length === 0 && (
          <p className="text-sm text-ink-500">还没有评论。</p>
        )}
        {threads.map((thread) => (
          <div key={thread.comment.id} className="card p-3">
            <CommentBlock item={thread.comment} />
            {thread.replies.map((reply) => (
              <div key={reply.id} className="mt-2 border-l-2 border-line pl-3">
                <CommentBlock item={reply} />
              </div>
            ))}
          </div>
        ))}
      </section>

      {data.can_comment && (
        <section className="card space-y-2 p-4">
          <h2 className="font-medium">添加评论</h2>
          <input
            className="input text-sm text-ink-900"
            maxLength={40}
            value={nickname}
            onChange={(event) => setNickname(event.target.value)}
            placeholder="你的昵称（必填，最多 40 字）"
          />
          <textarea
            className="input min-h-24 text-sm text-ink-900"
            maxLength={2000}
            value={body}
            onChange={(event) => setBody(event.target.value)}
            placeholder="写下你的意见…"
          />
          <div className="flex items-center justify-between">
            <span className="text-xs text-ink-500">{body.length}/2000</span>
            <button
              type="button"
              className="btn-primary text-sm"
              disabled={
                submit.isPending || !nickname.trim() || !body.trim()
              }
              onClick={() => submit.mutate()}
            >
              {submit.isPending ? "提交中…" : "提交评论"}
            </button>
          </div>
          {submit.isError && (
            <p className="text-sm text-coral-600">{errorText(submit.error)}</p>
          )}
        </section>
      )}
    </main>
  );
}

function CommentBlock({ item }: { item: CommentItem }) {
  return (
    <div>
      <p className="text-xs text-ink-500">
        {item.author_name}
        {item.is_guest ? " · 访客" : ""} ·{" "}
        {new Date(item.created_at).toLocaleString()}
        {item.resolved_at ? " · 已解决" : ""}
      </p>
      <p className="mt-1 whitespace-pre-wrap text-sm text-ink-700">{item.body}</p>
    </div>
  );
}
```

`web/src/App.tsx` 新增登录外壳之外的公开路由：

```tsx
import Review from "./pages/Review";
...
      <Route path="/login" element={<Login />} />
      <Route path="/review/:token" element={<Review />} />
      <Route element={<ProtectedLayout />}>
```

- [ ] **Step 2: 构建与测试**

Run: `cd web && npm run build`
Expected: 构建通过

Run: `cd web && npm test`
Expected: 全部通过

- [ ] **Step 3: 提交**

```bash
git add web/src/pages/Review.tsx web/src/App.tsx
git commit -m "feat(review): add public no-login review page"
```

---

### Task 11: 发布页评论角标与警告展示

**Files:**
- Modify: `web/src/pages/Publish.tsx:860-864`（在账号缺失提示前插入角标；警告列表已由 `job.checks.issues` 通用渲染）

**Interfaces:**
- Consumes: Task 6 `JobOut.unresolved_comments`、`content_not_approved` 规则
- Produces: 发布页任务卡片展示「待处理评论 N」并可跳转项目详情

- [ ] **Step 1: 实现角标与警告空态**

在 `web/src/pages/Publish.tsx` 的 `{missingAccount && job.status === "approved" && (` 之前插入：

```tsx
{(job.unresolved_comments ?? 0) > 0 && (
  <Link
    className="mt-3 inline-flex rounded-full bg-honey-100 px-3 py-1 text-xs font-medium text-honey-700 hover:bg-honey-100"
    to={`/projects/${job.project_id}`}
  >
    待处理评论 {job.unresolved_comments} 条
  </Link>
)}
```

在既有 `job.checks.issues` 列表内追加无额外处理（`content_not_approved` 已经是 warn 级文案「稿件尚未通过审稿」，会以 `[警告]` 展示）。

- [ ] **Step 2: 构建与测试**

Run: `cd web && npm run build`
Expected: 构建通过

Run: `cd web && npm test`
Expected: 全部通过

- [ ] **Step 3: 提交**

```bash
git add web/src/pages/Publish.tsx
git commit -m "feat(review): surface unresolved comment badges on publish page"
```

---

### Task 12: 文档、全量验证与浏览器验收

**Files:**
- Create: `docs/review-collaboration.md`
- Modify: `README.md:3`（协作闭环补充审稿短语）
- Modify: `docs/原生AI新媒体运营系统-开发文档.md`（在协作能力一节追加审稿子能力）

**Interfaces:**
- 无新增代码；收敛文档与验收记录。

- [ ] **Step 1: 编写文档**

`docs/review-collaboration.md`：

```markdown
# 审稿协作（批次 2）

## 能力

- 行内评论：锚定正文选中文字，跨版本自动重新定位；定位失败显示为「已失效定位」，不静默丢弃。
- 免登录审稿：`view` / `comment` 两种作用域，有效期 1 / 7 / 30 天，可随时吊销。
- 版本对比：行级 diff，正文两侧合计超过 200KB 时提示改用版本切换。
- 审稿状态：`draft → in_review → approved`，`approved → in_review` 可退回；发布前检查给出「稿件尚未通过审稿」警告，不阻断发布。

## 权限

| 操作 | 最低角色 |
|---|---|
| 查看评论 / 版本 / diff / 审稿链接列表 | viewer |
| 创建、解决、重开评论 | editor |
| 删除评论 | 作者本人或 admin |
| 状态流转 | editor |
| 创建审稿链接 | editor |
| 吊销审稿链接 | 创建者或 admin |

## API

| 方法 | 路径 |
|---|---|
| GET | `/api/contents/{id}/comments?version=` |
| POST | `/api/contents/{id}/comments` |
| PATCH | `/api/comments/{id}` |
| DELETE | `/api/comments/{id}` |
| GET | `/api/contents/{id}/versions/{a}/diff/{b}` |
| PATCH | `/api/contents/{id}/status` |
| POST / GET | `/api/contents/{id}/review-shares` |
| DELETE | `/api/review-shares/{id}` |
| GET | `/api/public/review/{token}` |
| POST | `/api/public/review/{token}/comments` |
| GET | `/api/public/review/{token}/files?ref=&exp=&sig=` |

## 访客与安全

- 审稿令牌为独立 JWT（`typ=review_share`），数据库按 `jti` 支持吊销；过期或吊销返回 410。
- 访客评论只允许顶层评论，昵称 ≤40 字、正文 ≤2000 字；每令牌每 IP 每分钟 5 条、每小时 30 条。
- 图片通过 15 分钟 HMAC 签名 URL 提供，签名绑定令牌、资源引用与过期时间；响应带 `nosniff`，审稿页 `Referrer-Policy: no-referrer`。
- 审计只记录审稿链接创建/吊销与状态流转，不记录令牌、签名、正文或访客昵称。

## 错误码

| code | HTTP | 场景 |
|---|---|---|
| `content_not_found` / `comment_not_found` / `review_share_not_found` | 404 | 不存在或跨租户 |
| `review_share_expired` | 410 | 令牌过期或已吊销 |
| `review_share_scope_denied` | 403 | view 令牌尝试评论 |
| `guest_comment_rate_limited` | 429 | 访客评论超频 |
| `diff_too_large` | 422 | 版本对比正文过大 |
| `invalid_anchor` | 400 | 评论锚点越界或超过 300 字 |
| `invalid_parent` | 400 | 回复层级超过一层 |
| `invalid_status_transition` | 409 | 审稿状态流转不允许 |
| `review_file_signature_invalid` | 403 | 图片签名错误或过期 |
| `content_not_approved` | —（precheck warn） | 发布前检查警告 |

## 验收步骤

1. `make dev` 启动后端，`cd web && npm run dev` 启动前端，登录管理员账号。
2. 项目详情创建内容与至少两个版本；选中正文文字添加评论；在另一版本确认评论重新定位。
3. 提交审稿 → 标记通过 → 退回，确认状态与审计记录。
4. 生成「可评论 / 7 天」链接，在无痕窗口打开 `/review/{token}`，确认图片可见、访客可评论、`view` 链接不能评论。
5. 发布页创建发布任务并执行检查，确认出现「稿件尚未通过审稿」警告且任务仍可继续；任务卡片显示待处理评论数。
```

`README.md` 第 3 行改为：

```markdown
云AI新媒体运营系统覆盖「画像 → 创作 → 审稿 → 发布 → 数据复盘」闭环，并在其上提供三层 AI
```

（该行已含「审稿」；若本地版本无此词，保持现有表述并在协作团队段落后补一句：「团队可在项目详情内对正文行内评论、生成免登录审稿链接、跨版本对比并流转审稿状态。」）

- [ ] **Step 2: 全量后端验证**

Run: `cd backend && uv run pytest -q`
Expected: 全部通过

Run: `cd backend && uv run ruff check .`
Expected: All checks passed

Run: `cd backend && uv run alembic upgrade head`
Expected: 升级到 `f7a8b9c0d1e2`

- [ ] **Step 3: 全量前端验证**

Run: `cd web && npm test`
Expected: 全部通过

Run: `cd web && npm run build`
Expected: 构建通过

- [ ] **Step 4: 浏览器验收**

1. `make dev`（后端 8000）与 `cd web && npm run dev`（前端 5173），使用默认管理员登录。
2. 新建项目与内容，创建第二个版本；在项目详情点「审稿」，选中文字添加评论，确认高亮与角标。
3. 在版本下拉切换，确认评论锚点状态；打开「显示已解决」验证折叠。
4. 点击「提交审稿」→「标记通过」→「退回」，确认状态标签与按钮变化。
5. 在「免登录审稿链接」生成 `comment` / 7 天链接，复制到无痕窗口打开，确认正文图片、评论列表与访客评论；再用 `view` 链接确认无评论框。
6. 到发布页创建任务并检查，确认「稿件尚未通过审稿」警告与待处理评论角标。

- [ ] **Step 5: 提交**

```bash
git add docs/review-collaboration.md README.md docs/原生AI新媒体运营系统-开发文档.md
git commit -m "docs(review): document collaboration scopes, APIs and acceptance"
```

---

## 自检清单

- [ ] 12 个任务均有独立可验证交付物与提交。
- [ ] 全部新增 API 有租户隔离测试；公开接口只暴露单篇内容。
- [ ] 令牌/签名/昵称/正文不进入审计 detail 或日志。
- [ ] 发布前警告不阻断发布，`run_precheck` 仍可被无 `content_status` 的调用方使用。
- [ ] 前端 `npm run build` 与后端 `ruff` 全绿。
- [ ] 浏览器验收覆盖 editor 与无痕访客两条路径。
```
