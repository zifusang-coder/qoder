# 批次 4（公众号深化）实施计划：留言管理、排版主题增强与指标错误映射

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让公众号运营闭环补齐最后一段：同步并操作文章留言、把排版主题扩展到版式/图片/组件并支持另存主题、把公众号接口错误统一映射为可操作的前端提示。

**Architecture:** 新增租户级 `wechat_articles` / `wechat_comments` 两表；账号 `meta` 增加 `publish_mode`（默认 `draft`）与 `comment_capability`。`WeChatMPAdapter` 增加 freepublish 提交与轮询，发布成功后把定位信息（`publish_id` / `article_id` / `msg_data_id` / `article_url`）落 `wechat_articles`；留言同步通过独立的留言接口客户端（列表分页、回复、精选、删除、开关、能力探测），每日 cron 只同步近 30 天文章、单篇最多 100 条。主题 token 向后兼容扩展 13 个可选字段，后端渲染补白名单清洗并输出受控组件（关注引导 / 二维码 / 往期推荐占位）。指标错误统一走 `map_wechat_error`。

**Tech Stack:** FastAPI + async SQLAlchemy 2.0 + Pydantic v2 + Alembic + arq；httpx（respx 测试）；React 19 + react-router 7 + TanStack Query + vitest。

**Spec:** `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §5.4（另见 §6 数据模型、§8 权限与安全、§9 错误码、§10 前端、§11 测试、§15 依赖）

## Global Constraints

- 所有新表继承 `TenantScoped`；所有读写按 `tenant_id` 过滤，跨租户一律 404（`article_not_found` / `comment_not_found`）。
- 角色：文章/留言列表 = viewer+；同步、能力探测 = admin+；回复、精选/取消、删除、留言开关 = editor+。
- 公众号调用只暴露异常类名与 `errcode`/`errmsg` 摘要；**绝不**回显 URL、token、secret、openid。留言只存昵称与内容，不存 openid；平台不返回昵称时 `nickname` 存空串，展示为「读者」。
- 错误映射（spec §9）：权限拒绝（`48001` / `61023`）→ `409 wechat_metrics_denied`；IP 白名单（`40164`）→ `409 wechat_ip_not_allowed`；频率限制（`45009` / `45047`）→ `429 wechat_rate_limited`；其他 → `502 wechat_metrics_failed`。留言侧权限拒绝 → `409 wechat_comment_unsupported`，其他失败 → `502 wechat_comment_failed`。
- 降级优先于伪造：拿不到 `msg_data_id` 时把 `comment_capability` 置 `unavailable` 并在 UI 说明，不猜测、不伪造成功；任何真实环境不可用都要在验收产物里写明「未验证」。
- `publish_mode` 默认 `draft`；只有账号显式设为 `freepublish` 才调用发布接口，且仍需审核通过后人工触发执行。
- 主题 token 扩展必须向后兼容：默认 token 下 `render_wechat_html` 输出保持逐字节不变（既有测试锁定）；新 token 只在非默认值时注入样式。
- 后端渲染必须先白名单清洗再注入内联样式；组件只输出受控 HTML，不引入脚本；文本 token 转义后输出。
- 审计：`wechat.article.record` / `wechat.article.sync` / `wechat.comment.reply` / `elect` / `unelect` / `delete` / `toggle` / `account.comment_test`；detail 只存文章/评论标识与布尔状态。
- 命令：后端 `cd backend && uv run pytest -q`、`cd backend && uv run ruff check .`；前端 `cd web && npm test -- --run`、`cd web && npm run build`。
- 安全与运维（持续有效）：不要把任何原始凭据写入响应/日志/审计 detail/通知；不要修改 `.env`；不要删除 Docker 卷；不要 force-push/amend；未获指示不 push/merge；不动其他项目的容器/服务器。生产公众号验证只使用本机或经用户确认的环境。

### 计划期裁决（spec 未尽或存疑处，以本节为准）

1. **`wechat_articles` 增加 `article_index`（`Integer`，默认 0）**：留言接口按 `msg_data_id + index` 定位，spec 模型漏列。多图文只取第 0 篇做留言管理，其余暂不暴露。
2. **`msg_data_id` 获取容错**：freepublish 查询响应中依次尝试 `msg_data_id`、`article_detail.msg_data_id`、`article_detail.item[0].msg_data_id`；全部缺失时文章行仍落库但 `comment_capability="unavailable"`，UI 明确提示。真实响应形状以真机验证为准，代码不假设单一字段。
3. **手动关联折叠进 `POST /wechat/articles/sync`**：spec 路由表只有 sync，但正文要求「按 URL/标题手动关联」。`SyncIn` 支持 `account_id + article_url + title + msg_data_id?` 建/更新手动文章后再同步；也支持 `article_id` / `job_id` / 空 body 三种刷新模式。手动关联缺少 `msg_data_id` 时文章落库但能力标 `unavailable`。
4. **留言操作复用单端点**：`POST /wechat/comments/{id}/elect` 用 `{elected: bool}` 同时覆盖精选与取消（审计分 `wechat.comment.elect` / `wechat.comment.unelect`）；`POST /wechat/articles/{id}/comment-switch` 用 `{open: bool}`。
5. **`nickname` 不来自平台**：`comment/list` 只返回 openid 不返回昵称；本系统不存 openid，`nickname` 恒为空串，API 输出统一为「读者」。不额外调用用户信息接口。
6. **主题组件只在一键草稿与预览生效**：worker 自动发布沿用适配器现有的纯 Markdown 渲染（批次 2 现状），不注入主题/组件；二维码由「一键草稿」端点把品牌套件 `qr_asset_id` 上传微信图床后传入渲染器，上传失败则省略二维码且不阻塞草稿。
7. **`sectionPadding` 校验修复**：允许空串（省略 padding）与 1–4 个间距值（`px|em|%`）。原测试里把 `1em 2em` 当危险值的断言改为真正的危险输入。
8. **指标失败持久化用账号 meta**：worker 失败写入 `meta.metrics_last_error = {code, at}` 并调 `report_failure`；成功清除；通知中心据此生成 `failure` 项，不新增表。
9. **分析页手动刷新用 `POST /analytics/refresh`（admin+）**：逐账号回收，单账号失败只体现在结果里；指定 `account_id` 时失败直接抛映射后的错误。
10. **新增错误码 `wechat_comment_failed`（502）** 作为留言接口兜底的扩展码，其余沿用 spec §9；`wechat_comment_no_article`（409）用于能力探测时租户还没有可定位文章。

---

## 文件结构

**后端新增**

- `backend/app/models/wechat.py` — 追加 `WechatArticle` / `WechatComment`
- `backend/migrations/versions/c4d5e6f7a8b9_add_wechat_articles_and_comments.py`
- `backend/app/services/wechat_comments.py` — 留言接口客户端、解析、能力探测、错误映射
- `backend/app/services/wechat_articles.py` — 文章落库、定位信息提取、留言同步编排、手动关联
- `backend/app/api/wechat_comments.py` — 文章/留言 API
- `backend/tests/test_wechat_articles.py`
- `backend/tests/test_wechat_comments.py`
- `backend/tests/test_wechat_comment_api.py`
- `backend/tests/test_wechat_article_sync.py`

**后端修改**

- `backend/app/services/wechat_metrics.py` — `map_wechat_error`、IP/频率码常量
- `backend/app/services/wechat_render.py` — 新 token 默认值、清洗、组件、`qr_url`
- `backend/app/api/wechat_themes.py` — 无需改（token 校验走服务）
- `backend/app/services/wechat_themes.py` — 新 token 校验、`sectionPadding` 修复
- `backend/app/api/accounts.py` — `_clean_meta` 支持 `publish_mode` / `comment_capability`；metrics-test 走映射
- `backend/app/publish/registry.py` — meta_fields 增加 `publish_mode`、`comment_capability`
- `backend/app/publish/wechat.py` — freepublish 提交/轮询
- `backend/app/services/publish.py` — 发布成功后落文章行（wechat + freepublish）
- `backend/app/worker.py` — 指标失败持久化 + `report_failure`；留言同步 cron
- `backend/app/services/notifications.py` — 公众号指标失败通知项
- `backend/app/api/analytics.py` — `POST /analytics/refresh`
- `backend/app/main.py` — 注册 `wechat_comments.router`
- `backend/tests/test_wechat_metrics.py`、`test_wechat_themes.py`、`test_wechat_draft.py`、`test_notifications.py`、`test_wechat_media.py` 相关断言更新

**前端新增**

- `web/src/wechatComments.ts` — 类型、视图模型、错误码文案
- `web/src/pages/WechatComments.tsx` — 留言管理页
- `web/src/__tests__/wechatComments.test.ts`
- `web/src/__tests__/wechatThemeTokens.test.ts`

**前端修改**

- `web/src/wechatThemes.ts` — 新 token 默认值与内置主题扩展
- `web/src/wechat.ts` — 新样式注入、组件、`qrUrl`
- `web/src/components/PlatformPreview.tsx` — 组件渲染、主题另存入口（经父组件）
- `web/src/pages/Publish.tsx` — 另存为主题、二维码预览
- `web/src/pages/Accounts.tsx` — publish_mode、留言能力探测
- `web/src/pages/Analytics.tsx` — 手动刷新按钮
- `web/src/auth.ts`、`web/src/components/NavIcon.tsx`、`web/src/App.tsx` — `/wechat-comments` 导航与路由
- `web/src/types.ts` — `Account.meta` 使用处（无需结构改动）

**文档**

- `docs/wechat-comments.md`（新增）
- `docs/wechat-themes.md`（扩展，如已存在）或 `docs/assets-library.md` 相邻位置补主题说明
- `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §15 只在必要时补验证结论

---

### Task 1: 数据模型与迁移（`wechat_articles` / `wechat_comments`）

**Files:**
- Modify: `backend/app/models/wechat.py`
- Create: `backend/migrations/versions/c4d5e6f7a8b9_add_wechat_articles_and_comments.py`
- Test: `backend/tests/test_wechat_articles.py`

**Interfaces:**
- Produces: `WechatArticle`（字段见下）、`WechatComment`（字段见下），供 Task 3/4/5 使用。
- Produces: 迁移 revision `c4d5e6f7a8b9`，`down_revision="b3a4c5d6e7f8"`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_articles.py
import uuid

from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.models.publish import PlatformAccount
from app.models.wechat import WechatArticle, WechatComment


async def _account(db_session):
    row = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="留言号",
        credential_enc="x", status="active", meta={},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def test_article_defaults(db_session):
    account = await _account(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id, title="标题",
        article_url="https://mp.weixin.qq.com/s/x",
    )
    db_session.add(article)
    await db_session.commit()
    await db_session.refresh(article)
    assert article.comment_capability == "unknown"
    assert article.article_index == 0
    assert article.publish_id is None


async def test_comment_unique_per_article(db_session):
    account = await _account(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id, title="标题"
    )
    db_session.add(article)
    await db_session.commit()
    db_session.add_all([
        WechatComment(tenant_id=DEFAULT_TENANT_ID, article_id=article.id, platform_comment_id="1"),
        WechatComment(tenant_id=DEFAULT_TENANT_ID, article_id=article.id, platform_comment_id="1"),
    ])
    try:
        await db_session.commit()
    except Exception:
        await db_session.rollback()
    else:
        raise AssertionError("重复 platform_comment_id 应被唯一约束拒绝")
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert rows == []
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_articles.py -q`
Expected: FAIL（`ImportError: cannot import name 'WechatArticle'`）

- [ ] **Step 3: 实现模型**

```python
# backend/app/models/wechat.py（追加）
import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, UtcDateTime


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
```

- [ ] **Step 4: 写迁移**

```python
# backend/migrations/versions/c4d5e6f7a8b9_add_wechat_articles_and_comments.py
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
        sa.Column("account_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("publish_id", sa.String(length=100), nullable=True),
        sa.Column("article_id", sa.String(length=100), nullable=True),
        sa.Column("msg_data_id", sa.String(length=100), nullable=True),
        sa.Column("article_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("article_url", sa.String(length=1000), nullable=False, server_default=sa.text("''")),
        sa.Column("title", sa.String(length=300), nullable=False, server_default=sa.text("''")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("comment_capability", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["platform_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["publish_jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "account_id", "publish_id", name="uq_wechat_articles_publish"),
    )
    op.create_index("ix_wechat_articles_account_id", "wechat_articles", ["account_id"])
    op.create_index("ix_wechat_articles_job_id", "wechat_articles", ["job_id"])
    op.create_index("ix_wechat_articles_tenant_published", "wechat_articles", ["tenant_id", "published_at"])
    op.create_index("ix_wechat_articles_tenant_id", "wechat_articles", ["tenant_id"])
    op.create_table(
        "wechat_comments",
        sa.Column("article_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("platform_comment_id", sa.String(length=64), nullable=False),
        sa.Column("nickname", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("content", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("platform_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_elected", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reply_content", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("reply_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["article_id"], ["wechat_articles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("article_id", "platform_comment_id", name="uq_wechat_comments_platform"),
    )
    op.create_index("ix_wechat_comments_article_id", "wechat_comments", ["article_id"])
    op.create_index("ix_wechat_comments_tenant_article", "wechat_comments", ["tenant_id", "article_id"])
    op.create_index("ix_wechat_comments_tenant_id", "wechat_comments", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_wechat_comments_tenant_id", table_name="wechat_comments")
    op.drop_index("ix_wechat_comments_tenant_article", table_name="wechat_comments")
    op.drop_index("ix_wechat_comments_article_id", table_name="wechat_comments")
    op.drop_table("wechat_comments")
    op.drop_index("ix_wechat_articles_tenant_id", table_name="wechat_articles")
    op.drop_index("ix_wechat_articles_tenant_published", table_name="wechat_articles")
    op.drop_index("ix_wechat_articles_job_id", table_name="wechat_articles")
    op.drop_index("ix_wechat_articles_account_id", table_name="wechat_articles")
    op.drop_table("wechat_articles")
```

注意：`TenantMixin` 自带 `index=True`，迁移里的 `ix_wechat_articles_tenant_id` / `ix_wechat_comments_tenant_id` 不要漏，否则 autogenerate 会对不上。

- [ ] **Step 5: 运行测试与迁移校验**

Run: `cd backend && uv run pytest tests/test_wechat_articles.py -q`
Expected: PASS

Run: `cd backend && uv run alembic heads`
Expected: 输出 `c4d5e6f7a8b9 (head)`

- [ ] **Step 6: 提交**

```bash
git add backend/app/models/wechat.py backend/migrations/versions/c4d5e6f7a8b9_add_wechat_articles_and_comments.py backend/tests/test_wechat_articles.py
git commit -m "feat(wechat): add article and comment models with migration"
```

---

### Task 2: 微信错误映射与 metrics-test 改造

**Files:**
- Modify: `backend/app/services/wechat_metrics.py`
- Modify: `backend/app/api/accounts.py`（`_clean_meta` + `metrics_test`）
- Modify: `backend/app/publish/registry.py`
- Test: `backend/tests/test_wechat_metrics.py`

**Interfaces:**
- Produces: `IP_NOT_ALLOWED_CODES = (40164,)`、`RATE_LIMIT_CODES = (45009, 45047)`、`map_wechat_error(exc: WechatMetricsError) -> AppError`，供 Task 4/6 使用。
- Produces: 账号 meta 字段允许 `publish_mode`（`""` / `draft` / `freepublish`）与 `comment_capability`（`""` / `unknown` / `available` / `unavailable`）。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_metrics.py（追加）
from app.services.wechat_metrics import WechatMetricsError, map_wechat_error


def test_map_wechat_error_codes():
    assert map_wechat_error(WechatMetricsError("x", 48001)).code == "wechat_metrics_denied"
    assert map_wechat_error(WechatMetricsError("x", 61023)).code == "wechat_metrics_denied"
    assert map_wechat_error(WechatMetricsError("x", 40164)).code == "wechat_ip_not_allowed"
    assert map_wechat_error(WechatMetricsError("x", 45009)).code == "wechat_rate_limited"
    assert map_wechat_error(WechatMetricsError("x", 45047)).code == "wechat_rate_limited"
    fallback = map_wechat_error(WechatMetricsError("x", 0))
    assert (fallback.code, fallback.status) == ("wechat_metrics_failed", 502)


@respx.mock
async def test_metrics_test_ip_not_allowed(client, db_session):
    account = await _wechat_account(db_session, meta={})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 40164, "errmsg": "ip"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "wechat_ip_not_allowed"
    assert "白名单" in body["message"]
    await db_session.refresh(account)
    assert "metrics_capability" not in account.meta


@respx.mock
async def test_metrics_test_rate_limited(client, db_session):
    account = await _wechat_account(db_session, meta={})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 45009, "errmsg": "freq"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 429
    assert resp.json()["code"] == "wechat_rate_limited"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q -k "map_wechat_error or ip_not_allowed or rate_limited"`
Expected: FAIL（`ImportError: map_wechat_error`）

- [ ] **Step 3: 实现映射**

```python
# backend/app/services/wechat_metrics.py（追加常量与函数）
IP_NOT_ALLOWED_CODES = (40164,)
RATE_LIMIT_CODES = (45009, 45047)


def map_wechat_error(exc: WechatMetricsError) -> AppError:
    if exc.errcode in METRIC_DENIED_CODES:
        return AppError(
            "wechat_metrics_denied",
            "公众号接口权限不足，请在公众号后台确认「数据统计」接口权限",
            409,
        )
    if exc.errcode in IP_NOT_ALLOWED_CODES:
        return AppError(
            "wechat_ip_not_allowed",
            "公众号 IP 白名单未放行，请将服务器出口 IP 加入公众号后台白名单",
            409,
        )
    if exc.errcode in RATE_LIMIT_CODES:
        return AppError(
            "wechat_rate_limited", "公众号接口调用频率受限，请稍后重试", 429
        )
    return AppError("wechat_metrics_failed", "公众号接口调用失败，请稍后重试", 502)
```

- [ ] **Step 4: 改造 metrics-test 与 meta 校验**

`backend/app/api/accounts.py` 的 `metrics_test` 分支改为：

```python
    except WechatMetricsError as exc:
        if exc.errcode in METRIC_DENIED_CODES:
            ok, capability = False, "unavailable"
        else:
            raise map_wechat_error(exc) from None
```

导入改为 `from app.services.wechat_metrics import METRIC_DENIED_CODES, WechatMetricsError, fetch_article_summary, map_wechat_error, stable_access_token`。

`_clean_meta` 增加分支（放在 `metrics_capability` 分支后）：

```python
        elif key == "publish_mode":
            if value not in ("", "draft", "freepublish"):
                raise ValueError("meta 字段 publish_mode 只能为 draft/freepublish/空")
            cleaned[key] = value
        elif key == "comment_capability":
            if value not in ("", "unknown", "available", "unavailable"):
                raise ValueError(
                    "meta 字段 comment_capability 只能为 unknown/available/unavailable/空"
                )
            cleaned[key] = value
```

`backend/app/publish/registry.py` 的 wechat `meta_fields` 追加 `"publish_mode", "comment_capability"`，并把 `note` 改成：

```python
        note="默认创建草稿；账号开启 freepublish 后审核通过执行时会提交发布并尝试记录留言定位信息",
```

- [ ] **Step 5: 更新既有测试与新增 meta 校验测试**

- `test_wechat_metrics.py` 里原先断言 `502 metrics_test_failed` 的用例（若有）改为对应映射码。
- 新增（`test_accounts.py` 或就近文件）：

```python
async def test_account_meta_accepts_publish_mode(client, db_session):
    from app.models.publish import PlatformAccount
    from app.services.encryption import encrypt_secret

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="模式号",
        credential_enc=encrypt_secret('{"app_id":"a","app_secret":"s"}'),
        status="active", meta={"thumb_media_id": "t"},
    )
    db_session.add(account)
    await db_session.commit()
    resp = await client.patch(
        f"/api/accounts/{account.id}",
        json={"meta": {"publish_mode": "freepublish"}},
    )
    assert resp.status_code == 200
    assert resp.json()["meta"]["publish_mode"] == "freepublish"
    assert resp.json()["meta"]["thumb_media_id"] == "t"
```

（若既有账号测试文件已有 helper，复用其创建方式；`encrypt_secret` 的真实导入路径以仓库为准。）

- [ ] **Step 6: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py tests/test_accounts.py tests/test_platform_registry.py -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add backend/app/services/wechat_metrics.py backend/app/api/accounts.py backend/app/publish/registry.py backend/tests/test_wechat_metrics.py backend/tests/test_accounts.py
git commit -m "feat(wechat): map platform errors to actionable codes"
```

---

### Task 3: 留言接口客户端服务

**Files:**
- Create: `backend/app/services/wechat_comments.py`
- Test: `backend/tests/test_wechat_comments.py`

**Interfaces:**
- Consumes: `stable_access_token`、`WechatMetricsError`、`METRIC_DENIED_CODES`（Task 2 前已存在）。
- Produces:
  - `WechatCommentError(message, errcode=0)`
  - `comment_token(client, creds) -> str`
  - `fetch_comments(client, token, msg_data_id, *, index=0, limit=100) -> dict`（`{total, items, truncated}`）
  - `comment_action(client, token, action, *, msg_data_id, user_comment_id=None, content=None, index=0) -> None`
  - `probe_comment_capability(client, token, msg_data_id) -> str`
  - `parse_comment(item: dict) -> dict`
  - `map_comment_error(exc) -> AppError`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_comments.py
import httpx
import pytest
import respx
from httpx import Response

from app.services.wechat_comments import (
    DELETE_URL,
    LIST_URL,
    REPLY_URL,
    WechatCommentError,
    comment_action,
    fetch_comments,
    map_comment_error,
    parse_comment,
    probe_comment_capability,
)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


@respx.mock
async def test_fetch_comments_paginates_and_caps():
    route = respx.post(LIST_URL).mock(
        side_effect=[
            Response(200, json={"total": 120, "comment": [
                {"user_comment_id": i, "content": f"c{i}", "comment_type": 1}
                for i in range(50)
            ]}),
            Response(200, json={"total": 120, "comment": [
                {"user_comment_id": i, "content": f"c{i}"} for i in range(50, 100)
            ]}),
        ]
    )
    async with _client() as client:
        data = await fetch_comments(client, "T", "msg-1")
    assert len(data["items"]) == 100
    assert data["truncated"] is True
    assert route.call_count == 2
    payload = route.calls[0].request.content
    assert b'"msg_data_id":"msg-1"' in payload.replace(b" ", b"")


@respx.mock
async def test_fetch_comments_returns_error():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api"})
    )
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await fetch_comments(client, "T", "msg-1")
    assert exc.value.errcode == 48001


@respx.mock
async def test_comment_action_reply_payload():
    route = respx.post(REPLY_URL).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(
            client, "T", "reply", msg_data_id="msg-1", user_comment_id="7", content="谢谢"
        )
    body = route.calls[0].request.content.decode()
    assert '"user_comment_id":7' in body.replace(" ", "")
    assert '"content":"谢谢"' in body


@respx.mock
async def test_comment_action_delete():
    route = respx.post(DELETE_URL).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(client, "T", "delete", msg_data_id="msg-1", user_comment_id=7)
    assert route.called


@respx.mock
async def test_probe_capability():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    async with _client() as client:
        assert await probe_comment_capability(client, "T", "msg-1") == "unavailable"
    respx.post(LIST_URL).mock(return_value=Response(200, json={"total": 0, "comment": []}))
    async with _client() as client:
        assert await probe_comment_capability(client, "T", "msg-1") == "available"


def test_parse_comment_maps_elected_and_reply():
    parsed = parse_comment({
        "user_comment_id": 9, "content": "你好", "comment_type": 1,
        "create_time": 1700000000,
        "reply": {"content": "谢谢", "create_time": 1700000100},
    })
    assert parsed["platform_comment_id"] == "9"
    assert parsed["content"] == "你好"
    assert parsed["is_elected"] is True
    assert parsed["reply_content"] == "谢谢"
    assert parsed["platform_created_at"].year == 2023


def test_map_comment_error_codes():
    assert map_comment_error(WechatCommentError("x", 48001)).code == "wechat_comment_unsupported"
    assert map_comment_error(WechatCommentError("x", 40164)).code == "wechat_ip_not_allowed"
    assert map_comment_error(WechatCommentError("x", 45009)).code == "wechat_rate_limited"
    assert map_comment_error(WechatCommentError("x", 0)).code == "wechat_comment_failed"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_comments.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现服务**

```python
# backend/app/services/wechat_comments.py
"""公众号留言接口：列表分页、回复/精选/删除/开关、能力探测与错误映射。

错误只保留异常类名与 errcode/errmsg 摘要，不记录 URL、token 或 openid。
"""

import httpx
from datetime import UTC, datetime

from app.errors import AppError
from app.services.wechat_metrics import (
    IP_NOT_ALLOWED_CODES,
    METRIC_DENIED_CODES,
    RATE_LIMIT_CODES,
    WechatMetricsError,
    stable_access_token,
)

BASE_URL = "https://api.weixin.qq.com/cgi-bin/comment"
LIST_URL = f"{BASE_URL}/list"
REPLY_URL = f"{BASE_URL}/reply/add"
ELECT_URL = f"{BASE_URL}/markelect"
UNELECT_URL = f"{BASE_URL}/unmarkelect"
DELETE_URL = f"{BASE_URL}/delete"
OPEN_URL = f"{BASE_URL}/open"
CLOSE_URL = f"{BASE_URL}/close"
TIMEOUT = 15.0
PAGE_SIZE = 50
MAX_COMMENTS = 100

ACTION_URLS = {
    "reply": REPLY_URL,
    "elect": ELECT_URL,
    "unelect": UNELECT_URL,
    "delete": DELETE_URL,
    "open": OPEN_URL,
    "close": CLOSE_URL,
}


class WechatCommentError(RuntimeError):
    def __init__(self, message: str, errcode: int = 0):
        super().__init__(message)
        self.errcode = errcode


async def comment_token(client: httpx.AsyncClient, creds: dict) -> str:
    try:
        return await stable_access_token(client, creds)
    except WechatMetricsError as exc:
        raise WechatCommentError(str(exc), errcode=exc.errcode) from None


async def _post(
    client: httpx.AsyncClient, url: str, token: str, payload: dict
) -> dict:
    try:
        response = await client.post(
            url, params={"access_token": token}, json=payload, timeout=TIMEOUT
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatCommentError(
            f"公众号留言接口请求失败（{type(exc).__name__}）"
        ) from None
    except ValueError:
        raise WechatCommentError("公众号留言接口响应格式异常") from None
    if not isinstance(data, dict):
        raise WechatCommentError("公众号留言接口响应格式异常")
    return data


def _check(data: dict) -> None:
    errcode = data.get("errcode")
    if errcode:
        raise WechatCommentError(
            f"公众号留言接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}",
            errcode=int(errcode),
        )


async def fetch_comments(
    client: httpx.AsyncClient,
    token: str,
    msg_data_id: str,
    *,
    index: int = 0,
    limit: int = MAX_COMMENTS,
) -> dict:
    items: list[dict] = []
    total = 0
    begin = 0
    while begin < limit:
        data = await _post(
            client,
            LIST_URL,
            token,
            {
                "msg_data_id": msg_data_id,
                "index": index,
                "begin": begin,
                "count": min(PAGE_SIZE, limit - begin),
                "type": 0,
            },
        )
        _check(data)
        total = int(data.get("total") or 0)
        page = data.get("comment") if isinstance(data.get("comment"), list) else []
        items.extend(item for item in page if isinstance(item, dict))
        if len(page) < PAGE_SIZE or len(items) >= min(total, limit):
            break
        begin += PAGE_SIZE
    return {
        "total": total,
        "items": items[:limit],
        "truncated": total > limit,
    }


async def comment_action(
    client: httpx.AsyncClient,
    token: str,
    action: str,
    *,
    msg_data_id: str,
    user_comment_id: int | str | None = None,
    content: str | None = None,
    index: int = 0,
) -> None:
    url = ACTION_URLS.get(action)
    if url is None:
        raise ValueError(f"unknown comment action: {action}")
    payload: dict = {"msg_data_id": msg_data_id, "index": index}
    if user_comment_id is not None:
        payload["user_comment_id"] = int(user_comment_id)
    if action == "reply":
        text = (content or "").strip()
        if not text:
            raise AppError("comment_reply_empty", "回复内容不能为空", 422)
        payload["content"] = text[:600]
    data = await _post(client, url, token, payload)
    _check(data)


async def probe_comment_capability(
    client: httpx.AsyncClient, token: str, msg_data_id: str
) -> str:
    data = await _post(
        client,
        LIST_URL,
        token,
        {"msg_data_id": msg_data_id, "index": 0, "begin": 0, "count": 1, "type": 0},
    )
    errcode = int(data.get("errcode") or 0)
    if errcode in METRIC_DENIED_CODES:
        return "unavailable"
    if errcode:
        raise WechatCommentError(
            f"公众号留言接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}",
            errcode=errcode,
        )
    return "available"


def _timestamp(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC) if value else None
    except (TypeError, ValueError, OSError):
        return None


def parse_comment(item: dict) -> dict:
    reply = item.get("reply") if isinstance(item.get("reply"), dict) else {}
    return {
        "platform_comment_id": str(item.get("user_comment_id") or ""),
        "content": str(item.get("content") or "")[:1000],
        "platform_created_at": _timestamp(item.get("create_time")),
        "is_elected": int(item.get("comment_type") or 0) == 1,
        "reply_content": str(reply.get("content") or "")[:1000],
        "reply_at": _timestamp(reply.get("create_time")),
    }


def map_comment_error(exc: WechatCommentError) -> AppError:
    if exc.errcode in METRIC_DENIED_CODES:
        return AppError(
            "wechat_comment_unsupported",
            "账号无留言权限或文章缺少定位信息，请在公众号后台确认留言功能已开通",
            409,
        )
    if exc.errcode in IP_NOT_ALLOWED_CODES:
        return AppError(
            "wechat_ip_not_allowed",
            "公众号 IP 白名单未放行，请将服务器出口 IP 加入公众号后台白名单",
            409,
        )
    if exc.errcode in RATE_LIMIT_CODES:
        return AppError(
            "wechat_rate_limited", "公众号接口调用频率受限，请稍后重试", 429
        )
    return AppError("wechat_comment_failed", "公众号留言接口调用失败，请稍后重试", 502)
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_comments.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/app/services/wechat_comments.py backend/tests/test_wechat_comments.py
git commit -m "feat(wechat): add comment API client with capability probe"
```

---

### Task 4: 文章落库、freepublish 与留言同步编排

**Files:**
- Create: `backend/app/services/wechat_articles.py`
- Modify: `backend/app/publish/wechat.py`
- Modify: `backend/app/services/publish.py`
- Test: `backend/tests/test_wechat_article_sync.py`
- Test: `backend/tests/test_wechat_draft.py`（freepublish 适配器用例）

**Interfaces:**
- Consumes: Task 1 模型、Task 3 `fetch_comments` / `comment_token` / `parse_comment` / `WechatCommentError`。
- Produces:
  - `extract_publish_info(raw: dict) -> dict`（`publish_id/article_id/msg_data_id/article_url`）
  - `record_published_article(session, *, job, account, title, result) -> WechatArticle`
  - `sync_article_comments(session, article, account, *, now=None) -> dict`（`{fetched, denied, unsupported, removed}`）
  - `sync_recent_articles(session, account, *, now, days=30) -> dict`
  - `link_manual_article(session, *, account, title, article_url, msg_data_id) -> WechatArticle`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_article_sync.py
import json
import uuid
from datetime import UTC, datetime

import httpx
import respx
from httpx import Response
from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.models.publish import PlatformAccount
from app.models.wechat import WechatArticle, WechatComment
from app.publish.base import PublishResult
from app.services.encryption import encrypt_secret
from app.services.wechat_articles import (
    extract_publish_info,
    record_published_article,
    sync_article_comments,
)
from app.services.wechat_comments import LIST_URL


async def _account(db_session, meta=None):
    row = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="同步号",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active", meta=meta or {},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _article(db_session, account, **kwargs):
    row = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id,
        title=kwargs.get("title", "文章"), msg_data_id=kwargs.get("msg_data_id", "msg-1"),
        **{k: v for k, v in kwargs.items() if k not in {"title", "msg_data_id"}},
    )
    db_session.add(row)
    await db_session.commit()
    return row


def test_extract_publish_info_tolerates_shapes():
    assert extract_publish_info({
        "publish_id": "p1", "article_id": "a1",
        "article_detail": {"item": [{"article_url": "https://x/1"}]},
        "msg_data_id": "m1",
    }) == {
        "publish_id": "p1", "article_id": "a1", "msg_data_id": "m1",
        "article_url": "https://x/1",
    }
    assert extract_publish_info({"article_detail": {"msg_data_id": "m2"}})["msg_data_id"] == "m2"
    assert extract_publish_info({})["msg_data_id"] == ""


async def test_record_published_article_marks_unavailable_without_msg_data_id(db_session):
    account = await _account(db_session)
    article = await record_published_article(
        db_session, job=None, account=account, title="标题",
        result=PublishResult(external_id="p1", url="", raw={"publish_id": "p1"}),
    )
    assert article.comment_capability == "unavailable"
    assert article.publish_id == "p1"


@respx.mock
async def test_sync_article_comments_upserts_and_removes_stale(db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    db_session.add(WechatComment(
        tenant_id=DEFAULT_TENANT_ID, article_id=article.id,
        platform_comment_id="1", content="旧",
    ))
    await db_session.commit()
    respx.post(LIST_URL).mock(return_value=Response(200, json={
        "total": 1,
        "comment": [
            {"user_comment_id": 1, "content": "新", "comment_type": 1},
            {"user_comment_id": 2, "content": "新增"},
        ],
    }))
    resp = await sync_article_comments(db_session, article, account)
    assert resp["fetched"] == 2
    assert resp["removed"] == 0
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert {row.platform_comment_id for row in rows} == {"1", "2"}
    one = next(row for row in rows if row.platform_comment_id == "1")
    assert one.content == "新" and one.is_elected is True


@respx.mock
async def test_sync_marks_denied_unavailable(db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    result = await sync_article_comments(db_session, article, account)
    assert result["denied"] is True
    await db_session.refresh(article)
    await db_session.refresh(account)
    assert article.comment_capability == "unavailable"
    assert account.meta["comment_capability"] == "unavailable"


async def test_sync_without_msg_data_id_is_unsupported(db_session):
    account = await _account(db_session)
    article = await _article(db_session, account, msg_data_id=None)
    result = await sync_article_comments(db_session, article, account)
    assert result["unsupported"] is True
    await db_session.refresh(article)
    assert article.comment_capability == "unavailable"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_article_sync.py -q`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现文章服务**

```python
# backend/app/services/wechat_articles.py
"""公众号文章定位信息落库与留言同步编排。"""

import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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


def extract_publish_info(raw: dict) -> dict:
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


async def record_published_article(
    session: AsyncSession,
    *,
    job,
    account: PlatformAccount,
    title: str,
    result,
) -> WechatArticle:
    raw = result.raw if isinstance(result.raw, dict) else {}
    info = extract_publish_info({**raw, "publish_id": raw.get("publish_id") or result.external_id})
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
    row.article_url = info["article_url"][:1000]
    row.title = (title or "")[:300]
    row.published_at = datetime.now(UTC)
    row.comment_capability = "unknown" if info["msg_data_id"] else "unavailable"
    await session.commit()
    return row


def _mark_account_comment(session: AsyncSession, account: PlatformAccount, state: str) -> None:
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    meta["comment_capability"] = state
    account.meta = meta


async def sync_article_comments(
    session: AsyncSession,
    article: WechatArticle,
    account: PlatformAccount,
    *,
    now: datetime | None = None,
) -> dict:
    moment = now or datetime.now(UTC)
    result = {"fetched": 0, "denied": False, "unsupported": False, "removed": 0}
    if not article.msg_data_id:
        article.comment_capability = "unavailable"
        await session.commit()
        result["unsupported"] = True
        return result
    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    try:
        async with httpx.AsyncClient() as client:
            token = await comment_token(client, creds)
            data = await fetch_comments(
                client, token, article.msg_data_id, index=article.article_index
            )
    except WechatCommentError as exc:
        if exc.errcode in METRIC_DENIED_CODES:
            article.comment_capability = "unavailable"
            _mark_account_comment(session, account, "unavailable")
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
    if not data["truncated"]:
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


async def sync_recent_articles(
    session: AsyncSession,
    account: PlatformAccount,
    *,
    now: datetime | None = None,
    days: int = 30,
) -> dict:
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
                    WechatArticle.published_at >= cutoff,
                )
                .order_by(WechatArticle.published_at.desc(), WechatArticle.id.desc())
                .limit(50)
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
    return summary


async def link_manual_article(
    session: AsyncSession,
    *,
    account: PlatformAccount,
    title: str,
    article_url: str,
    msg_data_id: str | None,
) -> WechatArticle:
    row = (
        await session.execute(
            select(WechatArticle).where(
                WechatArticle.tenant_id == account.tenant_id,
                WechatArticle.account_id == account.id,
                WechatArticle.article_url == article_url,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = WechatArticle(
            tenant_id=account.tenant_id,
            account_id=account.id,
            article_url=article_url[:1000],
        )
        session.add(row)
    row.title = title[:300]
    row.msg_data_id = (msg_data_id or "").strip() or None
    row.comment_capability = "unknown" if row.msg_data_id else "unavailable"
    await session.commit()
    return row
```

- [ ] **Step 4: freepublish 适配器（TDD 先写测试）**

在 `backend/tests/test_wechat_draft.py` 追加：

```python
FREEPUBLISH_SUBMIT = "https://api.weixin.qq.com/cgi-bin/freepublish/submit"
FREEPUBLISH_GET = "https://api.weixin.qq.com/cgi-bin/freepublish/get"


@respx.mock
async def test_publish_freepublish_returns_publish_info(monkeypatch):
    from app.models.publish import PlatformAccount
    from app.publish.wechat import WeChatMPAdapter

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="发布号",
        credential_enc="x", status="active",
        meta={"thumb_media_id": "t", "publish_mode": "freepublish"},
    )
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.post(DRAFT_URL).mock(return_value=Response(200, json={"media_id": "M1"}))
    respx.post(FREEPUBLISH_SUBMIT).mock(
        return_value=Response(200, json={"publish_id": 1001})
    )
    respx.post(FREEPUBLISH_GET).mock(return_value=Response(200, json={
        "publish_id": "1001", "publish_status": 0, "article_id": "A1",
        "article_detail": {"count": 1, "item": [{"idx": 1, "article_url": "https://mp/1"}]},
        "msg_data_id": "MD1",
    }))
    from app.publish.base import PublishContent
    content = PublishContent(project_id=str(uuid.uuid4()), title="标题", body="# 正文", kind="article")
    result = await WeChatMPAdapter().publish(
        account=account, content=content, storage=_NoopStorage()
    )
    assert result.external_id == "1001"
    assert result.url == "https://mp/1"
    assert result.raw["msg_data_id"] == "MD1"

    # 默认 draft 模式不调用发布接口
    account.meta = {"thumb_media_id": "t"}
    respx.post(FREEPUBLISH_SUBMIT).mock(return_value=Response(500))
    result = await WeChatMPAdapter().publish(
        account=account, content=content, storage=_NoopStorage()
    )
    assert result.external_id == "M1"
```

（测试文件已有 `_NoopStorage`/`storage` helper 就复用；没有则加一个 `read_media` 返回空字节的最小实现。）

- [ ] **Step 5: 实现 freepublish**

`backend/app/publish/wechat.py` 追加常量与方法：

```python
FREEPUBLISH_SUBMIT_URL = "https://api.weixin.qq.com/cgi-bin/freepublish/submit"
FREEPUBLISH_GET_URL = "https://api.weixin.qq.com/cgi-bin/freepublish/get"
PUBLISH_POLL_ATTEMPTS = 5
PUBLISH_POLL_INTERVAL = 2.0
```

```python
    async def submit_publish(
        self, client: httpx.AsyncClient, token: str, media_id: str
    ) -> str:
        data = await self._post(
            client,
            FREEPUBLISH_SUBMIT_URL,
            params={"access_token": token},
            payload={"media_id": media_id},
        )
        errcode = data.get("errcode")
        if errcode:
            raise PublishError(
                f"公众号发布提交失败：{errcode} {data.get('errmsg', '')}"
            )
        publish_id = data.get("publish_id")
        if publish_id is None:
            raise PublishError("公众号发布提交失败：缺少 publish_id")
        return str(publish_id)

    async def wait_publish(
        self, client: httpx.AsyncClient, token: str, publish_id: str
    ) -> dict:
        last: dict = {}
        for _ in range(PUBLISH_POLL_ATTEMPTS):
            data = await self._post(
                client,
                FREEPUBLISH_GET_URL,
                params={"access_token": token},
                payload={"publish_id": publish_id},
            )
            errcode = data.get("errcode")
            if errcode:
                raise PublishError(
                    f"公众号发布状态查询失败：{errcode} {data.get('errmsg', '')}"
                )
            last = data
            status = int(data.get("publish_status") or 0)
            if status == 0:
                return data
            if status not in (1, 2):
                raise PublishError(
                    f"公众号发布失败（publish_status={status}），请到公众号后台核实"
                )
            await asyncio.sleep(PUBLISH_POLL_INTERVAL)
        raise PublishError("公众号发布状态确认超时，请到公众号后台核实")
```

`publish()` 末尾改为：

```python
        media_id = await self.create_draft(...)
        meta = self._article_meta(account)
        if meta.get("publish_mode") != "freepublish":
            return PublishResult(external_id=media_id)
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            token = await self._token(client, creds)
            publish_id = await self.submit_publish(client, token, media_id)
            detail = await self.wait_publish(client, token, publish_id)
        return PublishResult(
            external_id=publish_id,
            url=str(
                ((detail.get("article_detail") or {}).get("item") or [{}])[0].get(
                    "article_url", ""
                )
            ),
            raw={**detail, "publish_id": publish_id, "media_id": media_id},
        )
```

需要 `import asyncio`。

- [ ] **Step 6: execute_job 落库 hook**

`backend/app/services/publish.py` 在 `published = await apply_action(... "succeed" ...)` 之后、凭据回写之前插入：

```python
    if job.platform == "wechat" and str(
        (account.meta or {}).get("publish_mode") or ""
    ) == "freepublish":
        from app.services.wechat_articles import record_published_article
        from app.services.audit import record_best_effort

        try:
            article = await record_published_article(
                session,
                job=published,
                account=account,
                title=version.title,
                result=result,
            )
            await record_best_effort(
                session,
                tenant_id=tenant_id,
                action="wechat.article.record",
                actor=actor,
                resource_type="wechat_article",
                resource_id=str(article.id),
                detail={
                    "publish_id": article.publish_id or "",
                    "capability": article.comment_capability,
                },
                request=None,
            )
        except Exception:  # noqa: BLE001 - 发布已成功，落库失败不能改写结果
            logger.exception("公众号文章定位信息落库失败 job=%s", published.id)
            await session.rollback()
```

- [ ] **Step 7: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_article_sync.py tests/test_wechat_draft.py -q`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add backend/app/services/wechat_articles.py backend/app/publish/wechat.py backend/app/services/publish.py backend/tests/test_wechat_article_sync.py backend/tests/test_wechat_draft.py
git commit -m "feat(wechat): persist published articles and sync comments"
```

---

### Task 5: 文章/留言 API、留言同步 worker 与能力探测

**Files:**
- Create: `backend/app/api/wechat_comments.py`
- Modify: `backend/app/main.py`
- Modify: `backend/app/worker.py`
- Test: `backend/tests/test_wechat_comment_api.py`

**Interfaces:**
- Consumes: Task 3/4 服务；`editor_access` / `admin_access` / `viewer_access`；`record_best_effort`。
- Produces: 路由 `/api/wechat/articles`、`/api/wechat/comments/{id}/reply|elect|delete`、`/api/wechat/articles/{id}/comment-switch`、`/api/wechat/comment-test`；worker `sync_wechat_comments_job` 与 cron `wechat-comments`（每日 22:40）。

- [ ] **Step 1: 写失败测试**（重点：租户隔离、角色、审计、降级）

```python
# backend/tests/test_wechat_comment_api.py
import json
import uuid

import respx
from httpx import Response
from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.deps import get_current_user
from app.main import app
from app.models.audit import AuditLog
from app.models.publish import PlatformAccount
from app.models.user import User
from app.models.wechat import WechatArticle, WechatComment
from app.services.encryption import encrypt_secret
from app.services.wechat_comments import LIST_URL, REPLY_URL


async def _account(db_session, tenant=DEFAULT_TENANT_ID):
    row = PlatformAccount(
        tenant_id=tenant, platform="wechat", name=f"留言号-{tenant[:4]}",
        credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active", meta={},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _article(db_session, account, *, msg="msg-1", capability="available"):
    row = WechatArticle(
        tenant_id=account.tenant_id, account_id=account.id, title="文章",
        msg_data_id=msg, comment_capability=capability,
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _comment(db_session, article, comment_id="9"):
    row = WechatComment(
        tenant_id=article.tenant_id, article_id=article.id,
        platform_comment_id=comment_id, content="你好",
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def test_article_list_and_comment_list(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    await _comment(db_session, article)
    listed = await client.get("/api/wechat/articles")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["comment_count"] == 1
    comments = await client.get(f"/api/wechat/articles/{article.id}/comments")
    assert comments.status_code == 200
    assert comments.json()[0]["nickname"] == "读者"


async def test_article_cross_tenant_404(client, db_session):
    account = await _account(db_session, tenant=str(uuid.uuid4()))
    article = await _article(db_session, account)
    resp = await client.get(f"/api/wechat/articles/{article.id}/comments")
    assert resp.status_code == 404


@respx.mock
async def test_reply_resyncs_and_audits(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    respx.post(REPLY_URL).mock(return_value=Response(200, json={"errcode": 0}))
    respx.post(LIST_URL).mock(return_value=Response(200, json={
        "total": 1, "comment": [{"user_comment_id": 9, "content": "你好", "reply": {"content": "谢谢"}}],
    }))
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "谢谢"}
    )
    assert resp.status_code == 200
    assert resp.json()["reply_content"] == "谢谢"
    logs = (await db_session.execute(select(AuditLog))).scalars().all()
    log = next(item for item in logs if item.action == "wechat.comment.reply")
    assert log.detail == {"article_id": str(article.id), "comment_id": str(comment.id)}


async def test_reply_without_capability_409(client, db_session):
    account = await _account(db_session)
    article = await _article(db_session, account, msg=None, capability="unavailable")
    comment = await _comment(db_session, article)
    resp = await client.post(
        f"/api/wechat/comments/{comment.id}/reply", json={"content": "谢谢"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "wechat_comment_unsupported"


async def test_viewer_cannot_reply(client, db_session):
    viewer = User(
        id=uuid.uuid4(), tenant_id=DEFAULT_TENANT_ID, email="v@local",
        password_hash="x", display_name="V", role="viewer", is_active=True,
        must_change_password=False, is_platform_admin=False, token_version=0,
    )
    db_session.add(viewer)
    account = await _account(db_session)
    article = await _article(db_session, account)
    comment = await _comment(db_session, article)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.post(
            f"/api/wechat/comments/{comment.id}/reply", json={"content": "x"}
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_comment_api.py -q`
Expected: FAIL（路由 404）

- [ ] **Step 3: 实现 API**

```python
# backend/app/api/wechat_comments.py
"""公众号文章与留言 API：列表、同步、回复、精选、删除、开关与能力探测。"""

import uuid
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.publish import PlatformAccount
from app.models.user import User
from app.models.wechat import WechatArticle, WechatComment
from app.permissions import admin_access, editor_access, viewer_access
from app.publish.credentials import load_credential
from app.services.audit import record_best_effort
from app.services.wechat_articles import (
    link_manual_article,
    sync_article_comments,
    sync_recent_articles,
)
from app.services.wechat_comments import (
    LIST_URL,
    WechatCommentError,
    comment_action,
    comment_token,
    map_comment_error,
    probe_comment_capability,
)

router = APIRouter(prefix="/wechat", tags=["wechat-comments"])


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
    session: AsyncSession,
    article: WechatArticle,
    account: PlatformAccount,
    action: str,
    *,
    user_comment_id: str | None = None,
    content: str | None = None,
) -> None:
    if not article.msg_data_id:
        raise AppError(
            "wechat_comment_unsupported",
            "该文章缺少留言定位信息，请先同步文章或手动关联",
            409,
        )
    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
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
    rows = (
        await session.execute(
            select(WechatArticle, func.coalesce(counts.c.total, 0))
            .outerjoin(counts, counts.c.article_id == WechatArticle.id)
            .where(WechatArticle.tenant_id == user.tenant_id)
            .order_by(
                WechatArticle.published_at.desc().nulls_last(),
                WechatArticle.created_at.desc(),
            )
            .limit(100)
        )
    ).all()
    return ArticleList(
        items=[
            ArticleOut(
                id=str(article.id),
                account_id=str(article.account_id),
                job_id=str(article.job_id) if article.job_id else None,
                title=article.title,
                article_url=article.article_url,
                publish_id=article.publish_id,
                article_id=article.article_id,
                msg_data_id=article.msg_data_id,
                published_at=article.published_at,
                comment_capability=article.comment_capability,
                synced_at=article.synced_at,
                comment_count=int(total),
            )
            for article, total in rows
        ]
    )


@router.post("/articles/sync", response_model=SyncOut)
async def sync_articles(
    payload: SyncIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> SyncOut:
    if payload.article_url:
        if not payload.account_id or not payload.title:
            raise AppError(
                "validation_error", "手动关联需要 account_id 与 title", 422
            )
        account = (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.id == payload.account_id,
                    PlatformAccount.tenant_id == user.tenant_id,
                    PlatformAccount.platform == "wechat",
                )
            )
        ).scalar_one_or_none()
        if account is None:
            raise AppError("account_not_found", "公众号账号不存在", 404)
        article = await link_manual_article(
            session,
            account=account,
            title=payload.title,
            article_url=payload.article_url,
            msg_data_id=payload.msg_data_id,
        )
        articles = [article]
    elif payload.article_id:
        article = await _owned_article(session, payload.article_id, user.tenant_id)
        account = await _account_for(session, article, user.tenant_id)
        articles = [article]
    elif payload.job_id:
        article = (
            await session.execute(
                select(WechatArticle).where(
                    WechatArticle.job_id == payload.job_id,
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
        account = await _account_for(session, article, user.tenant_id)
        articles = [article]
    else:
        accounts = (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.tenant_id == user.tenant_id,
                    PlatformAccount.platform == "wechat",
                    PlatformAccount.status == "active",
                )
            )
        ).scalars().all()
        summary = {"articles": 0, "comments": 0, "denied": False, "unsupported": 0}
        for account in accounts:
            result = await sync_recent_articles(session, account)
            for key in summary:
                if key == "unsupported":
                    summary[key] += result[key]
                elif key == "denied":
                    summary[key] = summary[key] or result[key]
                else:
                    summary[key] += result[key]
        await record_best_effort(
            session,
            tenant_id=user.tenant_id,
            action="wechat.article.sync",
            actor=user,
            resource_type="wechat_article",
            resource_id="all",
            detail={"mode": "all", **summary},
            request=request,
        )
        return SyncOut(**summary)

    summary = {"articles": 0, "comments": 0, "denied": False, "unsupported": 0}
    for article in articles:
        try:
            result = await sync_article_comments(session, article, account)
        except WechatCommentError as exc:
            raise map_comment_error(exc) from None
        summary["articles"] += 1
        summary["comments"] += result["fetched"]
        summary["denied"] = summary["denied"] or result["denied"]
        summary["unsupported"] += 1 if result["unsupported"] else 0
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="wechat.article.sync",
        actor=user,
        resource_type="wechat_article",
        resource_id=str(articles[0].id),
        detail={
            "mode": "manual" if payload.article_url else "single",
            **summary,
        },
        request=request,
    )
    return SyncOut(**summary)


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


async def _resync(session, article, account) -> None:
    try:
        await sync_article_comments(session, article, account)
    except WechatCommentError:
        await session.rollback()


@router.post("/comments/{comment_id}/reply", response_model=CommentOut)
async def reply_comment(
    comment_id: uuid.UUID,
    payload: ReplyIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CommentOut:
    row = await _owned_comment(session, comment_id, user.tenant_id)
    article = await _owned_article(session, row.article_id, user.tenant_id)
    account = await _account_for(session, article, user.tenant_id)
    await _run_comment_action(
        session, article, account, "reply",
        user_comment_id=row.platform_comment_id, content=payload.content,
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
    row = await _owned_comment(session, comment_id, user.tenant_id)
    article = await _owned_article(session, row.article_id, user.tenant_id)
    account = await _account_for(session, article, user.tenant_id)
    action = "elect" if payload.elected else "unelect"
    await _run_comment_action(
        session, article, account, action,
        user_comment_id=row.platform_comment_id,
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
    row = await _owned_comment(session, comment_id, user.tenant_id)
    article = await _owned_article(session, row.article_id, user.tenant_id)
    account = await _account_for(session, article, user.tenant_id)
    await _run_comment_action(
        session, article, account, "delete",
        user_comment_id=row.platform_comment_id,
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
    await _run_comment_action(session, article, account, action)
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
            select(func.count()).select_from(WechatComment).where(
                WechatComment.article_id == article.id
            )
        )
    ).scalar_one()
    return ArticleOut(
        id=str(article.id), account_id=str(article.account_id),
        job_id=str(article.job_id) if article.job_id else None,
        title=article.title, article_url=article.article_url,
        publish_id=article.publish_id, article_id=article.article_id,
        msg_data_id=article.msg_data_id, published_at=article.published_at,
        comment_capability=article.comment_capability,
        synced_at=article.synced_at, comment_count=int(total),
    )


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
    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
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
```

- [ ] **Step 4: 注册路由与 worker cron**

`backend/app/main.py`：`from app.api import (..., wechat_comments, ...)` 并 `app.include_router(wechat_comments.router, prefix="/api")`（放在 wechat_themes 旁）。

`backend/app/worker.py` 追加：

```python
async def sync_wechat_comments_job(
    _ctx: dict | None = None,
    *,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] = SessionLocal,
    now: datetime | None = None,
) -> dict | None:
    """每日同步近 30 天公众号文章留言；单账号失败只记录，不影响其他账号。"""
    moment = now or datetime.now(UTC)
    summary: dict[str, dict] = {}
    async with session_factory() as session:
        accounts = (
            await session.execute(
                select(PlatformAccount).where(
                    PlatformAccount.platform == "wechat",
                    PlatformAccount.status == "active",
                )
            )
        ).scalars().all()
    for account in accounts:
        async with session_factory() as session:
            tenant = await session.get(Tenant, account.tenant_id)
            if tenant is None or tenant.status != "active":
                continue
            try:
                result = await sync_recent_articles(session, account, now=moment)
            except Exception:
                logger.exception("公众号留言同步失败 account=%s", account.id)
                await session.rollback()
                continue
            summary[str(account.id)] = result
    return summary or None
```

`WorkerSettings.cron_jobs` 追加 `cron(sync_wechat_comments_job, hour=22, minute=40, job_id="wechat-comments")`；导入了 `sync_recent_articles`。

- [ ] **Step 5: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_comment_api.py -q`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/api/wechat_comments.py backend/app/main.py backend/app/worker.py backend/tests/test_wechat_comment_api.py
git commit -m "feat(wechat): add comment management API and daily sync"
```

---

### Task 6: 指标 worker 持久化失败、通知中心与分析页手动刷新

**Files:**
- Modify: `backend/app/worker.py`
- Modify: `backend/app/services/notifications.py`
- Modify: `backend/app/api/analytics.py`
- Test: `backend/tests/test_wechat_metrics.py`、`backend/tests/test_notifications.py`

**Interfaces:**
- Consumes: Task 2 `map_wechat_error`；`report_failure`。
- Produces: 账号 meta `metrics_last_error = {code, at}`；`POST /api/analytics/refresh`；通知项 `source="wechat"`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_metrics.py（追加）
@respx.mock
async def test_analytics_refresh_reports_error_codes(client, db_session):
    account = await _wechat_account(db_session)
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 40164, "errmsg": "ip"})
    )
    all_resp = await client.post("/api/analytics/refresh", json={})
    assert all_resp.status_code == 200
    assert all_resp.json()[0]["ok"] is False
    assert all_resp.json()[0]["error_code"] == "wechat_ip_not_allowed"
    one = await client.post(
        "/api/analytics/refresh", json={"account_id": str(account.id)}
    )
    assert one.status_code == 409
    assert one.json()["code"] == "wechat_ip_not_allowed"


async def test_refresh_requires_admin(client, db_session):
    viewer = User(
        id=uuid.uuid4(), tenant_id=DEFAULT_TENANT_ID, email="v-refresh@local",
        password_hash="x", display_name="V", role="viewer", is_active=True,
        must_change_password=False, is_platform_admin=False, token_version=0,
    )
    db_session.add(viewer)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.post("/api/analytics/refresh", json={})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 403
```

```python
# backend/tests/test_notifications.py（追加）
async def test_metrics_failure_item(db_session):
    from app.models.publish import PlatformAccount
    from app.services.notifications import collect_notifications

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="失败号",
        credential_enc="x", status="active",
        meta={"metrics_last_error": {
            "code": "wechat_ip_not_allowed",
            "at": datetime.now(UTC).isoformat(),
        }},
    )
    db_session.add(account)
    await db_session.commit()
    items = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    item = next(i for i in items if i["source"] == "wechat")
    assert item["severity"] == "error"
    assert "白名单" in item["detail"]
    assert item["href"] == "/analytics"
```

（`collect_notifications` 的实际函数名以文件为准；若为 `build_notifications` 则沿用。）

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q -k refresh`
Expected: FAIL（404）

- [ ] **Step 3: worker 持久化 + 告警**

```python
# backend/app/worker.py（refresh_metrics_job 内）
            try:
                result = await refresh_account_metrics(session, account, now=moment)
            except WechatMetricsError as exc:
                mapped = map_wechat_error(exc)
                await _record_metrics_error(session, account, mapped.code, moment)
                await report_failure(
                    kind="wechat_metrics",
                    resource_id=str(account.id),
                    tenant_id=account.tenant_id,
                    error_code=mapped.code,
                )
                summary[str(account.id)] = {"ok": False, "error_code": mapped.code}
                continue
            except Exception:
                logger.exception("公众号数据回收失败 account=%s", account.id)
                await session.rollback()
                continue
            await _clear_metrics_error(session, account)
            summary[str(account.id)] = result
```

```python
async def _record_metrics_error(session, account, code: str, moment: datetime) -> None:
    row = await session.merge(account)
    meta = dict(row.meta) if isinstance(row.meta, dict) else {}
    meta["metrics_last_error"] = {"code": code, "at": moment.isoformat()}
    row.meta = meta
    await session.commit()


async def _clear_metrics_error(session, account) -> None:
    row = await session.merge(account)
    meta = dict(row.meta) if isinstance(row.meta, dict) else {}
    if meta.pop("metrics_last_error", None) is not None:
        row.meta = meta
        await session.commit()
```

导入 `WechatMetricsError, map_wechat_error`（`report_failure` 已导入）。注意：`refresh_account_metrics` 内部已 commit，随后 merge 新会话对象安全。

- [ ] **Step 4: 通知中心**

`backend/app/services/notifications.py` 追加：

```python
WECHAT_ERROR_LABELS = {
    "wechat_metrics_denied": "接口权限不足",
    "wechat_ip_not_allowed": "IP 白名单未放行",
    "wechat_rate_limited": "调用频率受限",
    "wechat_metrics_failed": "接口调用失败",
}


async def _wechat_metrics_items(session: AsyncSession, tenant_id: str) -> list[dict]:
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
```

并把 `_wechat_metrics_items` 加入汇总函数返回列表（与 `_failure_items` 并列，注意排序与截断沿用现有逻辑）。

- [ ] **Step 5: 分析页手动刷新端点**

`backend/app/api/analytics.py` 追加：

```python
class RefreshIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: uuid.UUID | None = None


class RefreshResult(BaseModel):
    account_id: str
    ok: bool
    fetched: int = 0
    matched: int = 0
    unmatched: int = 0
    denied: bool = False
    error_code: str | None = None


@router.post("/refresh", response_model=list[RefreshResult])
async def refresh_metrics(
    payload: RefreshIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[RefreshResult]:
    from app.models.publish import PlatformAccount
    from app.services.wechat_metrics import (
        WechatMetricsError,
        map_wechat_error,
        refresh_account_metrics,
    )

    query = select(PlatformAccount).where(
        PlatformAccount.tenant_id == user.tenant_id,
        PlatformAccount.platform == "wechat",
        PlatformAccount.status == "active",
    )
    if payload.account_id is not None:
        query = query.where(PlatformAccount.id == payload.account_id)
    accounts = (await session.execute(query)).scalars().all()
    if payload.account_id is not None and not accounts:
        raise AppError("account_not_found", "公众号账号不存在", 404)
    results: list[RefreshResult] = []
    now = datetime.now(UTC)
    for account in accounts:
        try:
            data = await refresh_account_metrics(session, account, now=now)
        except WechatMetricsError as exc:
            mapped = map_wechat_error(exc)
            if payload.account_id is not None:
                raise mapped from None
            await session.rollback()
            results.append(
                RefreshResult(
                    account_id=str(account.id), ok=False, error_code=mapped.code
                )
            )
            continue
        except Exception:
            await session.rollback()
            results.append(
                RefreshResult(
                    account_id=str(account.id), ok=False,
                    error_code="wechat_metrics_failed",
                )
            )
            continue
        results.append(
            RefreshResult(
                account_id=str(account.id),
                ok=True,
                fetched=data["fetched"],
                matched=data["matched"],
                unmatched=data["unmatched"],
                denied=data["denied"],
            )
        )
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.refresh",
        actor=user,
        resource_type="analytics",
        resource_id=str(payload.account_id or "all"),
        detail={"accounts": len(results)},
        request=request,
    )
    return results
```

需要导入 `admin_access`、`datetime.now` 已存在 `datetime` 导入。

- [ ] **Step 6: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py tests/test_notifications.py -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add backend/app/worker.py backend/app/services/notifications.py backend/app/api/analytics.py backend/tests/test_wechat_metrics.py backend/tests/test_notifications.py
git commit -m "feat(metrics): persist failures, notify, and add manual refresh"
```

---

### Task 7: 主题 token 扩展、后端清洗与组件

**Files:**
- Modify: `backend/app/services/wechat_themes.py`
- Modify: `backend/app/services/wechat_render.py`
- Modify: `backend/app/api/publish.py`（二维码上传注入）
- Test: `backend/tests/test_wechat_themes.py`、`backend/tests/test_wechat_draft.py`

**Interfaces:**
- Produces: `THEME_TOKEN_KEYS` 扩展 13 键；`render_wechat_html(markdown_text, tokens, *, qr_url="")`。
- Produces: `sanitize_wechat_html(html) -> str`（后端白名单清洗）。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_wechat_themes.py（改/增）
def test_section_padding_accepts_spacing_and_empty():
    from app.services.wechat_themes import validate_theme_tokens
    validate_theme_tokens({"sectionPadding": ""})
    validate_theme_tokens({"sectionPadding": "1em 2em"})
    validate_theme_tokens({"sectionPadding": "12px 16px 12px 16px"})


def test_theme_extended_tokens():
    from app.services.wechat_themes import validate_theme_tokens
    validate_theme_tokens({
        "paragraphSpacing": "20px",
        "firstLineIndent": "2em",
        "blockquoteStyle": "card",
        "dividerStyle": "dashed",
        "imageShadow": "soft",
        "captionFontSize": "13px",
        "captionColor": "#64748b",
        "followGuide": "on",
        "followGuideText": "新媒体研究所",
        "showQr": "on",
        "showRelatedPosts": "on",
        "relatedPostsTitle": "往期推荐",
    })


def test_theme_extended_tokens_reject_bad_values():
    from app.errors import AppError
    from app.services.wechat_themes import validate_theme_tokens
    import pytest

    for tokens in (
        {"blockquoteStyle": "url(x)"},
        {"dividerStyle": "dotted"},
        {"followGuide": "yes"},
        {"followGuideText": "<script>"},
        {"captionColor": "red"},
    ):
        with pytest.raises(AppError) as exc:
            validate_theme_tokens(tokens)
        assert exc.value.code == "invalid_theme_tokens"
```

原「危险 token」用例里的 `sectionPadding: "1em 2em"` 改为 `sectionPadding: "javascript:alert(1)"`。

```python
# backend/tests/test_wechat_draft.py（追加）
def test_render_sanitizes_raw_html_and_components():
    from app.services.wechat_render import render_wechat_html

    html = render_wechat_html(
        "<script>alert(1)</script>\n\n<img src=\"javascript:alert(1)\">\n\n正文",
        {},
    )
    assert "<script" not in html
    assert "javascript:" not in html
    assert "正文" in html


def test_render_components_with_qr():
    from app.services.wechat_render import render_wechat_html

    html = render_wechat_html(
        "正文",
        {
            "followGuide": "on",
            "followGuideText": "新媒体研究所",
            "showQr": "on",
            "showRelatedPosts": "on",
            "relatedPostsTitle": "往期推荐",
        },
        qr_url="https://mmbiz.qpic.cn/qr.png",
    )
    assert "新媒体研究所" in html
    assert "https://mmbiz.qpic.cn/qr.png" in html
    assert "往期推荐" in html


def test_render_default_output_unchanged():
    from app.services.wechat_render import render_wechat_html

    html = render_wechat_html("# 标题\n\n正文", {})
    assert "text-indent" not in html
    assert "box-shadow" not in html
    assert "扫码关注" not in html
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py tests/test_wechat_draft.py -q`
Expected: FAIL

- [ ] **Step 3: 扩展校验**

`backend/app/services/wechat_themes.py`：

```python
THEME_TOKEN_KEYS = (
    "fontSize", "lineHeight", "color", "headingColor", "blockquoteBg",
    "codeBg", "imageRadius", "sectionPadding",
    "paragraphSpacing", "firstLineIndent", "blockquoteStyle", "dividerStyle",
    "imageShadow", "captionFontSize", "captionColor",
    "followGuide", "followGuideText", "showQr",
    "showRelatedPosts", "relatedPostsTitle",
)

_SPACING_RE = re.compile(r"^(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em))$")
_PADDING_RE = re.compile(
    r"^(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em|%))"
    r"(?:\s+(?:0|[0-9]+(?:\.[0-9]+)?(?:px|em|%))){0,3}$"
)
_INDENT_RE = re.compile(r"^(?:0|[0-9]+(?:\.[0-9]+)?em)$")
_BLOCKQUOTE_STYLE_RE = re.compile(r"^(?:bar|card)$")
_DIVIDER_STYLE_RE = re.compile(r"^(?:line|dashed|none)$")
_SHADOW_RE = re.compile(r"^(?:none|soft)$")
_TOGGLE_RE = re.compile(r"^(?:off|on)$")
_TEXT_KEYS = {"followGuideText", "relatedPostsTitle"}
```

`_RULES` 追加对应键；`_is_colorish` 加入 `captionColor`。校验循环里：

```python
        if key in _TEXT_KEYS:
            if len(value) > 40 or any(mark in value for mark in ("<", ">", "{", "}")):
                raise AppError(
                    "invalid_theme_tokens", f"token {key} 只能是不含标记的纯文本", 422
                )
            continue
        if key == "sectionPadding" and value == "":
            continue
```

- [ ] **Step 4: 扩展渲染与清洗**

`backend/app/services/wechat_render.py`：

```python
DEFAULT_TOKENS = {
    ... 既有 8 键 ...,
    "paragraphSpacing": "16px",
    "firstLineIndent": "0",
    "blockquoteStyle": "bar",
    "dividerStyle": "line",
    "imageShadow": "none",
    "captionFontSize": "",
    "captionColor": "",
    "followGuide": "off",
    "followGuideText": "",
    "showQr": "off",
    "showRelatedPosts": "off",
    "relatedPostsTitle": "往期推荐",
}
```

清洗函数（与前端 `sanitizeWechatHtml` 同等口径）：

```python
_ALLOWED_TAGS = {
    "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
    "strong", "em", "del", "a", "img", "hr", "br",
}
_DANGEROUS_BLOCKS = ("script", "style", "iframe", "object", "embed", "svg", "math")
_ATTRS = {"a": ("href", "title"), "img": ("src", "alt", "title")}
_SAFE_URL = re.compile(r"^(?:https?:|mailto:|nm-asset:|\/|#)", re.I)
_ATTR_RE = re.compile(r'([a-zA-Z-]+)\s*=\s*"([^"]*)"')


def _safe_url(value: str) -> bool:
    return _SAFE_URL.match(value.replace("\x00", "").strip()) is not None


def sanitize_wechat_html(html: str) -> str:
    output = html.replace("\x00", "")
    output = re.sub(r"<!--[\s\S]*?-->", "", output)
    for name in _DANGEROUS_BLOCKS:
        output = re.sub(
            rf"<{name}(?:\s[^>]*)?>[\s\S]*?</{name}\s*>", "", output, flags=re.I
        )
    def _tag(match: re.Match) -> str:
        raw = match.group(0)
        parsed = re.match(r"^<\s*(/?)\s*([a-zA-Z0-9]+)([^>]*)>$", raw)
        if not parsed:
            return ""
        closing, name, attrs = parsed.groups()
        name = name.lower()
        if name not in _ALLOWED_TAGS:
            return ""
        if closing:
            return f"</{name}>"
        allowed = _ATTRS.get(name, ())
        kept = ""
        seen = set()
        for attr_match in _ATTR_RE.finditer(attrs):
            attr, value = attr_match.group(1).lower(), attr_match.group(2)
            if attr not in allowed or attr in seen:
                continue
            if attr in {"href", "src"} and not _safe_url(value):
                continue
            seen.add(attr)
            kept += f' {attr}="{value}"'
        return f"<{name}{kept}>"
    return re.sub(r"<[^>]*>", _tag, output)
```

渲染函数改为：

```python
def render_wechat_html(markdown_text: str, tokens: dict, *, qr_url: str = "") -> str:
    merged = {**DEFAULT_TOKENS, **(tokens or {})}
    body = markdown.markdown(markdown_text or "", extensions=["extra", "sane_lists"])
    body = sanitize_wechat_html(body)
    indent = merged["firstLineIndent"]
    indent_style = f"text-indent:{indent};" if indent not in ("", "0") else ""
    blockquote = (
        f"margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;"
        f"background:{merged['blockquoteBg']};color:#475569;"
        if merged["blockquoteStyle"] == "bar"
        else f"margin:0 0 16px;padding:14px 16px;border-radius:8px;"
        f"background:{merged['blockquoteBg']};color:#475569;"
    )
    divider = {
        "line": "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
        "dashed": "border:none;border-top:1px dashed #cbd5e1;margin:24px 0;",
        "none": "border:none;margin:24px 0;",
    }[merged["dividerStyle"]]
    shadow = (
        "box-shadow:0 4px 14px rgba(15,23,42,0.12);"
        if merged["imageShadow"] == "soft" else ""
    )
    caption = (
        f"font-size:{merged['captionFontSize']};color:{merged['captionColor']};"
        if merged["captionFontSize"] and merged["captionColor"] else ""
    )
    styles = {
        ...h1/h2/h3 不变...,
        "p": f"margin:0 0 {merged['paragraphSpacing']};font-size:{merged['fontSize']};"
             f"line-height:{merged['lineHeight']};color:{merged['color']};{indent_style}",
        ...ul/ol/li/pre/code/a 不变...,
        "blockquote": blockquote,
        "img": f"display:block;max-width:100%;height:auto;margin:16px auto;"
               f"border-radius:{merged['imageRadius']};{shadow}",
        "hr": divider,
    }
    pattern = re.compile(r"<(h[123]|p|ul|ol|li|blockquote|pre|code|a|img|hr)(\s[^>]*)?>")
    styled = pattern.sub(lambda m: f'<{m.group(1)}{m.group(2) or ""} style="{styles[m.group(1)]}">', body)
    if caption:
        styled = re.sub(r"<em(\s[^>]*)?>", lambda m: f'<em{m.group(1) or ""} style="{caption}">', styled)
    components = _components(merged, qr_url)
    padding = f"padding:{merged['sectionPadding']};" if merged["sectionPadding"] else ""
    root = f'<section style="font-size:{merged["fontSize"]};line-height:{merged["lineHeight"]};color:{merged["color"]};{padding}word-break:break-word;">'
    return f"{root}{components}{styled}{_tail_components(merged, qr_url)}</section>"
```

`_components`（顶部关注引导）与 `_tail_components`（二维码 + 往期推荐）按裁决 6 生成受控 `<section>`，文本 `html.escape`，二维码 URL 仅接受 `http(s)`。默认全 off 时返回空串，保持既有输出逐字节不变（`text-indent`/`box-shadow`/caption 也只在非默认时注入）。

- [ ] **Step 5: 一键草稿传二维码**

`backend/app/api/publish.py` 的 `create_wechat_draft`：在 `html = render_wechat_html(version.body, tokens)` 之前解析二维码：

```python
    qr_url = ""
    if tokens.get("showQr") == "on":
        from app.models.asset import BrandKit
        from app.services.wechat_media import upload_image

        kit = (
            await session.execute(
                select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
            )
        ).scalar_one_or_none()
        if kit is not None and kit.qr_asset_id is not None:
            qr_asset = (
                await session.execute(
                    select(Asset).where(
                        Asset.id == kit.qr_asset_id,
                        Asset.tenant_id == user.tenant_id,
                        Asset.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if qr_asset is not None:
                try:
                    qr_bytes = storage.read_asset(user.tenant_id, qr_asset.storage_key)
                    async with httpx.AsyncClient() as qr_client:
                        qr_token = await stable_access_token(
                            qr_client, load_credential(account, ("app_id", "app_secret"), label="公众号")
                        )
                        qr_url = (await upload_image(
                            qr_client, qr_token, filename="qr.png", data=qr_bytes
                        ))["url"]
                except Exception:  # noqa: BLE001 - 装饰失败不阻塞草稿
                    qr_url = ""
    html = render_wechat_html(version.body, tokens, qr_url=qr_url)
```

（当前函数在取 account 之前渲染 html；需把 html 渲染整体移到 account 获取之后。保持 token 失败映射不变。）

- [ ] **Step 6: 运行测试**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py tests/test_wechat_draft.py -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add backend/app/services/wechat_themes.py backend/app/services/wechat_render.py backend/app/api/publish.py backend/tests/test_wechat_themes.py backend/tests/test_wechat_draft.py
git commit -m "feat(themes): extend tokens, sanitize backend HTML, render components"
```

---

### Task 8: 前端主题/留言纯函数与类型

**Files:**
- Modify: `web/src/wechatThemes.ts`
- Modify: `web/src/wechat.ts`
- Create: `web/src/wechatComments.ts`
- Test: `web/src/__tests__/wechatThemeTokens.test.ts`
- Test: `web/src/__tests__/wechatComments.test.ts`

**Interfaces:**
- Produces: `WechatThemeTokens` 扩展、`DEFAULTS` 扩展；`markdownToWechat(markdown, theme?, options?: {qrUrl?: string})`；`wechatComments.ts` 的 `ArticleRow`/`CommentRow` 类型与 `commentStatusLabel` / `capabilityHint` / `wechatErrorText`。

- [ ] **Step 1: 写失败测试**

```ts
// web/src/__tests__/wechatThemeTokens.test.ts
import { describe, expect, it } from "vitest";
import { DEFAULTS, resolveTokens } from "../wechatThemes";
import { markdownToWechat } from "../wechat";

describe("theme token extensions", () => {
  it("keeps defaults off and output unchanged", () => {
    expect(DEFAULTS.followGuide).toBe("off");
    expect(DEFAULTS.showQr).toBe("off");
    expect(DEFAULTS.showRelatedPosts).toBe("off");
    const html = markdownToWechat("正文");
    expect(html).not.toContain("text-indent");
    expect(html).not.toContain("box-shadow");
  });

  it("resolves new tokens with fallback", () => {
    const tokens = resolveTokens({ paragraphSpacing: "24px", dividerStyle: "dashed" });
    expect(tokens.paragraphSpacing).toBe("24px");
    expect(tokens.dividerStyle).toBe("dashed");
    expect(tokens.followGuide).toBe("off");
  });

  it("renders components and escaped guide text", () => {
    const html = markdownToWechat("正文", {
      followGuide: "on",
      followGuideText: "<b>号</b>",
      showQr: "on",
      showRelatedPosts: "on",
    }, { qrUrl: "https://mmbiz.qpic.cn/qr.png" });
    expect(html).toContain("&lt;b&gt;号&lt;/b&gt;");
    expect(html).toContain("https://mmbiz.qpic.cn/qr.png");
    expect(html).toContain("往期推荐");
  });
});
```

```ts
// web/src/__tests__/wechatComments.test.ts
import { describe, expect, it } from "vitest";
import {
  capabilityHint,
  commentStatusLabel,
  wechatErrorText,
} from "../wechatComments";
import { ApiError } from "../client";

describe("wechat comments helpers", () => {
  it("labels capability states", () => {
    expect(capabilityHint("unavailable")).toContain("不可用");
    expect(capabilityHint("unknown")).toContain("尚未确认");
    expect(capabilityHint("available")).toContain("已开通");
  });

  it("labels elected comments", () => {
    expect(commentStatusLabel(true)).toBe("精选");
    expect(commentStatusLabel(false)).toBe("普通");
  });

  it("maps error codes to actionable copy", () => {
    expect(
      wechatErrorText(new ApiError(409, "wechat_ip_not_allowed", "x")),
    ).toContain("白名单");
    expect(
      wechatErrorText(new ApiError(429, "wechat_rate_limited", "x")),
    ).toContain("稍后");
    expect(
      wechatErrorText(new ApiError(409, "wechat_comment_unsupported", "x")),
    ).toContain("留言");
    expect(wechatErrorText(new Error("其他"))).toBe("其他");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd web && npm test -- --run src/__tests__/wechatThemeTokens.test.ts src/__tests__/wechatComments.test.ts`
Expected: FAIL

- [ ] **Step 3: 实现 `wechatThemes.ts` 扩展**

```ts
export interface WechatThemeTokens {
  ...既有 8 字段...;
  paragraphSpacing: string;
  firstLineIndent: string;
  blockquoteStyle: "bar" | "card";
  dividerStyle: "line" | "dashed" | "none";
  imageShadow: "none" | "soft";
  captionFontSize: string;
  captionColor: string;
  followGuide: "off" | "on";
  followGuideText: string;
  showQr: "off" | "on";
  showRelatedPosts: "off" | "on";
  relatedPostsTitle: string;
}

export const DEFAULTS: WechatThemeTokens = {
  ...既有...,
  paragraphSpacing: "16px",
  firstLineIndent: "0",
  blockquoteStyle: "bar",
  dividerStyle: "line",
  imageShadow: "none",
  captionFontSize: "",
  captionColor: "",
  followGuide: "off",
  followGuideText: "",
  showQr: "off",
  showRelatedPosts: "off",
  relatedPostsTitle: "往期推荐",
};
```

`PartialThemeTokens` 自动跟随；`BUILTIN_THEMES` 不改（旧主题仍只用旧键，`resolveTokens` 补默认）。

- [ ] **Step 4: 实现 `wechat.ts` 渲染扩展**

- `buildStyles` 的 `p` 用 `theme.paragraphSpacing`，非 `0` 时追加 `text-indent`；
- `blockquote`/`hr`/`img` 按 token 分支；
- caption 非空时对 `<em>` 注入；
- `markdownToWechat(markdown, theme?, options?: { qrUrl?: string })`：清洗→注入样式→组件（关注引导在前、二维码/往期推荐在后）；文本用 `escapeHtml`，组件 section 只在此函数内生成。

- [ ] **Step 5: 实现 `wechatComments.ts`**

```ts
import { ApiError } from "./client";

export interface WechatArticleRow {
  id: string;
  account_id: string;
  job_id: string | null;
  title: string;
  article_url: string;
  publish_id: string | null;
  article_id: string | null;
  msg_data_id: string | null;
  published_at: string | null;
  comment_capability: string;
  synced_at: string | null;
  comment_count: number;
}

export interface WechatArticleList {
  items: WechatArticleRow[];
}

export interface WechatCommentRow {
  id: string;
  article_id: string;
  nickname: string;
  content: string;
  platform_created_at: string | null;
  is_elected: boolean;
  reply_content: string;
  reply_at: string | null;
}

export function capabilityHint(capability: string): string {
  if (capability === "available") return "留言能力已开通";
  if (capability === "unavailable") {
    return "留言能力不可用：缺少定位信息或账号无留言权限，请发布后同步或手动关联文章";
  }
  return "留言能力尚未确认，请先同步文章";
}

export function commentStatusLabel(elected: boolean): string {
  return elected ? "精选" : "普通";
}

const ERROR_COPY: Record<string, string> = {
  wechat_comment_unsupported:
    "该文章暂不支持留言操作：缺少定位信息或账号无留言权限，请同步文章或检查公众号后台留言设置",
  wechat_ip_not_allowed:
    "公众号 IP 白名单未放行，请将服务器出口 IP 加入公众号后台白名单后重试",
  wechat_rate_limited: "公众号接口调用频率受限，请稍后重试",
  wechat_metrics_denied: "公众号接口权限不足，请在公众号后台确认接口权限",
  wechat_metrics_failed: "公众号接口调用失败，请稍后重试",
  wechat_comment_failed: "公众号留言接口调用失败，请稍后重试",
  wechat_comment_no_article:
    "还没有可定位的公众号文章，请先发布或手动关联文章后再检测留言能力",
};

export function wechatErrorText(err: unknown): string {
  if (err instanceof ApiError && ERROR_COPY[err.code]) return ERROR_COPY[err.code];
  return err instanceof Error && err.message ? err.message : "请求失败";
}
```

- [ ] **Step 6: 运行测试**

Run: `cd web && npm test -- --run src/__tests__/wechatThemeTokens.test.ts src/__tests__/wechatComments.test.ts src/__tests__/wechat.test.ts`
Expected: PASS（含既有逐字节断言）

- [ ] **Step 7: 提交**

```bash
git add web/src/wechatThemes.ts web/src/wechat.ts web/src/wechatComments.ts web/src/__tests__/wechatThemeTokens.test.ts web/src/__tests__/wechatComments.test.ts
git commit -m "feat(web): extend wechat theme tokens and comment view model"
```

---

### Task 9: 前端留言管理页与导航

**Files:**
- Create: `web/src/pages/WechatComments.tsx`
- Modify: `web/src/auth.ts`、`web/src/components/NavIcon.tsx`、`web/src/App.tsx`
- Test: `web/src/__tests__/auth.test.ts`（导航可见性）

**Interfaces:**
- Consumes: `ArticleList`/`ArticleRow`/`CommentRow`（Task 8）、`api`、`useAuth`。
- Produces: `/wechat-comments` 路由与导航项（viewer+）。

- [ ] **Step 1: 写失败测试**

```ts
// web/src/__tests__/auth.test.ts（追加用例）
it("shows wechat comments to viewers", () => {
  const labels = visibleNavItems({ role: "viewer", is_platform_admin: false })
    .map((item) => item.label);
  expect(labels).toContain("留言");
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd web && npm test -- --run src/__tests__/auth.test.ts`
Expected: FAIL

- [ ] **Step 3: 导航与路由**

`auth.ts`：`NavIconKey` 加 `"comments"`；`NAV_ITEMS` 在 `analytics` 后加 `{ to: "/wechat-comments", label: "留言", minRole: "viewer", group: "content", icon: "comments" }`。

`NavIcon.tsx`：`comments` 图标（对话气泡 + 三行）：

```tsx
  comments: (
    <>
      <path d="M4 5h16v11H8l-4 4V5z" />
      <path d="M8 9h8M8 12h5" />
    </>
  ),
```

`App.tsx`：`import WechatComments from "./pages/WechatComments";`，在 `/analytics` 后加 `<Route path="/wechat-comments" element={<WechatComments />} />`。

- [ ] **Step 4: 实现页面**

页面结构（沿用 Assets.tsx 的头部 + 空态 + InlineError 风格）：

1. 顶部标题「公众号留言」+ 说明「同步近 30 天文章留言；写操作需编辑角色」。
2. `useQuery(["wechat-articles"], () => api<ArticleList>("/wechat/articles"))`。
3. 文章列表（表格或卡片）：标题、发布时间、留言数、能力标签（`capabilityHint`，`unavailable` 用 coral 样式）、`同步` 按钮（admin 可见，POST `/wechat/articles/sync` `{article_id}`）。
4. 选中文章后 `useQuery(["wechat-comments", id], () => api<CommentRow[]>(`/wechat/articles/${id}/comments`))`。
5. 留言卡片：昵称（`读者`）、内容、时间、精选 badge、回复内容；editor+ 显示「回复」「精选/取消」「删除」「关闭/开启留言」。
6. 回复用内联 textarea + 提交（POST reply），删除用二次确认（与选题删除一致），操作成功后 invalidate `["wechat-comments", id]` 与 `["wechat-articles"]`。
7. 错误统一 `wechatErrorText(error)`；`unavailable` 文章禁用写按钮并展示 `capabilityHint`。
8. 手动关联表单（admin）：账号下拉（`/accounts` 过滤 wechat）+ 标题 + 文章 URL + `msg_data_id`（可选）+ 「关联并同步」→ POST `/wechat/articles/sync`。
9. 「检测留言能力」（admin）按钮 → POST `/wechat/comment-test`，显示结果或 `wechatErrorText`。

- [ ] **Step 5: 运行测试与构建**

Run: `cd web && npm test -- --run src/__tests__/auth.test.ts`
Expected: PASS

Run: `cd web && npm run build`
Expected: 成功

- [ ] **Step 6: 提交**

```bash
git add web/src/pages/WechatComments.tsx web/src/auth.ts web/src/components/NavIcon.tsx web/src/App.tsx web/src/__tests__/auth.test.ts
git commit -m "feat(web): add wechat comments page and navigation"
```

---

### Task 10: 发布页另存主题/预览增强、账号设置与分析刷新

**Files:**
- Modify: `web/src/pages/Publish.tsx`
- Modify: `web/src/components/PlatformPreview.tsx`
- Modify: `web/src/pages/Accounts.tsx`
- Modify: `web/src/pages/Analytics.tsx`
- Test: `web/src/__tests__/accountsBot.test.ts`（或新增 `accountsMeta.test.ts`）

**Interfaces:**
- Consumes: Task 8 的 token 扩展与 `markdownToWechat(..., {qrUrl})`。
- Produces: 「另存为主题」、二维码预览、`publish_mode` 表单、留言能力探测按钮、数据页「刷新公众号数据」。

- [ ] **Step 1: 写失败测试（纯函数）**

```ts
// web/src/__tests__/accountsMeta.test.ts
import { describe, expect, it } from "vitest";
import { metaPayload } from "../pages/Accounts";

describe("wechat meta payload", () => {
  it("includes publish_mode only when set", () => {
    const draft = metaPayload("wechat", { thumb_media_id: "t", publish_mode: "draft" });
    expect(draft.publish_mode).toBe("draft");
    const empty = metaPayload("wechat", { thumb_media_id: "t" });
    expect("publish_mode" in empty).toBe(false);
  });
});
```

（为可测试性把 `metaPayload` 导出；保持其余行为不变。）

- [ ] **Step 2: 运行确认失败**

Run: `cd web && npm test -- --run src/__tests__/accountsMeta.test.ts`
Expected: FAIL（`metaPayload` 未导出）

- [ ] **Step 3: 账号页**

- `defaultMeta("wechat")` 加 `publish_mode: "draft"`、`comment_capability: ""`；
- `metaPayload` wechat 分支：`const mode = String(meta.publish_mode ?? "").trim(); if (mode) payload.publish_mode = mode;`；`comment_capability` 只回传原值（编辑表单初始化时带上，避免 PATCH 合并时丢失——PATCH 只合并提交键，故可不传）；
- 表单加「发布方式」下拉（草稿 / 直接发布 freepublish），freepublish 旁加警示文案「开启后审核通过执行会真实发布，请确认公众号后台设置」；
- 账号行加「检测留言能力」按钮（admin）→ POST `/api/wechat/comment-test`，展示 `capabilityHint`/`wechatErrorText`；成功后 invalidate `["accounts"]`；
- 展示 `account.meta.comment_capability` 标签。

- [ ] **Step 4: 发布页另存主题**

- 主题下拉保持；
- 选中主题后加「另存为主题」按钮（editor+）：弹小表单输入名称 → `POST /wechat-themes` body `{name, tokens: resolveTokens(activeTokens)}`（`activeTokens` 来自当前选中内置/自定义主题）→ 成功提示并 invalidate `["wechat-themes"]`；
- `PlatformPreview` 在 `platform==="wechat"` 且 `showQr==="on"` 时：`useQuery(["brand-kit"])` 取 `qr_asset_id`，`POST /assets/preview-urls` 换取签名 URL，传给 `markdownToWechat(body, tokens, {qrUrl})`；失败则无二维码，不阻塞预览；
- 预览区保留「复制到公众号」（已有），确认清洗后的 HTML 与复制内容一致（同一 `safeHtml`）。

- [ ] **Step 5: 数据页手动刷新**

- 顶部加「刷新公众号数据」按钮（admin 可见）：`POST /analytics/refresh` body `{}`；
- 结果逐账号展示 `ok/fetched/matched/error_code`，错误用 `wechatErrorText(new ApiError(...))` 风格的可操作文案；
- 成功后 invalidate `["analytics-overview"]`、`["analytics-insights"]`、`["unmatched"]`（以页面实际 queryKey 为准）。

- [ ] **Step 6: 运行测试与构建**

Run: `cd web && npm test -- --run src/__tests__/accountsMeta.test.ts src/__tests__/wechatThemeTokens.test.ts`
Expected: PASS

Run: `cd web && npm run build`
Expected: 成功

- [ ] **Step 7: 提交**

```bash
git add web/src/pages/Publish.tsx web/src/components/PlatformPreview.tsx web/src/pages/Accounts.tsx web/src/pages/Analytics.tsx web/src/__tests__/accountsMeta.test.ts
git commit -m "feat(web): theme save-as, publish mode, comment probe and metrics refresh"
```

---

### Task 11: 文档、全量验证与真机/降级验收

**Files:**
- Create: `docs/wechat-comments.md`
- Modify: `README.md`（平台能力段落，如提及公众号仅草稿）
- Modify: `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §15（补验收结论，若有降级必须写明）

**Interfaces:**
- 无新代码接口；验证前序任务整体行为。

- [ ] **Step 1: 写 `docs/wechat-comments.md`**

必须包含：
1. 前置条件（公众号留言权限、IP 白名单、`publish_mode` 说明、`msg_data_id` 的限制）。
2. 数据模型（两表字段、唯一约束、脱敏：不存 openid，昵称展示为「读者」）。
3. 同步策略（每日 22:40、近 30 天、单篇 ≤100、手动三种模式）。
4. 操作与审计 action 列表。
5. 错误码 → 处理指引表（`wechat_comment_unsupported` / `wechat_ip_not_allowed` / `wechat_rate_limited` / `wechat_comment_failed`）。
6. 明确降级：拿不到 `msg_data_id` 时能力为 `unavailable`，不伪造；真实环境未验证部分如实标注。
7. 主题增强说明（新 token 表、组件来源、二维码取品牌套件、自动发布不注入组件）。

- [ ] **Step 2: 全量验证**

```bash
cd backend && uv run pytest -q
cd backend && uv run ruff check .
cd web && npm test -- --run
cd web && npm run build
```

Expected: 后端全部通过（当前基线 1706 passed / 5 skipped，新增后只增不减）；ruff clean；前端全部通过（基线 434，新增后只增不减）；构建成功。

- [ ] **Step 3: 本地浏览器验收（降级可用）**

启动后端 + `cd web && npm run dev`，用 admin 登录：
1. 打开 `/wechat-comments`：能看到空态说明；无文章时「检测留言能力」返回明确指引（`wechat_comment_no_article`）。
2. 手动关联一篇假 URL 文章（`msg_data_id` 留空）→ 文章显示 `unavailable` + 说明；写按钮禁用。
3. 账号设置保存 `publish_mode=freepublish` 后刷新仍为 freepublish；改回 draft。
4. 数据页「刷新公众号数据」：无配置账号时提示，不出现裸 500；有测试账号但接口失败时展示映射文案。
5. 发布预览：切到带「关注引导 + 往期推荐 + 二维码」的自定义主题，确认预览出现组件与二维码（配置了品牌套件时），复制内容与预览一致。
6. 「另存为主题」后新主题出现在下拉列表。

- [ ] **Step 4: 真实公众号验证（需要用户提供环境；不可用则降级记录）**

- 若用户提供可操作文章/授权测试发布：验证 `publish_mode=freepublish` 提交流程、`wechat_articles` 落库、`msg_data_id` 是否可取得、留言列表/回复/精选/删除/开关、`comment-test`。
- 若 IP 白名单未放行或拿不到 `msg_data_id`：按降级路径验收（`unavailable` + 明确提示），并在 `docs/wechat-comments.md` 与交付说明中写明「真实留言接口未验证」，列出所需环境步骤（出口 IP 加白、留言权限、可操作文章）。
- **禁止**为了通过验收而伪造成功数据；禁止把 token/app_secret/出口 IP 之外敏感信息写入文档。

- [ ] **Step 5: 提交**

```bash
git add docs/wechat-comments.md README.md docs/superpowers/specs/2026-12-02-route-a-vertical-design.md
git commit -m "docs(wechat): document comment management, theme tokens and degradation"
```

- [ ] **Step 6: 收尾**

SDD 终审 + 修复波（如有）完成后，更新 ledger，标记任务完成；**不 push、不 merge**，除非用户明确指示。

---

## 自检（写计划后执行）

**1. Spec 覆盖**
- §5.4.1 留言管理：账号 `publish_mode`（T2/T4）、`freepublish` 与定位信息（T4）、两表（T1）、能力探测（T3/T5）、每日 cron + 手动同步（T5）、回复/精选/删除/开关（T3/T5）、审计（T5）、API 表（T5）、前端 `/wechat-comments`（T9）、历史文章手动关联（T5）。
- §5.4.2 主题增强：13 个新 token（T7/T8）、后向兼容（T7 默认值测试）、另存主题（T10）、清洗与组件（T7/T8/T10）、预览复制一致（T10）。
- §5.4.3 错误映射：`map_wechat_error`（T2）、应用到 metrics-test（T2）/worker（T6）/手动刷新（T6）、前端可操作文案（T8/T9/T10）。
- §6 数据模型、§8 权限与安全、§9 错误码、§10 前端、§11 测试、§15 依赖：均有对应任务或全局约束。

**2. 占位符扫描**
- 无 TBD/TODO；未定义「类似上一任务」；每个后端任务含可运行代码与测试；前端任务给出精确函数体或明确交互清单与断言。

**3. 类型一致性**
- `WechatArticle`/`WechatComment` 字段在 T1 定义，T4/T5 使用一致。
- `fetch_comments` 返回 `{total, items, truncated}`，T4 使用一致。
- `render_wechat_html(markdown, tokens, *, qr_url="")` 在 T7/T10 调用一致。
- `ArticleRow`/`CommentRow` 字段与 T5 的 `ArticleOut`/`CommentOut` 一致（昵称展示为「读者」）。
- `publish_mode` 取值 `""|draft|freepublish` 在 T2/T4/前端 T10 一致。