# 短板补齐 · 批次 1 实施计划（小债 A1–A4 + CSV 导入增强 B1）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付批次 1 的九项改动——工作流运行归档（前后端）、驳回/取消后自动清理未转项目的选题、复制降级、发布正文失败可重试、分析 CSV 导入模板与预览校验。

**Architecture:** 后端沿用 FastAPI + SQLAlchemy 2.0 async + Alembic 单头迁移，新增字段与一张 `TenantScoped` 表；分析导入把现有 `import_csv` 拆成「解析（可 dry-run）」与「落库」两段，模板只影响解析期的列映射与内容解析，落库路径与冲突键不变。前端只加纯函数模块与页面接线，不引入新依赖。

**Tech Stack:** Python 3.12 / FastAPI / SQLAlchemy 2.0 / Alembic / pytest + aiosqlite / React 18 + TypeScript + TanStack Query / Vitest。

**Spec:** `docs/superpowers/specs/2026-11-29-gap-closure-design.md`

## Global Constraints

- 所有业务表继承 `TenantScoped`，并按既有约定补两租户隔离测试（spec §6）。
- 迁移链续在 `b2c3d4e5f6a7` 之后，保持单头（spec §6）。
- 凭据、Cookie、access_token、BOT_TOKEN 只存加密字段或环境变量；绝不写入日志、审计 detail、HTTP 响应体（spec §8）。
- 所有写操作 `record`（同事务）或 `record_best_effort`（提交后）；跨租户访问一律 404（spec §8）。
- 外部 HTTP 一律用 `respx` 打桩；每个新表补两租户隔离测试；每个新接口补权限与归属校验测试（viewer 只读、editor 写、admin/owner 越权可见）（spec §9）。
- 前端纯函数走 vitest node 环境；不新增前端依赖（spec §9）。
- 每批次收尾跑全量：`uv run pytest -q`、`uv run ruff check .`、`npm test -- --run`、`npm run build`，并做浏览器验收（spec §9）。
- `.env` 由用户维护，实施时只更新 `.env.example` 与文档，不改 `.env`（spec §11）。批次 1 不新增环境变量。

## 执行约定

- 本批次不包含 git 提交步骤。每个任务以「测试通过 + `ruff` 干净」为完成标志，验证输出记录进 SDD ledger；由用户统一提交。
- 后端命令一律在仓库根目录执行 `cd backend && uv run ...`。
- 测试建表走 `Base.metadata.create_all`，不跑迁移；迁移正确性单独用 `uv run alembic heads` 验证。
- 计划中的行号是写作时的锚点，实施时按上下文匹配；若被前序任务改动，以函数名/代码块为准。

## 文件结构

| 文件 | 变更 |
|---|---|
| `backend/app/models/workflow.py` | `WorkflowRun.archived_at` + 复合索引 |
| `backend/migrations/versions/c3d4e5f6a7b9_add_workflow_run_archive.py` | 新迁移 |
| `backend/app/api/workflow_runs.py` | 归档/取消归档接口、`include_archived`、输出字段 |
| `backend/tests/test_workflow_api.py` | 归档接口、清理钩子测试；新增 `TopicIdea` 等导入 |
| `web/src/types/workflow.ts` | `WorkflowRun.archived_at` |
| `web/src/workflows.ts` | `canArchiveWorkflowRun` |
| `web/src/pages/WorkflowRunDetail.tsx` | 归档/取消归档按钮 |
| `web/src/__tests__/workflow.test.ts` | 归档权限测试、`run()` 工厂补字段 |
| `backend/app/models/topic.py` | `TopicIdea.source_run_id` + 索引 |
| `backend/migrations/versions/d4e5f6a7b8c1_add_topic_source_run.py` | 新迁移 |
| `backend/app/services/topics.py` | 新建：`cleanup_run_topics` / `audit_cleanup` |
| `backend/app/agent/tools/topics.py` | `topic.create` 写 `source_run_id` |
| `backend/app/workflow/lifecycle.py` | 取消/驳回钩子 |
| `backend/app/workflow/engine.py` | `approval_rejected` 钩子 |
| `backend/tests/test_topic_cleanup.py` | 新建：服务层单测 |
| `web/src/preview.ts` | `clipboardWriteSupported` |
| `web/src/components/PlatformPreview.tsx` | 不支持复制降级 + HTML 源码兜底 |
| `web/src/__tests__/preview.test.ts` | 降级判断测试 |
| `web/src/publishPreview.ts` | 新建：正文状态纯函数 |
| `web/src/__tests__/publishPreview.test.ts` | 新建 |
| `web/src/pages/Publish.tsx` | 正文状态化 + 重试 |
| `backend/app/models/analytics.py` | 新表 `AnalyticsImportProfile` |
| `backend/migrations/versions/e5f6a7b8c9d2_add_analytics_import_profiles.py` | 新迁移 |
| `backend/app/services/analytics.py` | 映射校验、解析拆分、预览、dry-run |
| `backend/app/api/analytics.py` | 模板 CRUD、`/import/preview`、`profile_id`/`dry_run` |
| `backend/tests/test_analytics.py` | 模板、预览、解析顺序、隔离测试 |
| `web/src/importProfiles.ts` | 新建：模板类型与纯函数 |
| `web/src/__tests__/importProfiles.test.ts` | 新建 |
| `web/src/pages/Analytics.tsx` | 模板选择、预览校验、存模板 |
| `docs/ops.md` | §2 导入模板、§7 运行归档 |
| `docs/原生AI新媒体运营系统-开发文档.md` | 表、端点、发布中心小节 |

---

### Task 1: A1 运行归档后端接口

**Files:**
- Modify: `backend/app/models/workflow.py:83-139`
- Create: `backend/migrations/versions/c3d4e5f6a7b9_add_workflow_run_archive.py`
- Modify: `backend/app/api/workflow_runs.py:7`, `:31`, `:59-78`, `:215-236`, `:502-534`, `:637-651`
- Test: `backend/tests/test_workflow_api.py`

**Interfaces:**
- Consumes: `_owned_run`, `_version_number`, `_run_out`, `record`, `editor_access`.
- Produces: `WorkflowRun.archived_at`; `WorkflowRunOut.archived_at`; `POST|DELETE /api/workflow-runs/{run_id}/archive` → `WorkflowRunOut`; `GET /api/workflows/{workflow_id}/runs?include_archived=<bool>`。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_workflow_api.py` 末尾追加（`Workflow`、`WorkflowRun`、`WorkflowVersion` 已在文件头导入）：

```python
async def _archivable_run(db_session, user, *, status="succeeded"):
    workflow = Workflow(
        tenant_id=user.tenant_id,
        name="归档测试",
        created_by=user.id,
        draft_graph={"nodes": [], "edges": []},
    )
    db_session.add(workflow)
    await db_session.commit()
    await db_session.refresh(workflow)
    version = await publish_version(db_session, workflow)
    run = WorkflowRun(
        tenant_id=user.tenant_id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
        trigger="manual",
        triggered_by=user.id,
        status=status,
        inputs={},
    )
    db_session.add(run)
    await db_session.commit()
    await db_session.refresh(run)
    return run


async def test_archive_run_hides_from_default_list(api, db_session):
    http, state = api
    owner = await make_user(db_session)
    state["user"] = owner
    run = await _archivable_run(db_session, owner)

    listed = (await http.get(f"/api/workflows/{run.workflow_id}/runs")).json()
    assert any(item["id"] == str(run.id) for item in listed)

    archived = await http.post(f"/api/workflow-runs/{run.id}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"] is not None

    hidden = (await http.get(f"/api/workflows/{run.workflow_id}/runs")).json()
    assert all(item["id"] != str(run.id) for item in hidden)

    shown = (
        await http.get(
            f"/api/workflows/{run.workflow_id}/runs",
            params={"include_archived": True},
        )
    ).json()
    assert any(item["id"] == str(run.id) for item in shown)

    restored = await http.delete(f"/api/workflow-runs/{run.id}/archive")
    assert restored.status_code == 200, restored.text
    assert restored.json()["archived_at"] is None


async def test_archive_guards(api, db_session):
    http, state = api
    owner = await make_user(db_session)
    state["user"] = owner

    active = await _archivable_run(db_session, owner, status="running")
    active_resp = await http.post(f"/api/workflow-runs/{active.id}/archive")
    assert active_resp.status_code == 409
    assert active_resp.json()["code"] == "workflow_run_active"

    done = await _archivable_run(db_session, owner)
    not_archived = await http.delete(f"/api/workflow-runs/{done.id}/archive")
    assert not_archived.status_code == 409
    assert not_archived.json()["code"] == "workflow_run_not_archived"

    admin = await make_user(db_session, role="admin")
    state["user"] = admin
    assert (await http.post(f"/api/workflow-runs/{done.id}/archive")).status_code == 200

    other_editor = await make_user(db_session, role="editor")
    state["user"] = other_editor
    forbidden = await http.post(f"/api/workflow-runs/{done.id}/archive")
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "forbidden"

    foreign = await make_user(db_session, tenant_id=OTHER_TENANT)
    state["user"] = foreign
    assert (await http.post(f"/api/workflow-runs/{done.id}/archive")).status_code == 404
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd backend && uv run pytest tests/test_workflow_api.py -q -k archive`
Expected: FAIL（404 或 `KeyError: 'archived_at'`）。

- [ ] **Step 3: 模型加字段**

`backend/app/models/workflow.py`，`WorkflowRun.__table_args__` 增加：

```python
        Index(
            "ix_workflow_runs_tenant_archived",
            "tenant_id",
            "archived_at",
        ),
```

并在 `finished_at` 之后追加：

```python
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
```

- [ ] **Step 4: 写迁移**

`backend/migrations/versions/c3d4e5f6a7b9_add_workflow_run_archive.py`：

```python
"""add workflow run archive

Revision ID: c3d4e5f6a7b9
Revises: b2c3d4e5f6a7
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "c3d4e5f6a7b9"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow_runs",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_workflow_runs_tenant_archived",
        "workflow_runs",
        ["tenant_id", "archived_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_runs_tenant_archived", table_name="workflow_runs")
    op.drop_column("workflow_runs", "archived_at")
```

- [ ] **Step 5: API 输出与列表过滤**

`backend/app/api/workflow_runs.py`：

1. 第 7 行改为 `from fastapi import APIRouter, Depends, Header, Query, Request`。
2. 第 31 行改为 `from app.services.audit import record, record_best_effort`。
3. `WorkflowRunOut` 末尾加 `archived_at: datetime | None`。
4. `_run_out` 末尾加 `archived_at=run.archived_at,`。
5. `list_runs` 签名加 `include_archived: bool = Query(default=False)`，在 `if status:` 之后加：

```python
    if not include_archived:
        stmt = stmt.where(WorkflowRun.archived_at.is_(None))
```

- [ ] **Step 6: 归档接口**

在 `cancel_run` 之前插入：

```python
ARCHIVABLE = frozenset({"succeeded", "failed", "cancelled"})


def _can_archive(run: WorkflowRun, user: User) -> bool:
    if run.triggered_by == user.id:
        return True
    return user.role in ("owner", "admin")


@router.post("/workflow-runs/{run_id}/archive", response_model=WorkflowRunOut)
async def archive_run(
    run_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WorkflowRunOut:
    run = await _owned_run(session, run_id, user)
    if not _can_archive(run, user):
        raise AppError("forbidden", "只能归档自己发起的运行", 403)
    if run.status not in ARCHIVABLE:
        raise AppError("workflow_run_active", "运行尚未结束，无法归档", 409)
    if run.archived_at is None:
        run.archived_at = _now()
        await record(
            session,
            tenant_id=run.tenant_id,
            action="workflow.run.archive",
            actor=user,
            resource_type="workflow_run",
            resource_id=str(run.id),
            request=request,
        )
        await session.commit()
        await session.refresh(run)
    return _run_out(run, await _version_number(session, run))


@router.delete("/workflow-runs/{run_id}/archive", response_model=WorkflowRunOut)
async def unarchive_run(
    run_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WorkflowRunOut:
    run = await _owned_run(session, run_id, user)
    if not _can_archive(run, user):
        raise AppError("forbidden", "只能归档自己发起的运行", 403)
    if run.archived_at is None:
        raise AppError("workflow_run_not_archived", "运行未归档", 409)
    run.archived_at = None
    await record(
        session,
        tenant_id=run.tenant_id,
        action="workflow.run.unarchive",
        actor=user,
        resource_type="workflow_run",
        resource_id=str(run.id),
        request=request,
    )
    await session.commit()
    await session.refresh(run)
    return _run_out(run, await _version_number(session, run))
```

- [ ] **Step 7: 运行并确认通过**

Run: `cd backend && uv run pytest tests/test_workflow_api.py -q -k archive`
Expected: PASS（3 个用例）。

- [ ] **Step 8: 迁移单头检查**

Run: `cd backend && uv run alembic heads`
Expected: `c3d4e5f6a7b9 (head)`，且只输出一行。

- [ ] **Step 9: 静态检查**

Run: `cd backend && uv run ruff check app/api/workflow_runs.py app/models/workflow.py migrations/versions/c3d4e5f6a7b9_add_workflow_run_archive.py`
Expected: 无错误。

---

### Task 2: A1 前端归档入口

**Files:**
- Modify: `web/src/types/workflow.ts:84-115`
- Modify: `web/src/workflows.ts:290-314`
- Modify: `web/src/pages/WorkflowRunDetail.tsx:15-33`, `:79-91`, `:136-182`
- Test: `web/src/__tests__/workflow.test.ts:2-35`, `:69-92`, `:262-320`

**Interfaces:**
- Consumes: `isRunTerminal`、`isAdmin`、`useMutation`、`api`、`errorText`。
- Produces: `canArchiveWorkflowRun(run, viewer): boolean`；运行详情页归档/取消归档按钮。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/workflow.test.ts`：

1. 导入列表加入 `canArchiveWorkflowRun`。
2. `run()` 工厂补 `archived_at: null,`（放在 `finished_at` 之后）。
3. 在「权限助手」describe 末尾追加：

```ts
  it("归档权限：仅终态、发起人或管理员", () => {
    expect(canArchiveWorkflowRun(run({ status: "succeeded" }), editor)).toBe(true);
    expect(canArchiveWorkflowRun(run({ status: "cancelled" }), admin)).toBe(true);
    expect(canArchiveWorkflowRun(run({ status: "succeeded" }), viewer)).toBe(false);
    expect(canArchiveWorkflowRun(run({ status: "running" }), editor)).toBe(false);
    expect(
      canArchiveWorkflowRun(
        run({ status: "failed", trigger: "schedule", triggered_by: null }),
        editor,
      ),
    ).toBe(false);
  });
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd web && npm test -- --run src/__tests__/workflow.test.ts`
Expected: FAIL（`canArchiveWorkflowRun is not a function`）。

- [ ] **Step 3: 类型与纯函数**

`web/src/types/workflow.ts` 的 `WorkflowRun` 末尾加：

```ts
  archived_at: string | null;
```

`web/src/workflows.ts` 在 `canResumeWorkflowRun` 之后加：

```ts
export function canArchiveWorkflowRun(
  run: Pick<WorkflowRun, "status" | "triggered_by">,
  viewer: Pick<Me, "id" | "role">,
): boolean {
  if (!isRunTerminal(run.status)) return false;
  return viewer.id === run.triggered_by || isAdmin(viewer.role);
}
```

- [ ] **Step 4: 运行并确认通过**

Run: `cd web && npm test -- --run src/__tests__/workflow.test.ts`
Expected: PASS。

- [ ] **Step 5: 详情页按钮**

`web/src/pages/WorkflowRunDetail.tsx`：

1. 从 `../workflows` 的导入列表加入 `canArchiveWorkflowRun`。
2. 在 `resume` mutation 之后加：

```tsx
  const archive = useMutation({
    mutationFn: (archived: boolean) =>
      api<unknown>(`/workflow-runs/${runId}/archive`, {
        method: archived ? "POST" : "DELETE",
      }),
    onSuccess: refresh,
    onError: (err) => setError(errorText(err)),
  });
```

3. `const canResume = ...` 之后加 `const canArchive = me ? canArchiveWorkflowRun(run, me) : false;`
4. 在 `{canCancel && (...)}` 之后插入：

```tsx
        {canArchive && (
          <button
            className="btn-secondary"
            disabled={archive.isPending}
            type="button"
            onClick={() => archive.mutate(!run.archived_at)}
          >
            {run.archived_at ? "取消归档" : "归档运行"}
          </button>
        )}
        {run.archived_at && (
          <span className="badge bg-ink-100 text-ink-700">已归档</span>
        )}
```

- [ ] **Step 6: 构建与测试**

Run: `cd web && npm test -- --run && npm run build`
Expected: 测试全绿，构建成功。

---

### Task 3: A2 驳回/取消后清理未转项目的选题

**Files:**
- Modify: `backend/app/models/topic.py:4-15`, `:60-95`
- Create: `backend/migrations/versions/d4e5f6a7b8c1_add_topic_source_run.py`
- Create: `backend/app/services/topics.py`
- Modify: `backend/app/agent/tools/topics.py:68-74`
- Modify: `backend/app/workflow/lifecycle.py:26-28`, `:240-243`, `:307-310`
- Modify: `backend/app/workflow/engine.py:958-963`
- Test: `backend/tests/test_topic_cleanup.py`（新建）、`backend/tests/test_workflow_api.py`

**Interfaces:**
- Consumes: `TopicIdea`、`AgentRun`、`record_best_effort`、`uuid`。
- Produces: `TopicIdea.source_run_id`；`cleanup_run_topics(session, *, run_id, tenant_id) -> int`；`audit_cleanup(session, *, run_id, tenant_id, deleted, reason) -> None`；审计动作 `topic.cleanup`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_topic_cleanup.py`：

```python
import uuid

from app.models.agent import AgentRun
from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Project
from app.models.topic import TopicIdea
from app.services.topics import cleanup_run_topics

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"


async def test_cleanup_matches_run_and_children_but_keeps_promoted(db_session):
    run_id = uuid.uuid4()
    child_run = AgentRun(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=uuid.uuid4(),
        goal="子运行",
        workflow_run_id=run_id,
    )
    db_session.add(child_run)
    await db_session.flush()
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="已转项目", status="draft")
    db_session.add(project)
    await db_session.flush()

    parent_topic = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="父运行选题",
        status="selected",
        source_run_id=run_id,
    )
    child_topic = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="子运行选题",
        status="selected",
        source_run_id=child_run.id,
    )
    promoted = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="已转项目选题",
        status="selected",
        source_run_id=run_id,
        project_id=project.id,
    )
    other_run = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="别的运行",
        status="selected",
        source_run_id=uuid.uuid4(),
    )
    other_tenant = TopicIdea(
        tenant_id=OTHER_TENANT,
        title="别的租户",
        status="selected",
        source_run_id=run_id,
    )
    db_session.add_all(
        [parent_topic, child_topic, promoted, other_run, other_tenant]
    )
    await db_session.commit()

    deleted = await cleanup_run_topics(
        db_session, run_id=run_id, tenant_id=DEFAULT_TENANT_ID
    )

    assert deleted == 2
    remaining = {
        row.title
        for row in (
            await db_session.execute(
                TopicIdea.__table__.select().where(
                    TopicIdea.tenant_id.in_([DEFAULT_TENANT_ID, OTHER_TENANT])
                )
            )
        ).all()
    }
    assert remaining == {"已转项目选题", "别的运行", "别的租户"}
```

> 若查询映射不便，可改用 `select(TopicIdea)` + `scalars().all()` 收集 `row.title`；断言集合不变。

`backend/tests/test_workflow_api.py` 追加（文件头导入补 `TopicIdea`、`AuditLog` 已存在则跳过）：

```python
async def test_cancel_cleans_topics_written_by_run(api, db_session):
    http, state = api
    owner = await make_user(db_session)
    state["user"] = owner
    workflow_id, version_id = await published(http)

    run = WorkflowRun(
        tenant_id=owner.tenant_id,
        workflow_id=uuid.UUID(workflow_id),
        workflow_version_id=uuid.UUID(version_id),
        trigger="manual",
        triggered_by=owner.id,
        status="queued",
        inputs={},
    )
    db_session.add(run)
    await db_session.commit()
    await db_session.refresh(run)

    stale = TopicIdea(
        tenant_id=owner.tenant_id,
        title="待清理",
        status="selected",
        source_run_id=run.id,
    )
    db_session.add(stale)
    await db_session.commit()

    resp = await http.post(f"/api/workflow-runs/{run.id}/cancel")
    assert resp.status_code == 200, resp.text

    left = (
        await db_session.execute(select(TopicIdea).where(TopicIdea.id == stale.id))
    ).scalar_one_or_none()
    assert left is None
    actions = (
        await db_session.execute(
            select(AuditLog.action).where(
                AuditLog.resource_id == str(run.id),
                AuditLog.action == "topic.cleanup",
            )
        )
    ).scalars().all()
    assert actions == ["topic.cleanup"]


async def test_reject_cleans_topics_written_by_run(api, queue, db_session):
    http, state = api
    state["user"] = await make_user(db_session, role="admin")
    workflow_id, _ = await published(http)
    state["user"] = await make_user(db_session, role="editor")
    run = (await start_run(http, workflow_id)).json()
    _, approval = await park(db_session, run["id"])

    stale = TopicIdea(
        tenant_id=DEFAULT_TENANT_ID,
        title="驳回选题",
        status="selected",
        source_run_id=uuid.UUID(run["id"]),
    )
    db_session.add(stale)
    await db_session.commit()

    state["user"] = await make_user(db_session, role="admin")
    resp = await http.post(
        f"/api/workflow-approvals/{approval.id}/decide",
        json={"decision": "reject", "note": "不通过"},
    )
    assert resp.status_code == 200, resp.text

    left = (
        await db_session.execute(select(TopicIdea).where(TopicIdea.id == stale.id))
    ).scalar_one_or_none()
    assert left is None
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd backend && uv run pytest tests/test_topic_cleanup.py tests/test_workflow_api.py -q -k "cleanup or cleans_topics"`
Expected: FAIL（`ModuleNotFoundError: app.services.topics` / `TopicIdea.source_run_id` 不存在）。

- [ ] **Step 3: 模型与迁移**

`backend/app/models/topic.py`：

1. 导入列表加入 `Index`。
2. `TopicIdea.__table_args__` 追加：

```python
        Index("ix_topic_ideas_source_run_id", "source_run_id"),
```

3. `TopicIdea` 字段末尾加：

```python
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
```

`backend/migrations/versions/d4e5f6a7b8c1_add_topic_source_run.py`：

```python
"""add topic source run

Revision ID: d4e5f6a7b8c1
Revises: c3d4e5f6a7b9
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "d4e5f6a7b8c1"
down_revision = "c3d4e5f6a7b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "topic_ideas",
        sa.Column("source_run_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_topic_ideas_source_run_id", "topic_ideas", ["source_run_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_topic_ideas_source_run_id", table_name="topic_ideas")
    op.drop_column("topic_ideas", "source_run_id")
```

- [ ] **Step 4: 清理服务**

`backend/app/services/topics.py`：

```python
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentRun
from app.models.topic import TopicIdea
from app.services.audit import record_best_effort


async def cleanup_run_topics(
    session: AsyncSession, *, run_id: uuid.UUID, tenant_id: str
) -> int:
    """删除本次运行（含其 agent 子运行）写入、且未转项目的选题。"""
    child_ids = (
        await session.execute(
            select(AgentRun.id).where(
                AgentRun.tenant_id == tenant_id,
                AgentRun.workflow_run_id == run_id,
            )
        )
    ).scalars().all()
    result = await session.execute(
        delete(TopicIdea).where(
            TopicIdea.tenant_id == tenant_id,
            TopicIdea.source_run_id.in_([run_id, *child_ids]),
            TopicIdea.project_id.is_(None),
        )
    )
    return result.rowcount or 0


async def audit_cleanup(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    tenant_id: str,
    deleted: int,
    reason: str,
) -> None:
    if deleted == 0:
        return
    await record_best_effort(
        session,
        tenant_id=tenant_id,
        action="topic.cleanup",
        actor="system",
        resource_type="workflow_run",
        resource_id=str(run_id),
        detail={"deleted": deleted, "reason": reason},
    )
```

- [ ] **Step 5: 工具写来源运行**

`backend/app/agent/tools/topics.py` 的 `create_topic`，`TopicIdea(...)` 加：

```python
        source_run_id=uuid.UUID(ctx.run_id),
```

去掉 `import uuid` 已存在，无需再改。

- [ ] **Step 6: 生命周期钩子**

`backend/app/workflow/lifecycle.py`：

1. 导入区加 `from app.services.topics import audit_cleanup, cleanup_run_topics`。
2. `cancel_run`：在 `await _interrupt_nodes(session, run.id)` 之后、`await session.commit()` 之前加 `deleted = await cleanup_run_topics(session, run_id=run.id, tenant_id=run.tenant_id)`；在 `_audit(...)` 之后加：

```python
    await audit_cleanup(
        session,
        run_id=run.id,
        tenant_id=run.tenant_id,
        deleted=deleted,
        reason="cancelled",
    )
```

3. `fail_waiting_run`：同样在 `_interrupt_nodes` 之后、`commit()` 之前取 `deleted`，在 `_audit(...)` 之后加 `await audit_cleanup(..., reason="rejected")`。

- [ ] **Step 7: 引擎驳回钩子**

`backend/app/workflow/engine.py` 的 `_agent_failed`，`code == "approval_rejected"` 分支改为：

```python
    if code == "approval_rejected":
        node_run.status = "denied"
        node_run.error = message
        deleted = await cleanup_run_topics(
            session, run_id=run.id, tenant_id=run.tenant_id
        )
        await _fail_run(session, run, "approval_rejected", message)
        await session.commit()
        await audit_cleanup(
            session,
            run_id=run.id,
            tenant_id=run.tenant_id,
            deleted=deleted,
            reason="approval_rejected",
        )
        return "error"
```

导入区加 `from app.services.topics import audit_cleanup, cleanup_run_topics`。

- [ ] **Step 8: 运行并确认通过**

Run: `cd backend && uv run pytest tests/test_topic_cleanup.py tests/test_workflow_api.py -q`
Expected: 全绿（含既有生命周期用例）。

- [ ] **Step 9: 迁移与静态检查**

Run: `cd backend && uv run alembic heads && uv run ruff check app tests`
Expected: `d4e5f6a7b8c1 (head)` 单行；ruff 无错误。

---

### Task 4: A3 复制降级（非安全上下文）

**Files:**
- Modify: `web/src/preview.ts:69-72`
- Modify: `web/src/components/PlatformPreview.tsx:2`, `:119-169`, `:246-281`
- Test: `web/src/__tests__/preview.test.ts`

**Interfaces:**
- Consumes: 既有 `copyViaExecCommand`、`safeHtml` memo。
- Produces: `clipboardWriteSupported(env): boolean`；`copyState` 增加 `"unsupported"`；「显示 HTML 源码」textarea + 「全选文本」。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/preview.test.ts`：把 `clipboardWriteSupported` 加入 `../preview` 的导入，并追加：

```ts
describe("剪贴板能力判断", () => {
  it("只有安全上下文 + clipboard.write + ClipboardItem 才算支持", () => {
    expect(
      clipboardWriteSupported({
        isSecureContext: true,
        clipboard: { write: () => undefined },
        hasClipboardItem: true,
      }),
    ).toBe(true);
    expect(
      clipboardWriteSupported({
        isSecureContext: false,
        clipboard: { write: () => undefined },
        hasClipboardItem: true,
      }),
    ).toBe(false);
    expect(
      clipboardWriteSupported({
        isSecureContext: true,
        clipboard: {},
        hasClipboardItem: true,
      }),
    ).toBe(false);
    expect(
      clipboardWriteSupported({
        isSecureContext: true,
        clipboard: { write: () => undefined },
        hasClipboardItem: false,
      }),
    ).toBe(false);
  });
});
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd web && npm test -- --run src/__tests__/preview.test.ts`
Expected: FAIL（`clipboardWriteSupported is not a function`）。

- [ ] **Step 3: 纯函数**

`web/src/preview.ts` 末尾追加：

```ts
export interface ClipboardEnv {
  isSecureContext: boolean;
  clipboard: { write?: unknown } | null | undefined;
  hasClipboardItem: boolean;
}

export function clipboardWriteSupported(env: ClipboardEnv): boolean {
  return (
    env.isSecureContext &&
    typeof env.clipboard?.write === "function" &&
    env.hasClipboardItem
  );
}
```

- [ ] **Step 4: 运行并确认通过**

Run: `cd web && npm test -- --run src/__tests__/preview.test.ts`
Expected: PASS。

- [ ] **Step 5: 组件接线**

`web/src/components/PlatformPreview.tsx`：

1. 第 2 行改为 `import { useEffect, useMemo, useRef, useState } from "react";`。
2. 引入 `clipboardWriteSupported`：`import { clipboardWriteSupported, previewStyle, previewTitle } from "../preview";`。
3. `copyState` 类型改为 `"" | "copied" | "failed" | "unsupported"`。
4. `copyState` 状态之后加：

```tsx
  const [showSource, setShowSource] = useState(false);
  const sourceRef = useRef<HTMLTextAreaElement>(null);
  const canWriteHtml = clipboardWriteSupported({
    isSecureContext: typeof window !== "undefined" && window.isSecureContext,
    clipboard: typeof navigator !== "undefined" ? navigator.clipboard : null,
    hasClipboardItem: typeof ClipboardItem !== "undefined",
  });
```

5. `useEffect(() => { setCopyState(""); }, [safeHtml]);` 之后加：

```tsx
  useEffect(() => {
    if (showSource && sourceRef.current) {
      sourceRef.current.focus();
      sourceRef.current.select();
    }
  }, [showSource]);
```

6. `copyWechatHtml` 整体替换为：

```tsx
  async function copyWechatHtml() {
    if (!safeHtml) return;
    const plain = safeHtml.replace(/<[^>]+>/g, "");
    if (canWriteHtml) {
      try {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/html": new Blob([safeHtml], { type: "text/html" }),
            "text/plain": new Blob([plain], { type: "text/plain" }),
          }),
        ]);
        setCopyState("copied");
        return;
      } catch {
        // 被拒绝时落到 execCommand 兜底
      }
    }
    let ok = false;
    try {
      ok = copyViaExecCommand(safeHtml);
    } catch {
      ok = false;
    }
    if (ok) setCopyState("copied");
    else setCopyState(canWriteHtml ? "failed" : "unsupported");
  }
```

7. 按钮区在「复制到公众号」之后加：

```tsx
            <button
              type="button"
              className="btn-secondary text-xs"
              aria-expanded={showSource}
              onClick={() => setShowSource((value) => !value)}
            >
              {showSource ? "隐藏 HTML 源码" : "显示 HTML 源码"}
            </button>
```

8. 两段提示替换为：

```tsx
            {copyState === "failed" && (
              <span className="text-xs text-coral-600">
                复制失败，请展开排版预览或显示 HTML 源码后手动复制
              </span>
            )}
            {copyState === "unsupported" && (
              <span className="text-xs text-coral-600">
                当前环境不支持自动复制，请显示 HTML 源码后手动复制
              </span>
            )}
```

9. 在 `{showWechat && safeHtml && (...)}` 之后加：

```tsx
          {showSource && safeHtml && (
            <div className="space-y-2">
              <textarea
                ref={sourceRef}
                readOnly
                className="h-48 w-full rounded-xl border border-line bg-paper p-3 font-mono text-[11px] text-ink-700"
                value={safeHtml}
                onFocus={(event) => event.currentTarget.select()}
              />
              <button
                type="button"
                className="btn-secondary text-xs"
                onClick={() => sourceRef.current?.select()}
              >
                全选文本
              </button>
            </div>
          )}
```

- [ ] **Step 6: 测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全绿，构建成功。

---

### Task 5: A4 发布正文失败可重试

**Files:**
- Create: `web/src/publishPreview.ts`
- Create: `web/src/__tests__/publishPreview.test.ts`
- Modify: `web/src/pages/Publish.tsx:14-31`, `:87-90`, `:222-240`, `:508-521`

**Interfaces:**
- Consumes: `VersionList`、`api`、`InlineError`。
- Produces: `PreviewBody`；`previewBodyText(entry)`；`needsBodyFetch(entry, platform)`。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/publishPreview.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import { needsBodyFetch, previewBodyText } from "../publishPreview";

describe("发布预览正文状态", () => {
  it("仅未缓存且公众号需要拉取", () => {
    expect(needsBodyFetch(undefined, "wechat")).toBe(true);
    expect(needsBodyFetch(undefined, "douyin")).toBe(false);
    expect(needsBodyFetch({ status: "loading", body: "" }, "wechat")).toBe(false);
    expect(needsBodyFetch({ status: "error", body: "" }, "wechat")).toBe(false);
  });

  it("只有 ok 状态才产出正文", () => {
    expect(previewBodyText(undefined)).toBe("");
    expect(previewBodyText({ status: "loading", body: "" })).toBe("");
    expect(previewBodyText({ status: "error", body: "" })).toBe("");
    expect(previewBodyText({ status: "ok", body: "# 标题" })).toBe("# 标题");
  });
});
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd web && npm test -- --run src/__tests__/publishPreview.test.ts`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 纯函数模块**

`web/src/publishPreview.ts`：

```ts
export interface PreviewBody {
  status: "loading" | "ok" | "error";
  body: string;
}

export function needsBodyFetch(
  entry: PreviewBody | undefined,
  platform: string,
): boolean {
  return platform === "wechat" && entry === undefined;
}

export function previewBodyText(entry: PreviewBody | undefined): string {
  return entry?.status === "ok" ? entry.body : "";
}
```

- [ ] **Step 4: 运行并确认通过**

Run: `cd web && npm test -- --run src/__tests__/publishPreview.test.ts`
Expected: PASS。

- [ ] **Step 5: 页面接线**

`web/src/pages/Publish.tsx`：

1. 导入 `import { needsBodyFetch, previewBodyText, type PreviewBody } from "../publishPreview";`
2. 状态改为：

```tsx
  const [previewBodies, setPreviewBodies] = useState<
    Record<string, PreviewBody>
  >({});
```

3. `togglePreview` 与新增 `loadPreviewBody` 替换为：

```tsx
  async function togglePreview(job: Job) {
    const opening = previewOpen !== job.id;
    setPreviewOpen(opening ? job.id : "");
    if (!opening || !needsBodyFetch(previewBodies[job.id], job.platform)) return;
    await loadPreviewBody(job);
  }

  async function loadPreviewBody(job: Job) {
    setPreviewBodies((prev) => ({
      ...prev,
      [job.id]: { status: "loading", body: "" },
    }));
    try {
      const versions = await api<VersionList>(
        `/contents/${job.content_id}/versions`,
      );
      const latest = [...versions.items].sort((a, b) => b.version - a.version)[0];
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "ok", body: latest?.body ?? "" },
      }));
    } catch {
      // 失败不缓存空正文：保留错误态，展开重试时重新拉取。
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "error", body: "" },
      }));
    }
  }
```

4. 预览区替换为：

```tsx
              {previewOpen === job.id && (
                <div className="mt-4 max-w-md space-y-2">
                  {previewBodies[job.id]?.status === "loading" && (
                    <p className="text-sm text-ink-500">加载正文…</p>
                  )}
                  {previewBodies[job.id]?.status === "error" && (
                    <div className="space-y-2">
                      <InlineError>正文加载失败，请重试</InlineError>
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        onClick={() => void loadPreviewBody(job)}
                      >
                        重试
                      </button>
                    </div>
                  )}
                  <PlatformPreview
                    platform={job.platform}
                    contentKind={job.content_kind}
                    title={job.content_title}
                    excerpt={job.content_excerpt}
                    cover={job.content_cover}
                    projectId={job.project_id}
                    accountName={job.account_name}
                    body={previewBodyText(previewBodies[job.id])}
                  />
                </div>
              )}
```

- [ ] **Step 6: 测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全绿，构建成功。

---

### Task 6: B1 导入模板模型、迁移与 CRUD

**Files:**
- Modify: `backend/app/models/analytics.py:4-15`, `:47` 之后
- Create: `backend/migrations/versions/e5f6a7b8c9d2_add_analytics_import_profiles.py`
- Modify: `backend/app/services/analytics.py:19-35`
- Modify: `backend/app/api/analytics.py:1-33`
- Test: `backend/tests/test_analytics.py`

**Interfaces:**
- Consumes: `TenantScoped`、`JSONType`、`viewer_access`/`editor_access`、`record_best_effort`。
- Produces: 表 `analytics_import_profiles`；`MAPPING_TARGETS`；`validate_mappings(mappings)`；`GET|POST|PATCH|DELETE /api/analytics/import-profiles`；`_owned_profile`、`_clear_default`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_analytics.py` 追加：

```python
from app.deps import get_current_user
from app.main import app
from app.models.user import User


def _profile_payload(**overrides):
    payload = {
        "name": f"模板-{uuid.uuid4().hex[:6]}",
        "platform": "wechat",
        "mappings": {
            "content_id": "内容ID",
            "captured_at": "日期",
            "views": "阅读",
        },
    }
    payload.update(overrides)
    return payload


async def test_import_profile_crud_and_default_switch(client):
    created = await client.post("/api/analytics/import-profiles", json=_profile_payload(is_default=True))
    assert created.status_code == 201, created.text
    first = created.json()
    assert first["mappings"]["views"] == "阅读"
    assert first["is_default"] is True

    second = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(is_default=True),
    )
    assert second.status_code == 201, second.text

    listed = (await client.get("/api/analytics/import-profiles")).json()
    defaults = [row for row in listed if row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == second.json()["id"]

    patched = await client.patch(
        f"/api/analytics/import-profiles/{second.json()['id']}",
        json={"name": "改名后的模板"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "改名后的模板"

    removed = await client.delete(
        f"/api/analytics/import-profiles/{first['id']}"
    )
    assert removed.status_code == 204
    remaining = (await client.get("/api/analytics/import-profiles")).json()
    assert all(row["id"] != first["id"] for row in remaining)


async def test_import_profile_validation(client):
    bad_target = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(mappings={"heat": "热度"}),
    )
    assert bad_target.status_code == 422
    assert bad_target.json()["code"] == "invalid_mappings"

    missing_date = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(mappings={"content_id": "内容ID"}),
    )
    assert missing_date.status_code == 422

    duplicate_name = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(name="重复模板"),
    )
    assert duplicate_name.status_code == 201
    again = await client.post(
        "/api/analytics/import-profiles",
        json=_profile_payload(name="重复模板"),
    )
    assert again.status_code == 409
    assert again.json()["code"] == "import_profile_conflict"


async def test_import_profile_permissions_and_isolation(client, db_session):
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    editor = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="editor@local",
        password_hash="x",
        display_name="Editor",
        role="editor",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    other = User(
        id=uuid.uuid4(),
        tenant_id=OTHER_TENANT,
        email="other@local",
        password_hash="x",
        display_name="Other",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    db_session.add_all([viewer, editor, other])
    await db_session.commit()

    app.dependency_overrides[get_current_user] = lambda: viewer
    assert (await client.get("/api/analytics/import-profiles")).status_code == 200
    forbidden = await client.post("/api/analytics/import-profiles", json=_profile_payload())
    assert forbidden.status_code == 403

    app.dependency_overrides[get_current_user] = lambda: editor
    created = await client.post("/api/analytics/import-profiles", json=_profile_payload())
    assert created.status_code == 201
    profile_id = created.json()["id"]

    app.dependency_overrides[get_current_user] = lambda: other
    assert (await client.get("/api/analytics/import-profiles")).json() == []
    missing = await client.patch(
        f"/api/analytics/import-profiles/{profile_id}", json={"name": "跨租户"}
    )
    assert missing.status_code == 404
```

> `client` fixture 的 `get_current_user` override 在用例内被覆盖后，fixture 收尾会统一 pop；不要在同一用例末尾手动 pop 后再请求。

- [ ] **Step 2: 运行并确认失败**

Run: `cd backend && uv run pytest tests/test_analytics.py -q -k import_profile`
Expected: FAIL（404 / 表不存在）。

- [ ] **Step 3: 模型**

`backend/app/models/analytics.py`：导入加 `Boolean`，文件末尾追加：

```python
class AnalyticsImportProfile(TenantScoped):
    __tablename__ = "analytics_import_profiles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "platform",
            "name",
            name="uq_analytics_import_profiles_tenant_platform_name",
        ),
    )

    name: Mapped[str] = mapped_column(String(50))
    platform: Mapped[str] = mapped_column(String(32))
    mappings: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
```

- [ ] **Step 4: 迁移**

`backend/migrations/versions/e5f6a7b8c9d2_add_analytics_import_profiles.py`：

```python
"""add analytics import profiles

Revision ID: e5f6a7b8c9d2
Revises: d4e5f6a7b8c1
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e5f6a7b8c9d2"
down_revision = "d4e5f6a7b8c1"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        "analytics_import_profiles",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("mappings", JSON, nullable=False),
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "platform",
            "name",
            name="uq_analytics_import_profiles_tenant_platform_name",
        ),
    )
    op.create_index(
        "ix_analytics_import_profiles_tenant_id",
        "analytics_import_profiles",
        ["tenant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_analytics_import_profiles_tenant_id",
        table_name="analytics_import_profiles",
    )
    op.drop_table("analytics_import_profiles")
```

- [ ] **Step 5: 映射校验**

`backend/app/services/analytics.py` 常量区追加：

```python
MAPPING_TARGETS = (
    "content_id",
    "external_id",
    "title",
    "captured_at",
    "views",
    "likes",
    "comments",
    "shares",
    "saves",
    "followers_delta",
)
_IDENTITY_TARGETS = frozenset({"content_id", "external_id", "title"})


def validate_mappings(mappings: dict) -> None:
    if not isinstance(mappings, dict) or not mappings:
        raise AppError("invalid_mappings", "映射不能为空", 422)
    unknown = [key for key in mappings if key not in MAPPING_TARGETS]
    if unknown:
        raise AppError(
            "invalid_mappings",
            f"不支持的映射目标：{'、'.join(sorted(unknown)[:5])}",
            422,
        )
    columns = []
    for column in mappings.values():
        if not isinstance(column, str) or not column.strip():
            raise AppError("invalid_mappings", "映射列名不能为空", 422)
        columns.append(column.strip())
    if len(columns) != len(set(columns)):
        raise AppError("invalid_mappings", "映射列名不能重复", 422)
    if "captured_at" not in mappings:
        raise AppError("invalid_mappings", "映射必须包含 captured_at", 422)
    if not _IDENTITY_TARGETS & set(mappings):
        raise AppError(
            "invalid_mappings",
            "映射必须包含 content_id、external_id 或 title 之一",
            422,
        )
```

- [ ] **Step 6: 模板 CRUD**

`backend/app/api/analytics.py`：

1. 导入调整：`from datetime import date, datetime`；`from pydantic import BaseModel, ConfigDict, Field, StringConstraints`；`from sqlalchemy import select, update`；`from app.models.analytics import AnalyticsImportProfile`；`from app.services.analytics import import_csv, latest_snapshots, validate_mappings`；`from app.services.audit import record_best_effort`。
2. 追加 schema：

```python
class ImportProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=50)
    platform: str = Field(min_length=1, max_length=32)
    mappings: dict[str, str]
    is_default: bool = False


class ImportProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=50)
    platform: str | None = Field(default=None, min_length=1, max_length=32)
    mappings: dict[str, str] | None = None
    is_default: bool | None = None


class ImportProfileOut(BaseModel):
    id: str
    name: str
    platform: str
    mappings: dict[str, str]
    is_default: bool
    created_at: datetime | None
```

3. 在 `_require_project` 之后追加：

```python
def _profile_out(row: AnalyticsImportProfile) -> ImportProfileOut:
    return ImportProfileOut(
        id=str(row.id),
        name=row.name,
        platform=row.platform,
        mappings={str(key): str(value) for key, value in (row.mappings or {}).items()},
        is_default=row.is_default,
        created_at=row.created_at,
    )


async def _owned_profile(
    session: AsyncSession, profile_id: uuid.UUID, tenant_id: str
) -> AnalyticsImportProfile:
    row = (
        await session.execute(
            select(AnalyticsImportProfile).where(
                AnalyticsImportProfile.id == profile_id,
                AnalyticsImportProfile.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("not_found", "导入模板不存在", 404)
    return row


async def _clear_default(
    session: AsyncSession,
    tenant_id: str,
    platform: str,
    keep_id: uuid.UUID | None = None,
) -> None:
    stmt = (
        update(AnalyticsImportProfile)
        .where(
            AnalyticsImportProfile.tenant_id == tenant_id,
            AnalyticsImportProfile.platform == platform,
            AnalyticsImportProfile.is_default.is_(True),
        )
        .values(is_default=False)
        .execution_options(synchronize_session=False)
    )
    if keep_id is not None:
        stmt = stmt.where(AnalyticsImportProfile.id != keep_id)
    await session.execute(stmt)


@router.get("/import-profiles", response_model=list[ImportProfileOut])
async def list_import_profiles(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ImportProfileOut]:
    rows = (
        await session.execute(
            select(AnalyticsImportProfile)
            .where(AnalyticsImportProfile.tenant_id == user.tenant_id)
            .order_by(
                AnalyticsImportProfile.created_at.desc(),
                AnalyticsImportProfile.id.desc(),
            )
        )
    ).scalars().all()
    return [_profile_out(row) for row in rows]


@router.post("/import-profiles", response_model=ImportProfileOut, status_code=201)
async def create_import_profile(
    payload: ImportProfileIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportProfileOut:
    validate_mappings(payload.mappings)
    row = AnalyticsImportProfile(
        tenant_id=user.tenant_id,
        name=payload.name.strip(),
        platform=payload.platform.strip(),
        mappings=payload.mappings,
        is_default=payload.is_default,
    )
    session.add(row)
    try:
        await session.flush()
        if payload.is_default:
            await _clear_default(
                session, user.tenant_id, row.platform, keep_id=row.id
            )
    except IntegrityError:
        await session.rollback()
        raise AppError(
            "import_profile_conflict", "同名模板已存在", 409
        ) from None
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.create",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(row.id),
        detail={"name": row.name, "platform": row.platform},
        request=request,
    )
    await session.refresh(row)
    return _profile_out(row)


@router.patch("/import-profiles/{profile_id}", response_model=ImportProfileOut)
async def update_import_profile(
    profile_id: uuid.UUID,
    payload: ImportProfilePatch,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportProfileOut:
    row = await _owned_profile(session, profile_id, user.tenant_id)
    if payload.mappings is not None:
        validate_mappings(payload.mappings)
        row.mappings = payload.mappings
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.platform is not None:
        row.platform = payload.platform.strip()
    if payload.is_default is not None:
        row.is_default = payload.is_default
    try:
        await session.flush()
        if row.is_default:
            await _clear_default(
                session, user.tenant_id, row.platform, keep_id=row.id
            )
    except IntegrityError:
        await session.rollback()
        raise AppError(
            "import_profile_conflict", "同名模板已存在", 409
        ) from None
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.update",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(row.id),
        detail={"name": row.name, "platform": row.platform},
        request=request,
    )
    await session.refresh(row)
    return _profile_out(row)


@router.delete("/import-profiles/{profile_id}", status_code=204)
async def delete_import_profile(
    profile_id: uuid.UUID,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    row = await _owned_profile(session, profile_id, user.tenant_id)
    name = row.name
    platform = row.platform
    await session.delete(row)
    await session.flush()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.import_profile.delete",
        actor=user,
        resource_type="analytics_import_profile",
        resource_id=str(profile_id),
        detail={"name": name, "platform": platform},
        request=request,
    )
```

4. 导入区补 `from sqlalchemy.exc import IntegrityError`。

- [ ] **Step 7: 运行并确认通过**

Run: `cd backend && uv run pytest tests/test_analytics.py -q -k import_profile`
Expected: PASS（4 个用例）。

- [ ] **Step 8: 迁移与静态检查**

Run: `cd backend && uv run alembic heads && uv run ruff check app tests`
Expected: `e5f6a7b8c9d2 (head)` 单行；ruff 无错误。

---

### Task 7: B1 映射感知导入、预览与 dry-run

**Files:**
- Modify: `backend/app/services/analytics.py:130-244`
- Modify: `backend/app/api/analytics.py:122-146`
- Test: `backend/tests/test_analytics.py`

**Interfaces:**
- Consumes: `MAPPING_TARGETS`、`validate_mappings`、`AnalyticsImportProfile`、`PublishJob`。
- Produces: `ParsedImport`；`preview_csv(session, tenant_id, data, *, profile=None) -> ParsedImport`；`import_csv(session, user, data, *, profile=None, dry_run=False)`（返回签名不变）；`POST /api/analytics/import/preview`；`POST /api/analytics/import?profile_id=&dry_run=`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_analytics.py` 追加（导入区补 `from app.models.publish import PublishJob`）：

```python
PROFILE_HEADER = "文章ID,发布日期,阅读量,点赞数"


def _profile_csv(*rows: str, header: str = PROFILE_HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


async def _create_profile(client, mappings):
    resp = await client.post(
        "/api/analytics/import-profiles",
        json={
            "name": f"映射-{uuid.uuid4().hex[:6]}",
            "platform": "wechat",
            "mappings": mappings,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _create_published_content(
    client, db_session, *, title="公众号文章", external_id="wx-001"
):
    project_id, content_id = await _create_content(client, title=title)
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=uuid.UUID(content_id),
        content_version=1,
        platform="wechat",
        status="published",
        idempotency_key=uuid.uuid4().hex,
        external_id=external_id,
    )
    db_session.add(job)
    await db_session.commit()
    return project_id, content_id


async def test_preview_does_not_write_then_import_with_profile(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {
            "content_id": "文章ID",
            "captured_at": "发布日期",
            "views": "阅读量",
            "likes": "点赞数",
        },
    )
    data = _profile_csv(f"{content_id},2026-11-01,100,5")

    preview = await client.post(
        f"/api/analytics/import/preview?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["rows_total"] == 1
    assert body["rows_valid"] == 1
    assert body["rows_invalid"] == 0
    assert body["errors"] == []
    assert body["sample"][0]["views"] == "100"
    assert await _snapshot_count(db_session) == 0

    imported = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json() == {"upserted": 1, "errors": []}


async def test_profile_resolution_by_external_id_then_title(client, db_session):
    _, content_id = await _create_published_content(
        client, db_session, title="唯一标题", external_id="wx-777"
    )
    ext_profile = await _create_profile(
        client,
        {"external_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    ext_data = _profile_csv("wx-777,2026-11-02,200")
    ext_import = await client.post(
        f"/api/analytics/import?profile_id={ext_profile}",
        files={"file": ("a.csv", ext_data, "text/csv")},
    )
    assert ext_import.json() == {"upserted": 1, "errors": []}

    title_profile = await _create_profile(
        client,
        {"title": "标题", "captured_at": "发布日期", "views": "阅读量"},
    )
    title_data = "标题,发布日期,阅读量\n唯一标题,2026-11-03,300\n".encode("utf-8")
    title_import = await client.post(
        f"/api/analytics/import?profile_id={title_profile}",
        files={"file": ("a.csv", title_data, "text/csv")},
    )
    assert title_import.json() == {"upserted": 1, "errors": []}

    overview = await _get_overview(client, (await client.get("/api/projects")).json()["items"][0]["id"])
    item = next(row for row in overview["items"] if row["content_id"] == content_id)
    assert item["views"] == 300


async def test_ambiguous_title_reports_missing_content(client):
    await _create_content(client, title="同名标题")
    await _create_content(client, title="同名标题")
    profile_id = await _create_profile(
        client,
        {"title": "标题", "captured_at": "发布日期", "views": "阅读量"},
    )
    data = "标题,发布日期,阅读量\n同名标题,2026-11-04,1\n".encode("utf-8")
    resp = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert resp.status_code == 200
    assert resp.json()["upserted"] == 0
    assert resp.json()["errors"] == ["第 2 行：找不到对应内容"]


async def test_dry_run_and_missing_mapping_column(client, db_session):
    _, content_id = await _create_content(client)
    profile_id = await _create_profile(
        client,
        {"content_id": "文章ID", "captured_at": "发布日期", "views": "阅读量"},
    )
    data = _profile_csv(f"{content_id},2026-11-05,9")

    dry = await client.post(
        f"/api/analytics/import?profile_id={profile_id}&dry_run=true",
        files={"file": ("a.csv", data, "text/csv")},
    )
    assert dry.status_code == 200
    assert dry.json() == {"upserted": 1, "errors": []}
    assert await _snapshot_count(db_session) == 0

    wrong = await client.post(
        f"/api/analytics/import?profile_id={profile_id}",
        files={"file": ("b.csv", b"ID,Date\n1,2026-11-05\n", "text/csv")},
    )
    assert wrong.status_code == 422
    assert wrong.json()["code"] == "invalid_csv"
    assert "映射列" in wrong.json()["message"]
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd backend && uv run pytest tests/test_analytics.py -q -k "profile or preview or dry_run"`
Expected: FAIL（`/import/preview` 404、profile 参数未生效）。

- [ ] **Step 3: 重写解析段**

`backend/app/services/analytics.py`：

1. 导入区补 `from dataclasses import dataclass`、`from app.models.analytics import AnalyticsSnapshot, AnalyticsImportProfile`、`from app.models.publish import PublishJob`。
2. 在 `_load_contents` 之后、`import_csv` 之前插入：

```python
@dataclass
class ParsedImport:
    rows_total: int
    rows_valid: int
    errors: list[str]
    pending: dict[tuple[uuid.UUID, str, date], dict]
    sample: list[dict[str, str]]


def _resolve_content(
    row: dict,
    *,
    contents: dict[uuid.UUID, Content],
    external: dict[str, uuid.UUID],
    titles: dict[str, uuid.UUID],
) -> Content | None:
    raw_id = (row.get("content_id") or "").strip()
    if raw_id:
        try:
            return contents.get(uuid.UUID(raw_id))
        except (ValueError, TypeError):
            return None
    external_id = (row.get("external_id") or "").strip()
    if external_id:
        target = external.get(external_id)
        if target is not None:
            return contents.get(target)
    title = (row.get("title") or "").strip()
    if title:
        target = titles.get(title)
        if target is not None:
            return contents.get(target)
    return None


async def _external_id_index(
    session: AsyncSession, tenant_id: str, rows: list[tuple[int, dict]]
) -> dict[str, uuid.UUID]:
    values: list[str] = []
    seen: set[str] = set()
    for _, row in rows:
        value = (row.get("external_id") or "").strip()
        if value and value not in seen:
            seen.add(value)
            values.append(value)
    index: dict[str, uuid.UUID] = {}
    ambiguous: set[str] = set()
    for start in range(0, len(values), CONTENT_LOOKUP_CHUNK):
        chunk = values[start : start + CONTENT_LOOKUP_CHUNK]
        found = (
            await session.execute(
                select(PublishJob.external_id, PublishJob.content_id).where(
                    PublishJob.tenant_id == tenant_id,
                    PublishJob.external_id.in_(chunk),
                )
            )
        ).all()
        for external_id, content_id in found:
            if external_id in index and index[external_id] != content_id:
                ambiguous.add(external_id)
            else:
                index[external_id] = content_id
    for external_id in ambiguous:
        index.pop(external_id, None)
    return index


async def _title_index(
    session: AsyncSession, tenant_id: str, rows: list[tuple[int, dict]]
) -> dict[str, uuid.UUID]:
    values: list[str] = []
    seen: set[str] = set()
    for _, row in rows:
        value = (row.get("title") or "").strip()
        if value and value not in seen:
            seen.add(value)
            values.append(value)
    index: dict[str, uuid.UUID] = {}
    ambiguous: set[str] = set()
    for start in range(0, len(values), CONTENT_LOOKUP_CHUNK):
        chunk = values[start : start + CONTENT_LOOKUP_CHUNK]
        found = (
            await session.execute(
                select(func.trim(Content.title), Content.id).where(
                    Content.tenant_id == tenant_id,
                    func.trim(Content.title).in_(chunk),
                )
            )
        ).all()
        for title, content_id in found:
            if title in index and index[title] != content_id:
                ambiguous.add(title)
            else:
                index[title] = content_id
    for title in ambiguous:
        index.pop(title, None)
    return index


async def _parse_csv(
    session: AsyncSession,
    tenant_id: str,
    data: bytes,
    *,
    mappings: dict[str, str] | None = None,
) -> ParsedImport:
    reader = csv.DictReader(io.StringIO(_decode(data)))
    try:
        fieldnames = [name.strip() for name in (reader.fieldnames or [])]
    except csv.Error:
        await session.rollback()
        raise AppError("invalid_csv", "CSV 格式错误", 422) from None

    if any("\x00" in name for name in fieldnames):
        raise AppError("invalid_csv", "CSV 列名包含非法字符", 422)
    duplicated = [name for name, count in Counter(fieldnames).items() if count > 1]
    if duplicated:
        shown = "、".join(duplicated[:5])
        raise AppError("invalid_csv", f"CSV 列名重复：{shown}", 422)

    expected = list(mappings.values()) if mappings else list(REQUIRED_COLUMNS)
    missing = [name for name in expected if name not in fieldnames]
    if missing:
        label = "映射列" if mappings else "必需列"
        raise AppError(
            "invalid_csv", f"CSV 缺少{label}：{'、'.join(missing)}", 422
        )
    reader.fieldnames = fieldnames

    rows: list[tuple[int, dict]] = []
    try:
        for line, row in enumerate(reader, start=2):
            rows.append((line, row))
    except csv.Error:
        await session.rollback()
        raise AppError("invalid_csv", "CSV 格式错误", 422) from None

    mapped_rows = [
        (
            line,
            {target: row.get(column) for target, column in mappings.items()},
        )
        if mappings is not None
        else (line, row)
        for line, row in rows
    ]
    by_id = await _load_contents(session, tenant_id, mapped_rows)
    by_external = (
        await _external_id_index(session, tenant_id, mapped_rows)
        if mappings and "external_id" in mappings
        else {}
    )
    by_title = (
        await _title_index(session, tenant_id, mapped_rows)
        if mappings and "title" in mappings
        else {}
    )

    errors: list[str] = []
    pending: dict[tuple[uuid.UUID, str, date], dict] = {}
    sample: list[dict[str, str]] = []
    valid = 0

    def fail(line: int, message: str) -> None:
        if len(errors) < MAX_ERRORS:
            errors.append(_error(line, message))

    for (line, row), (_, mapped) in zip(rows, mapped_rows):
        content = _resolve_content(
            mapped, contents=by_id, external=by_external, titles=by_title
        )
        if content is None:
            fail(
                line,
                "找不到对应内容" if mappings else "内容不存在或不属于当前租户",
            )
            continue

        parsed = _parse_row(mapped, content)
        if isinstance(parsed, str):
            fail(line, parsed)
            continue
        captured_at, platform, metrics = parsed
        pending[(content.id, platform, captured_at)] = {
            "tenant_id": tenant_id,
            "content_id": content.id,
            "platform": platform,
            "captured_at": captured_at,
            **metrics,
            "raw": _raw_row(row),
        }
        valid += 1
        if len(sample) < 10:
            sample.append(
                {
                    "content_id": str(content.id),
                    "platform": platform,
                    "captured_at": captured_at.isoformat(),
                    **{field: str(value) for field, value in metrics.items()},
                }
            )

    return ParsedImport(
        rows_total=len(rows),
        rows_valid=valid,
        errors=errors,
        pending=pending,
        sample=sample,
    )
```

3. `import_csv` 整体替换为：

```python
async def import_csv(
    session: AsyncSession,
    user: User,
    data: bytes,
    *,
    profile: AnalyticsImportProfile | None = None,
    dry_run: bool = False,
) -> tuple[int, list[str]]:
    mappings = profile.mappings if profile is not None else None
    parsed = await _parse_csv(session, user.tenant_id, data, mappings=mappings)
    if dry_run:
        return parsed.rows_valid, parsed.errors

    pending_rows = list(parsed.pending.values())
    try:
        for start in range(0, len(pending_rows), UPSERT_CHUNK):
            chunk = pending_rows[start : start + UPSERT_CHUNK]
            await session.execute(_upsert_statement(session, chunk))
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError("import_conflict", "数据导入冲突，请重试", 409) from None
    except (OverflowError, DataError):
        await session.rollback()
        raise AppError("invalid_data", "数据超出允许范围", 422) from None

    return parsed.rows_valid, parsed.errors


async def preview_csv(
    session: AsyncSession,
    tenant_id: str,
    data: bytes,
    *,
    profile: AnalyticsImportProfile | None = None,
) -> ParsedImport:
    mappings = profile.mappings if profile is not None else None
    return await _parse_csv(session, tenant_id, data, mappings=mappings)
```

- [ ] **Step 4: API 参数与预览端点**

`backend/app/api/analytics.py`：

1. 导入 `preview_csv`。
2. 追加 schema：

```python
class ImportPreviewOut(BaseModel):
    rows_total: int
    rows_valid: int
    rows_invalid: int
    errors: list[str]
    sample: list[dict[str, str]]
```

3. 把 `import_analytics` 的读文件部分抽成 `_read_csv`（放在 `import_analytics` 之前）：

```python
async def _read_csv(request: Request, file: UploadFile) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = 0
        if declared_size > MAX_CSV_BYTES + CONTENT_LENGTH_SLACK:
            raise AppError("file_too_large", "CSV 超过 5MB", 413)

    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_CSV_BYTES:
            raise AppError("file_too_large", "CSV 超过 5MB", 413)
        chunks.append(chunk)
    return b"".join(chunks)
```

4. `import_analytics` 替换为：

```python
@router.post("/import", response_model=ImportResult)
async def import_analytics(
    request: Request,
    file: Annotated[UploadFile, File()],
    profile_id: uuid.UUID | None = None,
    dry_run: bool = False,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportResult:
    profile = (
        await _owned_profile(session, profile_id, user.tenant_id)
        if profile_id is not None
        else None
    )
    data = await _read_csv(request, file)
    upserted, errors = await import_csv(
        session, user, data, profile=profile, dry_run=dry_run
    )
    return ImportResult(upserted=upserted, errors=errors)


@router.post("/import/preview", response_model=ImportPreviewOut)
async def preview_import(
    request: Request,
    file: Annotated[UploadFile, File()],
    profile_id: uuid.UUID | None = None,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ImportPreviewOut:
    profile = (
        await _owned_profile(session, profile_id, user.tenant_id)
        if profile_id is not None
        else None
    )
    data = await _read_csv(request, file)
    parsed = await preview_csv(session, user.tenant_id, data, profile=profile)
    return ImportPreviewOut(
        rows_total=parsed.rows_total,
        rows_valid=parsed.rows_valid,
        rows_invalid=parsed.rows_total - parsed.rows_valid,
        errors=parsed.errors,
        sample=parsed.sample,
    )
```

> `_owned_profile` 定义在 Task 6 中，位于 `_require_project` 之后；本任务的端点定义在文件更上方也能在运行时解析（模块级函数），顺序不影响。

- [ ] **Step 5: 运行并确认通过**

Run: `cd backend && uv run pytest tests/test_analytics.py -q`
Expected: 全绿（含既有导入、概览、洞察用例）。

- [ ] **Step 6: 静态检查**

Run: `cd backend && uv run ruff check app tests`
Expected: 无错误。

---

### Task 8: B1 前端导入模板与预览校验

**Files:**
- Create: `web/src/importProfiles.ts`
- Create: `web/src/__tests__/importProfiles.test.ts`
- Modify: `web/src/pages/Analytics.tsx:1-147`, `:178-254`

**Interfaces:**
- Consumes: `api`、`errorText`、`InlineError`、`useAuth().canWrite`、`platformLabel`。
- Produces: `ImportProfile`、`ImportPreview`、`MAPPING_TARGETS`、`mappingTargetLabel`、`mappingIssue`、`previewHeadline`、`parseCsvHeader`；分析页两段式导入流程。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/importProfiles.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import {
  mappingIssue,
  parseCsvHeader,
  previewHeadline,
} from "../importProfiles";

const valid = { content_id: "内容ID", captured_at: "日期", views: "阅读" };

describe("导入模板映射校验", () => {
  it("接受常见映射", () => {
    expect(mappingIssue(valid)).toBe("");
    expect(mappingIssue({ title: "标题", captured_at: "日期" })).toBe("");
  });

  it("拒绝空映射、未知目标、缺标识与重复列", () => {
    expect(mappingIssue({})).toBe("映射不能为空");
    expect(mappingIssue({ ...valid, heat: "热度" })).toContain(
      "不支持的映射目标",
    );
    expect(mappingIssue({ views: "阅读", captured_at: "日期" })).toContain(
      "内容 ID",
    );
    expect(mappingIssue({ content_id: "ID", views: "阅读" })).toContain("日期");
    expect(
      mappingIssue({ content_id: "列", title: "列", captured_at: "日期" }),
    ).toContain("不能重复");
  });
});

describe("CSV 表头解析", () => {
  it("去掉 BOM、支持引号与空单元格", () => {
    expect(parseCsvHeader("\uFEFF内容ID,日期,\"阅读 量\"\r\n1,2,3")).toEqual([
      "内容ID",
      "日期",
      "阅读 量",
    ]);
    expect(parseCsvHeader('a,"b""c",')).toEqual(["a", 'b"c']);
  });
});

describe("预览摘要", () => {
  it("空表与有数据两种文案", () => {
    expect(
      previewHeadline({
        rows_total: 0,
        rows_valid: 0,
        rows_invalid: 0,
        errors: [],
        sample: [],
      }),
    ).toBe("CSV 没有数据行");
    expect(
      previewHeadline({
        rows_total: 3,
        rows_valid: 2,
        rows_invalid: 1,
        errors: ["x"],
        sample: [],
      }),
    ).toBe("共 3 行，可导入 2 行，问题 1 行");
  });
});
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd web && npm test -- --run src/__tests__/importProfiles.test.ts`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 纯函数模块**

`web/src/importProfiles.ts`：

```ts
export interface ImportProfile {
  id: string;
  name: string;
  platform: string;
  mappings: Record<string, string>;
  is_default: boolean;
  created_at: string | null;
}

export interface ImportPreview {
  rows_total: number;
  rows_valid: number;
  rows_invalid: number;
  errors: string[];
  sample: Record<string, string>[];
}

export const MAPPING_TARGETS = [
  "content_id",
  "external_id",
  "title",
  "captured_at",
  "views",
  "likes",
  "comments",
  "shares",
  "saves",
  "followers_delta",
] as const;

export type MappingTarget = (typeof MAPPING_TARGETS)[number];

const TARGET_LABELS: Record<MappingTarget, string> = {
  content_id: "内容 ID",
  external_id: "平台文章 ID",
  title: "标题",
  captured_at: "日期",
  views: "阅读",
  likes: "点赞",
  comments: "评论",
  shares: "转发",
  saves: "收藏",
  followers_delta: "涨粉",
};

const IDENTITY_TARGETS: MappingTarget[] = ["content_id", "external_id", "title"];

export function mappingTargetLabel(target: string): string {
  return TARGET_LABELS[target as MappingTarget] ?? target;
}

export function mappingIssue(mappings: Record<string, string>): string {
  const targets = Object.keys(mappings);
  if (targets.length === 0) return "映射不能为空";
  const unknown = targets.filter(
    (target) => !(MAPPING_TARGETS as readonly string[]).includes(target),
  );
  if (unknown.length > 0) return `不支持的映射目标：${unknown.join("、")}`;
  const columns = targets.map((target) => (mappings[target] ?? "").trim());
  if (columns.some((column) => column === "")) return "映射列名不能为空";
  if (new Set(columns).size !== columns.length) return "映射列名不能重复";
  if (!targets.includes("captured_at")) return "映射必须包含日期";
  if (!IDENTITY_TARGETS.some((target) => targets.includes(target))) {
    return "映射必须包含内容 ID、平台文章 ID 或标题之一";
  }
  return "";
}

export function previewHeadline(preview: ImportPreview): string {
  if (preview.rows_total === 0) return "CSV 没有数据行";
  return `共 ${preview.rows_total} 行，可导入 ${preview.rows_valid} 行，问题 ${preview.rows_invalid} 行`;
}

export function parseCsvHeader(text: string): string[] {
  const firstLine = (text.split(/\r?\n/, 1)[0] ?? "").replace(/^\uFEFF/, "");
  const cells: string[] = [];
  let current = "";
  let quoted = false;
  for (let index = 0; index < firstLine.length; index += 1) {
    const char = firstLine[index];
    if (quoted) {
      if (char === '"') {
        if (firstLine[index + 1] === '"') {
          current += '"';
          index += 1;
        } else {
          quoted = false;
        }
      } else {
        current += char;
      }
    } else if (char === '"') {
      quoted = true;
    } else if (char === ",") {
      cells.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  cells.push(current.trim());
  return cells.filter((cell) => cell !== "");
}
```

- [ ] **Step 4: 运行并确认通过**

Run: `cd web && npm test -- --run src/__tests__/importProfiles.test.ts`
Expected: PASS。

- [ ] **Step 5: 页面状态与请求**

`web/src/pages/Analytics.tsx`：

1. 导入：

```tsx
import {
  MAPPING_TARGETS,
  mappingIssue,
  mappingTargetLabel,
  parseCsvHeader,
  previewHeadline,
  type ImportPreview,
  type ImportProfile,
} from "../importProfiles";
```

2. 组件内新增状态：

```tsx
  const [profileId, setProfileId] = useState("");
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [headers, setHeaders] = useState<string[]>([]);
  const [draftName, setDraftName] = useState("");
  const [draftMappings, setDraftMappings] = useState<Record<string, string>>(
    {},
  );

  const profiles = useQuery({
    queryKey: ["analytics", "import-profiles"],
    queryFn: () => api<ImportProfile[]>("/analytics/import-profiles"),
  });
```

3. `importCsv` mutation 改为带 `profile_id`，并在成功后清预览：

```tsx
  const importCsv = useMutation({
    mutationFn: (selected: File) => {
      const formData = new FormData();
      formData.append("file", selected);
      const query = profileId
        ? `?profile_id=${encodeURIComponent(profileId)}`
        : "";
      return api<ImportResult>(`/analytics/import${query}`, {
        method: "POST",
        body: formData,
      });
    },
    onSuccess: (result) => {
      setPreview(null);
      qc.invalidateQueries({ queryKey: ["analytics"] });
      setImportNotice({
        kind: result.errors.length > 0 ? "warn" : "ok",
        text: `导入成功 ${result.upserted} 行，失败 ${result.errors.length} 行`,
      });
    },
    onError: (err) =>
      setImportNotice({ kind: "error", text: errorText(err) }),
  });
```

4. 新增两个 mutation：

```tsx
  const previewCsv = useMutation({
    mutationFn: (selected: File) => {
      const formData = new FormData();
      formData.append("file", selected);
      const query = profileId
        ? `?profile_id=${encodeURIComponent(profileId)}`
        : "";
      return api<ImportPreview>(`/analytics/import/preview${query}`, {
        method: "POST",
        body: formData,
      });
    },
    onSuccess: (result) => {
      setImportNotice(null);
      setPreview(result);
    },
    onError: (err) => {
      setPreview(null);
      setImportNotice({ kind: "error", text: errorText(err) });
    },
  });

  const saveProfile = useMutation({
    mutationFn: () =>
      api<ImportProfile>("/analytics/import-profiles", {
        method: "POST",
        body: JSON.stringify({
          name: draftName.trim(),
          platform: "wechat",
          mappings: draftMappings,
        }),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["analytics", "import-profiles"] });
      setDraftName("");
      setImportNotice({ kind: "ok", text: "已保存导入模板" });
    },
    onError: (err) =>
      setImportNotice({ kind: "error", text: errorText(err) }),
  });
```

5. `chooseFile` 改为同时读表头并预填映射：

```tsx
  async function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0] ?? null;
    event.target.value = "";
    importCsv.reset();
    previewCsv.reset();
    setImportNotice(null);
    setPreview(null);
    setFile(selected);
    if (!selected) {
      setHeaders([]);
      return;
    }
    const text = await selected.text();
    const parsed = parseCsvHeader(text);
    setHeaders(parsed);
    const guess: Record<string, string> = {};
    for (const target of MAPPING_TARGETS) {
      if (parsed.includes(target)) guess[target] = target;
    }
    setDraftMappings(guess);
  }
```

6. 新增两个提交函数：

```tsx
  function submitPreview() {
    if (!file) {
      setImportNotice({ kind: "error", text: "请选择 CSV 文件" });
      return;
    }
    if (file.size > MAX_CSV_BYTES) {
      setImportNotice({ kind: "error", text: "CSV 不能超过 5MB" });
      return;
    }
    previewCsv.mutate(file);
  }

  function submitProfile() {
    if (!draftName.trim()) {
      setImportNotice({ kind: "error", text: "请填写模板名称" });
      return;
    }
    const issue = mappingIssue(draftMappings);
    if (issue) {
      setImportNotice({ kind: "error", text: issue });
      return;
    }
    saveProfile.mutate();
  }
```

- [ ] **Step 6: 页面结构**

1. 导入卡片（`grid ... md:grid-cols-2`）改为 `md:grid-cols-3`，第二列前加模板选择：

```tsx
        <label className="min-w-0 space-y-1 text-sm text-ink-500">
          <span>导入模板</span>
          <select
            className="input text-ink-900"
            value={profileId}
            onChange={(e) => {
              setProfileId(e.target.value);
              setPreview(null);
            }}
            disabled={!canWrite}
          >
            <option value="">不使用模板（标准表头）</option>
            {(profiles.data ?? []).map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.name} · {platformLabel(profile.platform)}
              </option>
            ))}
          </select>
        </label>
```

2. 按钮行改为三个按钮：

```tsx
            <button
              type="button"
              className="btn-secondary"
              disabled={!canWrite || !file || previewCsv.isPending}
              onClick={submitPreview}
            >
              {previewCsv.isPending ? "校验中…" : "预览校验"}
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={!canWrite || !file || importCsv.isPending}
              onClick={submitImport}
            >
              {importCsv.isPending ? "导入中…" : "确认导入"}
            </button>
```

3. `importNotice` 之后渲染预览与模板编辑卡：

```tsx
      {preview && (
        <section className="card card-pad space-y-2">
          <h2 className="text-sm font-semibold">预览校验</h2>
          <p className="text-sm text-ink-700">{previewHeadline(preview)}</p>
          {preview.errors.length > 0 && (
            <ul className="space-y-1 text-xs text-coral-600">
              {preview.errors.slice(0, 10).map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
          )}
          {preview.sample.length > 0 && (
            <div className="overflow-x-auto">
              <table className="min-w-full text-xs">
                <thead>
                  <tr className="text-left text-ink-500">
                    <th className="py-1 pr-3">内容</th>
                    <th className="py-1 pr-3">平台</th>
                    <th className="py-1 pr-3">日期</th>
                    <th className="py-1 pr-3">阅读</th>
                    <th className="py-1">点赞</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.sample.map((row) => (
                    <tr key={`${row.content_id}-${row.captured_at}`} className="border-t border-line">
                      <td className="py-1 pr-3">{row.content_id.slice(0, 8)}</td>
                      <td className="py-1 pr-3">{platformLabel(row.platform)}</td>
                      <td className="py-1 pr-3">{row.captured_at}</td>
                      <td className="py-1 pr-3">{row.views}</td>
                      <td className="py-1">{row.likes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {canWrite && headers.length > 0 && (
        <section className="card card-pad space-y-3">
          <h2 className="text-sm font-semibold">存为导入模板</h2>
          <p className="text-xs text-ink-500">
            CSV 表头：{headers.join("、")}
          </p>
          <label className="block space-y-1 text-sm text-ink-500">
            <span>模板名称</span>
            <input
              className="input text-ink-900"
              maxLength={50}
              value={draftName}
              onChange={(e) => setDraftName(e.target.value)}
            />
          </label>
          <div className="grid gap-2 md:grid-cols-2">
            {MAPPING_TARGETS.map((target) => (
              <label key={target} className="space-y-1 text-sm text-ink-500">
                <span>{mappingTargetLabel(target)}</span>
                <select
                  className="input text-ink-900"
                  value={draftMappings[target] ?? ""}
                  onChange={(e) =>
                    setDraftMappings((prev) => {
                      const next = { ...prev };
                      if (e.target.value) next[target] = e.target.value;
                      else delete next[target];
                      return next;
                    })
                  }
                >
                  <option value="">不映射</option>
                  {headers.map((header) => (
                    <option key={header} value={header}>
                      {header}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <button
            type="button"
            className="btn-secondary"
            disabled={saveProfile.isPending}
            onClick={submitProfile}
          >
            {saveProfile.isPending ? "保存中…" : "保存模板"}
          </button>
        </section>
      )}
```

- [ ] **Step 7: 测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全绿，构建成功。

---

### Task 9: 文档更新与批次验收

**Files:**
- Modify: `docs/ops.md:56-67`（§2）、`:150-160`（§7）
- Modify: `docs/原生AI新媒体运营系统-开发文档.md:297-340`（4.4）、`:437-464`（5.1）、`:473-498`（6.2）

**Interfaces:**
- Consumes: 前八个任务的全部接口。
- Produces: 运维文档与开发文档同步；批次 1 验收记录。

- [ ] **Step 1: 更新 `docs/ops.md` §2**

在现有导入说明后追加：

```markdown
**导入模板**：`POST /api/analytics/import-profiles` 保存「CSV 列 → 指标字段」映射（目标仅限
`content_id|external_id|title|captured_at|views|likes|comments|shares|saves|followers_delta`，
每个平台仅一个默认模板）。携带 `profile_id` 时：

- 表头只校验映射用到的列，缺失报 `CSV 缺少映射列：…`；
- 内容解析顺序为 `content_id` → `external_id`（对应 `publish_jobs.external_id`）→ `title`（去空格精确匹配，同名歧义视为找不到），失败提示「找不到对应内容」；
- `POST /api/analytics/import/preview?profile_id=` 只校验不落库，返回 `rows_total/rows_valid/rows_invalid/errors/sample`；
- `POST /api/analytics/import?profile_id=&dry_run=true` 复用同一解析结果但不写库。
```

- [ ] **Step 2: 更新 `docs/ops.md` §7**

在「运行」条目后追加：

```markdown
- **归档**：`POST /api/workflow-runs/{id}/archive` 仅接受终态运行（`succeeded/failed/cancelled`），发起人或 admin/owner 可操作，活跃运行返回 `409 workflow_run_active`；`DELETE` 取消归档。`GET /api/workflows/{id}/runs` 默认只返回未归档运行，`include_archived=true` 可查看全部；运行详情与审计始终可读。归档不删除节点记录与结果。
- **选题清理**：运行被取消或因审批驳回而失败时，自动删除本次运行（含 agent 子运行）写入且尚未转项目的选题，并写 `topic.cleanup` 审计（detail 仅含数量与原因）。
```

- [ ] **Step 3: 更新开发文档**

1. 4.4 发布中心：补「运行归档」「导入模板」两条要点，说明归档不硬删、导入模板的解析顺序与预览接口。
2. 5.1 核心表：加 `analytics_import_profiles`（`tenant_id, name, platform, mappings, is_default`，唯一 `(tenant_id, platform, name)`）；`workflow_runs` 补 `archived_at`；`topic_ideas` 补 `source_run_id`。
3. 6.2 主要端点：加

```text
POST/DELETE /api/workflow-runs/{id}/archive
GET         /api/workflows/{id}/runs?include_archived=
GET/POST    /api/analytics/import-profiles
PATCH/DELETE/api/analytics/import-profiles/{id}
POST        /api/analytics/import/preview
POST        /api/analytics/import?profile_id=&dry_run=
```

- [ ] **Step 4: 全量后端验证**

Run: `cd backend && uv run pytest -q && uv run ruff check . && uv run alembic heads`
Expected: 全部测试通过；ruff 无错误；`e5f6a7b8c9d2 (head)` 单行。

- [ ] **Step 5: 全量前端验证**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全部测试通过；构建成功。

- [ ] **Step 6: 浏览器验收（本地）**

启动 `cd backend && uv run uvicorn app.main:app --reload` 与 `cd web && npm run dev`，逐项确认：

1. 工作流运行详情：终态运行出现「归档运行」；归档后按钮变「取消归档」并显示「已归档」；列表刷新后默认不显示该运行。
2. 发布页：断网或改错接口后再展开公众号预览 → 显示「正文加载失败，请重试」，点「重试」恢复。
3. 发布页公众号预览：在 `http://<局域网 IP>`（非安全上下文）点「复制到公众号」→ 显示「当前环境不支持自动复制」，「显示 HTML 源码」可展开并自动全选。
4. 分析页：选择「不使用模板」+ 标准 CSV → 「预览校验」显示行数 → 「确认导入」成功；选择模板 + 自定义表头 CSV → 预览读取到 `views`。
5. 分析页：上传文件后「存为导入模板」→ 保存成功并出现在模板下拉。
6. 工作流运行被驳回后，选题页不再出现该运行写入的未转项目选题（需在真实或本地构造一次 `hot_topic_launch` 驳回）。

- [ ] **Step 7: 验收对照**

逐条核对 spec §10 批次 1 验收标准：

- 工作流运行可归档且默认隐藏；
- 驳回 `hot_topic_launch` 后选题池无残留；
- 非安全上下文下复制有可用回退；
- 发布页正文失败可重试；
- 平台导出 CSV 经模板映射后预览校验并成功入库。

任何一条不满足都回到对应任务修复，不进入批次 2。

---

## 批次 1 完成定义

- 九个任务的测试与静态检查全部通过。
- 三条新迁移构成单头链：`b2c3d4e5f6a7 → c3d4e5f6a7b9 → d4e5f6a7b8c1 → e5f6a7b8c9d2`。
- 全量 pytest / ruff / vitest / build 绿。
- 浏览器六项验收通过并记录在 SDD ledger。
- 无 git 提交（由用户统一处理）。

## 后续批次衔接

- 批次 2（公众号数据回收 + 深度）：复用本批次的导入模板与预览能力做「公众号后台数据接口 → 快照」写入。
- 批次 4（发布覆盖与分发）：归档/取消语义与选题清理钩子不得被分发任务绕过；`publisher-bot` 上线时沿用同一审计与租户隔离约定。
