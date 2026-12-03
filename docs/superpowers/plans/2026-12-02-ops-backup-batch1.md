# 批次 1（运维保障）实施计划：备份、恢复演练与备份新鲜度告警

> 注：本文件是实施时快照；最终实现以 scripts/*.sh、docker-compose.yml 与 docs/ops.md 为准，实施裁决记录见 .superpowers/sdd/2026-12-02-ops-backup-batch1/progress.md。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为生产环境补齐数据库每日备份、outputs 每周备份、失败告警、备份新鲜度巡检、恢复演练脚本与运维文档（RPO 24 小时 / RTO 1 小时）。

**Architecture:** 宿主机 cron 调用 `scripts/backup.sh` 产出 dump/tar 与 `backups/last-status.json`；worker 每日定时读取该状态文件（只读挂载 `/backups`），过期或失败时走既有 `report_failure` webhook + Prometheus 计数；API 端通知中心对平台管理员展示 `ops` 类告警。恢复演练用 `scripts/restore.sh` 将 dump 还原到临时库校验 alembic head 与关键表行数后自动删除。

**Tech Stack:** Python 3.11（FastAPI/arq/pydantic-settings/pytest）、Bash + docker compose + pg_dump/pg_restore、React + vitest（通知类型扩展）。

**Spec:** `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §5.1

## Global Constraints

- 生产环境只允许 `81.70.51.191` / `/opt/newmedia`；禁止使用 `82.157.177.14`（劳务派遣项目）。
- 绝不修改 `.env`，绝不删除 Docker 卷；脚本只读取 `.env` 中的 `ALERT_WEBHOOK_URL` 单个键，且不打印其值。
- 凭据、令牌、`.env` 内容不得进入备份产物、状态文件、日志、通知或告警体。备份范围仅数据库 dump 与 `outputs` 卷。
- 备份权限：dump/归档与 `backups/db|outputs` 子目录 700/600；`backups/` 顶层 755、`last-status.json` 644（容器内 appuser 10001 只读挂载需读取状态文件，状态文件不含凭据）。保留策略：数据库 14 天、outputs 28 天（4 周）。
- 新通知类型 `ops` 仅平台管理员可见，且仅当 `BACKUP_CHECK_ENABLED=true` 时计算；开发/CI 默认关闭，compose 默认开启。
- 状态文件字段固定：`status`（ok|failed）、`kind`（db|outputs）、`file`、`size_bytes`、`duration_seconds`、`finished_at`（ISO8601，UTC）、`error`。
- 时间戳一律 UTC 存储；宿主机 cron 按宿主机时区安装，文档同时给出 Asia/Shanghai 与 UTC 两套时间。
- 后端命令一律 `cd backend && uv run ...`；前端命令在 `web/` 下执行；不得 force-push / amend。

---

### Task 1: 备份健康检查服务与配置

**Files:**
- Create: `backend/app/services/backup.py`
- Create: `backend/tests/test_backup.py`
- Modify: `backend/app/config.py:33`（在 `outputs_dir` 之后新增三个配置项）

**Interfaces:**
- Produces:
  - `app.services.backup.BackupHealth(ok: bool, reason: str, kind: str = "", finished_at: datetime | None = None, age_hours: float | None = None)`（frozen dataclass）
  - `evaluate_backup_status(raw: str | None, *, now: datetime, max_age_hours: int) -> BackupHealth`
  - `read_backup_health(path: Path, *, now: datetime, max_age_hours: int) -> BackupHealth`
  - `Settings.backup_status_path: Path = Path("/backups/last-status.json")`
  - `Settings.backup_max_age_hours: int = 26`
  - `Settings.backup_check_enabled: bool = False`
- 后续任务依赖：Task 2 的 worker cron 与通知项直接调用上述函数与配置。

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_backup.py`：

```python
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.services.backup import (
    BackupHealth,
    evaluate_backup_status,
    read_backup_health,
)

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)


def _status(**overrides) -> str:
    payload = {
        "status": "ok",
        "kind": "db",
        "file": "/opt/newmedia/backups/db/newmedia.dump",
        "size_bytes": 1024,
        "duration_seconds": 3,
        "finished_at": (NOW - timedelta(hours=1)).isoformat(),
        "error": "",
    }
    payload.update(overrides)
    return json.dumps(payload)


def test_fresh_backup_is_ok():
    health = evaluate_backup_status(_status(), now=NOW, max_age_hours=26)
    assert health.ok is True
    assert health.reason == "ok"
    assert health.kind == "db"
    assert health.age_hours == 1.0


def test_stale_backup_reports_age():
    raw = _status(finished_at=(NOW - timedelta(hours=30)).isoformat())
    health = evaluate_backup_status(raw, now=NOW, max_age_hours=26)
    assert health.ok is False
    assert health.reason == "stale"
    assert round(health.age_hours or 0, 1) == 30.0


def test_failed_status_is_not_ok():
    health = evaluate_backup_status(_status(status="failed"), now=NOW, max_age_hours=26)
    assert health.ok is False
    assert health.reason == "failed"


def test_invalid_json_is_invalid():
    health = evaluate_backup_status("not-json", now=NOW, max_age_hours=26)
    assert health.ok is False
    assert health.reason == "invalid"


def test_empty_payload_is_missing():
    assert evaluate_backup_status("", now=NOW, max_age_hours=26).reason == "missing"
    assert evaluate_backup_status(None, now=NOW, max_age_hours=26).reason == "missing"


def test_naive_timestamp_treated_as_utc():
    raw = _status(finished_at="2026-12-02T05:00:00")
    health = evaluate_backup_status(raw, now=NOW, max_age_hours=26)
    assert health.ok is True
    assert health.age_hours == 1.0


def test_missing_file(tmp_path: Path):
    health = read_backup_health(tmp_path / "last-status.json", now=NOW, max_age_hours=26)
    assert health == BackupHealth(ok=False, reason="missing")


def test_reads_file(tmp_path: Path):
    path = tmp_path / "last-status.json"
    path.write_text(_status(), encoding="utf-8")
    health = read_backup_health(path, now=NOW, max_age_hours=26)
    assert health.ok is True
```

- [ ] **Step 2: 运行测试确认失败**

```bash
cd backend && uv run pytest tests/test_backup.py -q
```

预期：`ModuleNotFoundError: No module named 'app.services.backup'`。

- [ ] **Step 3: 实现服务模块**

创建 `backend/app/services/backup.py`：

```python
"""备份新鲜度判定：只解析状态文件，不接触数据库与凭据。

状态文件由 scripts/backup.sh 写入，字段固定：
{"status": "ok|failed", "kind": "db|outputs", "file": "...",
 "size_bytes": 123, "duration_seconds": 1,
 "finished_at": "<ISO8601>", "error": ""}
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class BackupHealth:
    ok: bool
    reason: str  # ok | missing | invalid | failed | stale | unreadable
    kind: str = ""
    finished_at: datetime | None = None
    age_hours: float | None = None


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def evaluate_backup_status(
    raw: str | None, *, now: datetime, max_age_hours: int
) -> BackupHealth:
    if raw is None or not raw.strip():
        return BackupHealth(ok=False, reason="missing")
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return BackupHealth(ok=False, reason="invalid")
    if not isinstance(payload, dict):
        return BackupHealth(ok=False, reason="invalid")
    kind = str(payload.get("kind") or "")
    finished = _parse_timestamp(payload.get("finished_at"))
    if finished is None:
        return BackupHealth(ok=False, reason="invalid", kind=kind)
    age_hours = (now - finished).total_seconds() / 3600
    if str(payload.get("status") or "") != "ok":
        return BackupHealth(False, "failed", kind, finished, age_hours)
    if age_hours > max_age_hours:
        return BackupHealth(False, "stale", kind, finished, age_hours)
    return BackupHealth(True, "ok", kind, finished, age_hours)


def read_backup_health(
    path: Path, *, now: datetime, max_age_hours: int
) -> BackupHealth:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return BackupHealth(ok=False, reason="missing")
    except OSError:
        return BackupHealth(ok=False, reason="unreadable")
    return evaluate_backup_status(raw, now=now, max_age_hours=max_age_hours)
```

- [ ] **Step 4: 新增配置项**

修改 `backend/app/config.py`，在 `outputs_dir` 行之后插入：

```python
    backup_status_path: Path = Path("/backups/last-status.json")
    backup_max_age_hours: int = 26
    backup_check_enabled: bool = False
```

- [ ] **Step 5: 运行测试确认通过**

```bash
cd backend && uv run pytest tests/test_backup.py -q
cd backend && uv run ruff check app/services/backup.py tests/test_backup.py app/config.py
```

预期：8 passed，ruff 无输出。

- [ ] **Step 6: 提交**

```bash
git add backend/app/services/backup.py backend/tests/test_backup.py backend/app/config.py
git commit -m "feat(ops): add backup health evaluation"
```

---

### Task 2: worker 新鲜度巡检、失败告警与通知中心

**Files:**
- Modify: `backend/app/worker.py`（导入、`backup_freshness_check`、`cron_jobs`）
- Modify: `backend/app/services/notifications.py`
- Modify: `backend/app/api/notifications.py`
- Modify: `backend/tests/test_worker.py`
- Modify: `backend/tests/test_notifications.py`
- Modify: `web/src/notifications.ts`
- Modify: `web/src/__tests__/notifications.test.ts`

**Interfaces:**
- Consumes: Task 1 的 `read_backup_health`、`Settings.backup_*`。
- Produces:
  - `app.worker.backup_freshness_check(_ctx=None, *, now: datetime | None = None) -> dict | None`（ok → `{"status": "ok"}`；失败 → `{"status": "failed", "reason": ...}`；禁用 → `None`）
  - cron job id `backup-freshness`，每日 05:10 执行
  - 通知 kind `ops`（source `backup`，href `/settings`），仅 `include_ops=True` 时计算
  - `collect_notifications(session, tenant_id, *, include_ops: bool = False)`
  - 前端 `NotificationKind` 增加 `"ops"`，标签「运维」，source `backup` 标签「备份」

- [ ] **Step 1: 写失败测试（后端）**

在 `backend/tests/test_worker.py` 顶部补充导入：

```python
import json

from app.config import DEFAULT_TENANT_ID, get_settings
from app.worker import (  # 在原导入列表中追加 backup_freshness_check
    ...
    backup_freshness_check,
    ...
)
```

把 `test_worker_settings_wire_cron` 改为 8 个 cron（解包追加 `backup_cron`），并添加断言：

```python
    assert len(WorkerSettings.cron_jobs) == 8
    (
        publish_cron,
        schedule_cron,
        agent_cron,
        workflow_cron,
        archive_cron,
        trends_cron,
        metrics_cron,
        backup_cron,
    ) = WorkerSettings.cron_jobs
    ...
    # 每天 05:10 校验最近一次备份是否在 26 小时内
    assert backup_cron.job_id == "backup-freshness"
    assert backup_cron.coroutine is backup_freshness_check
    assert backup_cron.hour == 5
    assert backup_cron.minute == 10
```

在 `test_worker_settings_wire_cron` 之后新增：

```python
async def test_backup_freshness_check_alerts_stale(monkeypatch, tmp_path):
    stale = tmp_path / "last-status.json"
    stale.write_text(
        json.dumps(
            {
                "status": "ok",
                "kind": "db",
                "finished_at": (datetime.now(UTC) - timedelta(hours=40)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    settings = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": stale}
    )
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.report_failure", fake_report_failure)

    result = await backup_freshness_check()

    assert result == {"status": "failed", "reason": "stale"}
    assert calls and calls[0]["kind"] == "backup"
    assert calls[0]["resource_id"] == "last-status"
    assert calls[0]["error_code"] == "stale"


async def test_backup_freshness_check_skips_when_disabled(monkeypatch):
    calls: list[dict] = []

    async def fake_report_failure(**kwargs):
        calls.append(kwargs)

    settings = get_settings().model_copy(update={"backup_check_enabled": False})
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.report_failure", fake_report_failure)

    assert await backup_freshness_check() is None
    assert calls == []
```

在 `backend/tests/test_notifications.py` 两处精确 counts 断言中加入 `"ops": 0`：

```python
    assert payload["counts"] == {
        "approval": 2,
        "review": 1,
        "failure": 2,
        "topic": 0,
        "metrics_unmatched": 0,
        "trend_source": 0,
        "ops": 0,
    }
```

```python
    assert payload["counts"] == {
        "approval": 0,
        "review": 0,
        "failure": 0,
        "topic": 0,
        "metrics_unmatched": 0,
        "trend_source": 0,
        "ops": 0,
    }
```

文件末尾新增：

```python
async def test_ops_notification_requires_platform_admin_and_enabled(
    db_session, monkeypatch, tmp_path
):
    from app.config import get_settings
    from app.services import notifications

    stale = tmp_path / "last-status.json"
    stale.write_text(
        json.dumps(
            {
                "status": "ok",
                "kind": "db",
                "finished_at": "2020-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    enabled = get_settings().model_copy(
        update={"backup_check_enabled": True, "backup_status_path": stale}
    )
    monkeypatch.setattr(notifications, "get_settings", lambda: enabled)

    feed = await notifications.collect_notifications(
        db_session, DEFAULT_TENANT_ID, include_ops=True
    )
    ops = [item for item in feed["items"] if item["kind"] == "ops"]
    assert len(ops) == 1
    assert ops[0]["severity"] == "error"
    assert ops[0]["title"] == "生产备份未更新"
    assert "超过 26 小时阈值" in ops[0]["detail"]
    assert ops[0]["href"] == "/settings"
    assert feed["counts"]["ops"] == 1

    hidden = await notifications.collect_notifications(db_session, DEFAULT_TENANT_ID)
    assert hidden["counts"]["ops"] == 0

    disabled = get_settings().model_copy(
        update={"backup_check_enabled": False, "backup_status_path": stale}
    )
    monkeypatch.setattr(notifications, "get_settings", lambda: disabled)
    off = await notifications.collect_notifications(
        db_session, DEFAULT_TENANT_ID, include_ops=True
    )
    assert off["counts"]["ops"] == 0
```

- [ ] **Step 2: 运行测试确认失败**

```bash
cd backend && uv run pytest tests/test_worker.py::test_worker_settings_wire_cron tests/test_notifications.py -q
```

预期：`ImportError: cannot import name 'backup_freshness_check'`（或 cron 数量断言失败）。

- [ ] **Step 3: 实现 worker cron**

在 `backend/app/worker.py` 导入区新增：

```python
from app.services.alerts import report_failure
from app.services.backup import read_backup_health
```

在 `refresh_metrics_job` 之后、`class WorkerSettings` 之前新增：

```python
async def backup_freshness_check(
    _ctx: dict | None = None,
    *,
    now: datetime | None = None,
) -> dict | None:
    """校验最近一次备份是否在阈值内；失败只告警，不影响其他定时任务。"""
    settings = get_settings()
    if not settings.backup_check_enabled:
        return None
    moment = now or datetime.now(UTC)
    health = await asyncio.to_thread(
        read_backup_health,
        settings.backup_status_path,
        now=moment,
        max_age_hours=settings.backup_max_age_hours,
    )
    if health.ok:
        return {"status": "ok"}
    logger.warning("备份新鲜度检查未通过 reason=%s", health.reason)
    await report_failure(
        kind="backup",
        resource_id="last-status",
        tenant_id=None,
        error_code=health.reason,
    )
    return {"status": "failed", "reason": health.reason}
```

`cron_jobs` 末尾追加：

```python
        cron(backup_freshness_check, hour=5, minute=10, job_id="backup-freshness"),
```

- [ ] **Step 4: 实现通知类型与 API 透传**

在 `backend/app/services/notifications.py`：

```python
import asyncio
```

```python
from app.config import get_settings
from app.services.backup import read_backup_health
```

```python
KINDS = (
    "approval",
    "review",
    "failure",
    "topic",
    "metrics_unmatched",
    "trend_source",
    "ops",
)
```

在 `_trend_source_items` 之后新增：

```python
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
            at=health.finished_at,
        )
    ]
```

`collect_notifications` 改为：

```python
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
    items.extend(await _trend_source_items(session))
    if include_ops:
        items.extend(await _ops_items())
    items.sort(key=_sort_key, reverse=True)
    items = items[:ITEM_LIMIT]
    counts = {kind: 0 for kind in KINDS}
    for item in items:
        counts[item["kind"]] += 1
    return {"items": items, "counts": counts}
```

`backend/app/api/notifications.py` 两处调用改为：

```python
    payload = await collect_notifications(
        session, user.tenant_id, include_ops=user.is_platform_admin
    )
```

```python
    tenant_id = user.tenant_id
    include_ops = user.is_platform_admin

    async def load(read: AsyncSession) -> dict[str, Any]:
        return await collect_notifications(
            read, tenant_id, include_ops=include_ops
        )
```

- [ ] **Step 5: 前端通知类型**

`web/src/notifications.ts`：

```ts
export type NotificationKind =
  | "approval"
  | "review"
  | "failure"
  | "topic"
  | "metrics_unmatched"
  | "trend_source"
  | "ops";
```

```ts
export const EMPTY_FEED: NotificationFeed = {
  items: [],
  counts: {
    approval: 0,
    review: 0,
    failure: 0,
    topic: 0,
    metrics_unmatched: 0,
    trend_source: 0,
    ops: 0,
  },
};
```

```ts
const SOURCE_LABELS: Record<string, string> = {
  assistant: "AI 助理",
  workflow: "工作流",
  publish: "发布",
  media: "媒体",
  topic: "选题建议",
  metrics: "数据回收",
  trends: "热榜",
  backup: "备份",
};
```

```ts
const KIND_LABELS: Record<NotificationKind, string> = {
  approval: "审批",
  review: "审稿",
  failure: "失败",
  topic: "选题建议",
  metrics_unmatched: "数据回收",
  trend_source: "热榜",
  ops: "运维",
};
```

`web/src/__tests__/notifications.test.ts` 三处 counts 字面量补 `ops: 0`（两处 feed 字面量、一处 `EMPTY_FEED.counts`），并新增：

```ts
  it("labels ops kind", () => {
    expect(kindLabel("ops")).toBe("运维");
  });
```

- [ ] **Step 6: 运行测试确认通过**

```bash
cd backend && uv run pytest tests/test_worker.py tests/test_notifications.py -q
cd backend && uv run ruff check app/worker.py app/services/notifications.py app/api/notifications.py tests/test_worker.py tests/test_notifications.py
cd web && npm test -- --run src/__tests__/notifications.test.ts
```

预期：全部通过，ruff 无输出。

- [ ] **Step 7: 提交**

```bash
git add backend/app/worker.py backend/app/services/notifications.py backend/app/api/notifications.py backend/tests/test_worker.py backend/tests/test_notifications.py web/src/notifications.ts web/src/__tests__/notifications.test.ts
git commit -m "feat(ops): alert stale backups via worker cron and notifications"
```

---

### Task 3: 备份/恢复脚本与 compose 接线

**Files:**
- Create: `scripts/backup.sh`
- Create: `scripts/restore.sh`
- Create: `scripts/newmedia-backup.cron`
- Modify: `docker-compose.yml`（x-app-env 两个变量；api/worker 只读挂载）
- Modify: `.gitignore`（忽略 `backups/`）

**Interfaces:**
- Consumes: Task 1 定义的状态文件 JSON 字段；容器内 `/backups` 路径。
- Produces:
  - `scripts/backup.sh [db|outputs]`：写 `backups/<kind>/...` 与 `backups/last-status.json`；失败时退出非零并尽力投递 webhook
  - `scripts/restore.sh <dump 文件>`：还原到 `newmedia_restore_check`，校验 alembic head 与 `tenants/users/projects/contents/publish_jobs` 行数，随后删除临时库
  - compose：api/worker 挂载 `./backups:/backups:ro`，env `BACKUP_CHECK_ENABLED` 默认 true，`BACKUP_STATUS_PATH=/backups/last-status.json`

- [ ] **Step 1: 写 `scripts/backup.sh`**

```bash
#!/usr/bin/env bash
# 生产备份脚本：数据库每日、outputs 每周（由 cron 决定传入参数）。
# 只读写 backups/，不复制 .env；失败时写状态文件并尽力投递 webhook。
set -Eeuo pipefail
umask 077

KIND="${1:-db}"                                   # db | outputs
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$ROOT_DIR/backups}"
STATUS_FILE="$BACKUP_DIR/last-status.json"
DB_SERVICE="${DB_SERVICE:-db}"
DB_NAME="${DB_NAME:-newmedia}"
DB_USER="${DB_USER:-app}"
DB_RETENTION_DAYS="${DB_RETENTION_DAYS:-14}"
OUTPUTS_RETENTION_DAYS="${OUTPUTS_RETENTION_DAYS:-28}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" -f "$ROOT_DIR/docker-compose.yml")

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
started_epoch="$(date +%s)"
target=""

log() { printf '[backup] %s %s\n' "$(date -u +%FT%TZ)" "$*"; }

mkdir -p "$BACKUP_DIR/db" "$BACKUP_DIR/outputs"
chmod 700 "$BACKUP_DIR/db" "$BACKUP_DIR/outputs"
chmod 755 "$BACKUP_DIR"  # 容器 appuser(10001) 需穿越目录读取状态文件

write_status() {  # status kind file size error
  STATUS_VALUE="$1" KIND_VALUE="$2" FILE_VALUE="$3" SIZE_VALUE="$4" ERROR_VALUE="$5" \
  STATUS_FILE="$STATUS_FILE" DURATION_VALUE="$(( $(date +%s) - started_epoch ))" \
  python3 - <<'PY'
import datetime
import json
import os

payload = {
    "status": os.environ["STATUS_VALUE"],
    "kind": os.environ["KIND_VALUE"],
    "file": os.environ["FILE_VALUE"],
    "size_bytes": int(os.environ["SIZE_VALUE"] or 0),
    "duration_seconds": int(os.environ["DURATION_VALUE"]),
    "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "error": os.environ["ERROR_VALUE"],
}
# 状态文件不含凭据，固定 0644 以便容器内 10001 读取；先写临时文件再原子替换。
target = os.environ["STATUS_FILE"]
tmp = target + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
os.chmod(tmp, 0o644)
os.replace(tmp, target)
PY
}

notify_failure() {  # error_code
  local code="$1" url=""
  if [[ -n "${ALERT_WEBHOOK_URL:-}" ]]; then
    url="$ALERT_WEBHOOK_URL"
  elif [[ -f "$ENV_FILE" ]]; then
    url="$(grep -E '^ALERT_WEBHOOK_URL=' "$ENV_FILE" | tail -n1 | cut -d= -f2- || true)"
  fi
  [[ -z "$url" ]] && return 0
  curl -fsS --max-time 3 -X POST -H 'Content-Type: application/json' \
    --data "{\"app\":\"newmedia\",\"event\":\"backup_failed\",\"kind\":\"$KIND\",\"resource_id\":\"${target:-backup}\",\"tenant_id\":\"\",\"error_code\":\"$code\"}" \
    "$url" >/dev/null || log "webhook 投递失败"
}

cleanup_tmp() { rm -f "$BACKUP_DIR"/db/*.tmp "$BACKUP_DIR"/outputs/*.tmp 2>/dev/null || true; }

on_error() {
  local code=$?
  cleanup_tmp
  log "备份失败（退出码 $code）"
  write_status "failed" "$KIND" "${target:-}" 0 "备份失败（退出码 $code）" || true
  notify_failure "backup_failed" || true
  exit "$code"
}

trap on_error ERR
trap cleanup_tmp EXIT

backup_db() {
  target="$BACKUP_DIR/db/newmedia-$timestamp.dump"
  log "开始数据库备份 -> $target"
  "${COMPOSE[@]}" exec -T "$DB_SERVICE" \
    pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$target.tmp"
  mv "$target.tmp" "$target"
  chmod 600 "$target"
  local size
  size="$(wc -c < "$target" | tr -d ' ')"
  [[ "$size" -gt 0 ]] || { log "备份文件为空"; return 1; }
  find "$BACKUP_DIR/db" -type f -name '*.dump' -mtime +"$DB_RETENTION_DAYS" -delete
  write_status "ok" "db" "$target" "$size" ""
  log "数据库备份完成 size=$size"
}

backup_outputs() {
  target="$BACKUP_DIR/outputs/outputs-$timestamp.tar.gz"
  log "开始 outputs 备份 -> $target"
  "${COMPOSE[@]}" run --rm --no-deps -T worker \
    tar -czf - -C /data/outputs . > "$target.tmp"
  mv "$target.tmp" "$target"
  chmod 600 "$target"
  local size
  size="$(wc -c < "$target" | tr -d ' ')"
  [[ "$size" -gt 0 ]] || { log "备份文件为空"; return 1; }
  find "$BACKUP_DIR/outputs" -type f -name '*.tar.gz' -mtime +"$OUTPUTS_RETENTION_DAYS" -delete
  write_status "ok" "outputs" "$target" "$size" ""
  log "outputs 备份完成 size=$size"
}

case "$KIND" in
  db) backup_db ;;
  outputs) backup_outputs ;;
  *) log "未知备份类型: $KIND"; exit 2 ;;
esac
```

- [ ] **Step 2: 写 `scripts/restore.sh`**

```bash
#!/usr/bin/env bash
# 恢复演练：把 dump 还原到临时库 newmedia_restore_check，校验后自动删除。
set -Eeuo pipefail

DUMP_FILE="${1:-}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRATCH_DB="${SCRATCH_DB:-newmedia_restore_check}"
DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${DB_USER:-app}"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" -f "$ROOT_DIR/docker-compose.yml")

if [[ -z "$DUMP_FILE" || ! -f "$DUMP_FILE" ]]; then
  echo "用法: scripts/restore.sh backups/db/newmedia-<时间戳>.dump" >&2
  exit 2
fi

drop_scratch() {
  "${COMPOSE[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres \
    -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$SCRATCH_DB'" \
    >/dev/null 2>&1 || true
  "${COMPOSE[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres \
    -c "DROP DATABASE IF EXISTS \"$SCRATCH_DB\"" >/dev/null 2>&1 || true
}
trap drop_scratch EXIT

drop_scratch
"${COMPOSE[@]}" exec -T "$DB_SERVICE" createdb -U "$DB_USER" "$SCRATCH_DB"
"${COMPOSE[@]}" exec -T "$DB_SERVICE" pg_restore -U "$DB_USER" -d "$SCRATCH_DB" \
  --no-owner --no-privileges < "$DUMP_FILE"

head_rev="$("${COMPOSE[@]}" run --rm --no-deps -T migrate sh -c 'alembic heads' | awk 'NR==1{print $1}')"
db_rev="$("${COMPOSE[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$SCRATCH_DB" -tAc \
  "SELECT version_num FROM alembic_version")"
if [[ "$db_rev" != "$head_rev" ]]; then
  echo "alembic 版本不一致: dump=$db_rev head=$head_rev" >&2
  exit 1
fi

for table in tenants users projects contents publish_jobs; do
  count="$("${COMPOSE[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$SCRATCH_DB" -tAc \
    "SELECT count(*) FROM $table")"
  printf '%-14s %s\n' "$table" "$count"
done

tenants="$("${COMPOSE[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$SCRATCH_DB" -tAc \
  "SELECT count(*) FROM tenants")"
if [[ "${tenants:-0}" -lt 1 ]]; then
  echo "tenants 为空，恢复结果不可用" >&2
  exit 1
fi

echo "恢复演练通过：alembic head=$head_rev"
```

- [ ] **Step 3: 写 `scripts/newmedia-backup.cron`**

```cron
# /etc/cron.d/newmedia-backup —— 安装到宿主机并由 root 运行
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# 以下时间按 UTC 主机编排，等价 Asia/Shanghai：
#   19:40 UTC = 次日 03:40 CST；周六 20:30 UTC = 周日 04:30 CST
# 若主机时区已是 Asia/Shanghai，改用：40 3 * * * 与 30 4 * * 0
40 19 * * * root /opt/newmedia/scripts/backup.sh db >> /var/log/newmedia-backup.log 2>&1
30 20 * * 6 root /opt/newmedia/scripts/backup.sh outputs >> /var/log/newmedia-backup.log 2>&1
```

- [ ] **Step 4: 修改 `docker-compose.yml`**

`x-app-env` 中 `ALERT_WEBHOOK_URL` 之后新增：

```yaml
  BACKUP_CHECK_ENABLED: ${BACKUP_CHECK_ENABLED:-true}
  BACKUP_STATUS_PATH: /backups/last-status.json
```

`api` 与 `worker` 的 `volumes` 各追加一行：

```yaml
      - ./backups:/backups:ro
```

- [ ] **Step 5: 修改 `.gitignore`**

在 `outputs/` 之后新增：

```
backups/
```

- [ ] **Step 6: 语法检查与真实数据库备份冒烟**

```bash
bash -n scripts/backup.sh && bash -n scripts/restore.sh
chmod +x scripts/backup.sh scripts/restore.sh
./scripts/backup.sh db
python3 -c "import json;d=json.load(open('backups/last-status.json'));print(d['status'],d['kind'],d['size_bytes'])"
```

预期：状态文件 `ok db <正数>`，`backups/db/` 下出现 `.dump` 文件。恢复演练依赖 migrate 镜像，在 Task 4 构建镜像后执行。

- [ ] **Step 7: 提交**

```bash
git add scripts/backup.sh scripts/restore.sh scripts/newmedia-backup.cron docker-compose.yml .gitignore
git commit -m "feat(ops): add backup and restore scripts with compose mounts"
```

---

### Task 4: 运维文档与全量验收

**Files:**
- Create: `docs/ops.md`
- （可选）Modify: `README.md` 运维段落加一行链接 `docs/ops.md`（若 README 已有「部署/运维」小节）

**Interfaces:**
- Consumes: Task 1–3 全部产物。
- Produces: 可执行的生产上架手册（cron 安装、权限、告警配置、演练与回滚步骤）。

- [ ] **Step 1: 编写 `docs/ops.md`**

内容至少包含以下小节（命令必须与脚本实际参数一致）：

```markdown
# 运维手册：备份、恢复与告警

生产环境：81.70.51.191 /opt/newmedia（sudo docker compose，80 端口由服务器本地 override 提供）。

## 目标与指标
- RPO 24 小时：数据库每日 03:40（Asia/Shanghai）全量备份；outputs 每周日 04:30 备份。
- RTO 1 小时：按“恢复演练”流程在 1 小时内完成临时库校验与正式恢复。

## 备份内容与位置
- 数据库：backups/db/newmedia-<UTC时间戳>.dump（pg_dump -Fc）。
- outputs：backups/outputs/outputs-<UTC时间戳>.tar.gz（仅 /data/outputs 卷，不含 .env）。
- 状态：backups/last-status.json（每次执行覆盖写，字段见下）。
- 保留：数据库 14 天、outputs 28 天，超期由脚本自动删除。
- 权限：`backups/` 顶层 755、`last-status.json` 644（容器只读挂载需可读，状态文件无凭据）；`backups/db|outputs` 700，dump/归档 600。

## 首次安装（生产，需要 sudo）
```bash
cd /opt/newmedia
sudo mkdir -p backups && sudo chmod 755 backups
sudo chmod +x scripts/backup.sh scripts/restore.sh
date  # 确认主机时区；UTC 主机直接使用模板
sudo install -m 644 scripts/newmedia-backup.cron /etc/cron.d/newmedia-backup
sudo touch /var/log/newmedia-backup.log
sudo chmod 600 /var/log/newmedia-backup.log
sudo -n true && sudo /opt/newmedia/scripts/backup.sh db   # 手动跑一次
cat /opt/newmedia/backups/last-status.json
```

## 手动备份 / 查看状态
```bash
cd /opt/newmedia
sudo ./scripts/backup.sh db
sudo ./scripts/backup.sh outputs
python3 -c "import json;print(json.load(open('backups/last-status.json')))"
sudo tail -n 50 /var/log/newmedia-backup.log
```

## 恢复演练（推荐每月）
```bash
cd /opt/newmedia
sudo ./scripts/restore.sh "$(sudo ls -1 backups/db/*.dump | tail -n1)"
```
脚本会还原到 newmedia_restore_check，校验 alembic head 与 tenants/users/projects/contents/publish_jobs 行数，再自动删除临时库。

## 正式恢复（故障时）
1. 停业务写入：sudo docker compose --profile app stop api worker bot
2. 备份当前库（保留现场）：sudo ./scripts/backup.sh db
3. 重建库并导入：
   sudo docker compose exec -T db psql -U app -d postgres -c 'DROP DATABASE newmedia WITH (FORCE)'
   sudo docker compose exec -T db createdb -U app newmedia
   sudo docker compose exec -T db pg_restore -U app -d newmedia --no-owner --no-privileges < backups/db/<目标>.dump
4. 启动并验证：sudo docker compose --profile app up -d --wait；curl -fsS http://127.0.0.1:8010/health
5. 恢复演练脚本再跑一次确认版本一致。

## 告警
- 备份失败即时：backup.sh 读取 .env 的 ALERT_WEBHOOK_URL 投递 event=backup_failed（不输出任何凭据）。
- 新鲜度巡检：worker 每日 05:10 读取 /backups/last-status.json；超过 26 小时或状态非 ok 时调用 report_failure(kind=backup) 并记 newmedia_run_failures_total。
- 通知中心：平台管理员在通知铃铛看到「运维」类“生产备份未更新/失败”（需 BACKUP_CHECK_ENABLED=true，compose 默认 true）。
- 关闭巡检：BACKUP_CHECK_ENABLED=false（仅限未部署备份的环境）。

## 故障排查
| 现象 | 检查 |
| --- | --- |
| cron 未执行 | systemctl status cron；/var/log/newmedia-backup.log；cron 文件权限 644 且 root:root |
| pg_dump 失败 | docker compose ps db；数据库磁盘空间 df -h |
| outputs 备份失败 | 确认 backend 镜像存在：docker compose --profile app build worker |
| 巡检误报 | 检查 last-status.json 的 finished_at 与主机时间；确认容器挂载 ./backups:/backups:ro |
| webhook 未收到 | 检查 .env 的 ALERT_WEBHOOK_URL 是否为空；curl 手动 POST 验证网络 |
```

- [ ] **Step 2: 构建镜像、outputs 备份与恢复演练**

```bash
docker compose --profile app build migrate worker
./scripts/backup.sh outputs
python3 -c "import json;d=json.load(open('backups/last-status.json'));print(d['status'],d['kind'],d['size_bytes'])"
./scripts/restore.sh "$(ls -1 backups/db/*.dump | tail -n1)"
docker exec newmedia-db-1 psql -U app -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='newmedia_restore_check'"
```

预期：`ok outputs <正数>`；恢复脚本打印 `alembic head=e8f7a6b5c4d3` 与 5 张表行数、以「恢复演练通过」结束；最后一条查询无输出（临时库已删除）。

- [ ] **Step 3: 失败路径验收**

```bash
set +e
DB_NAME=missing_db ./scripts/backup.sh db
code=$?
set -e
echo "exit=$code"
python3 -c "import json;d=json.load(open('backups/last-status.json'));print(d['status'],d['error'])"
./scripts/backup.sh db
python3 -c "import json;d=json.load(open('backups/last-status.json'));print(d['status'])"
```

预期：第一次退出码非 0、状态 `failed`；第二次恢复 `ok`。

- [ ] **Step 4: 全量验证**

```bash
cd backend && uv run pytest -q
cd backend && uv run ruff check .
cd web && npm test -- --run
cd web && npm run build
```

预期：后端全绿（原 1599 passed/5 skipped + 新增用例）、ruff 无输出、前端 407+ 用例全绿、构建成功。

- [ ] **Step 5: 提交**

```bash
git add docs/ops.md README.md
git commit -m "docs(ops): document backup, restore and alerting runbook"
```

---

## 生产上架交接（实施完成后由用户执行/确认）

仓库内交付完成后，生产机器需要安装 cron 并跑一次手工备份（需 sudo，且当前会话没有服务器口令）：

```bash
ssh root@81.70.51.191
cd /opt/newmedia
git pull
sudo mkdir -p backups && sudo chmod 755 backups
sudo chmod +x scripts/backup.sh scripts/restore.sh
date   # UTC 主机直接用模板；CST 主机修改两行时间为 40 3 * * * / 30 4 * * 0
sudo install -m 644 scripts/newmedia-backup.cron /etc/cron.d/newmedia-backup
sudo /opt/newmedia/scripts/backup.sh db
sudo /opt/newmedia/scripts/restore.sh "$(sudo ls -1 backups/db/*.dump | tail -n1)"
sudo docker compose --profile app up -d --wait   # 应用新 env 与 mounts
```

确认项：`backups/last-status.json` 为 ok、`/var/log/newmedia-backup.log` 有记录、通知中心（平台管理员）无 ops 告警、`docker inspect newmedia-api-1 --format '{{json .Mounts}}'` 含 `/backups`。
