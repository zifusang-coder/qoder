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
        # 保留 Z 后缀归一化：不依赖 fromisoformat 的版本差异
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))  # noqa: FURB162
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
