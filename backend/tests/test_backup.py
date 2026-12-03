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


def test_unreadable_file(tmp_path: Path):
    path = tmp_path / "last-status.json"
    path.write_bytes(b"\xff\xfe\x00")
    health = read_backup_health(path, now=NOW, max_age_hours=26)
    assert health == BackupHealth(ok=False, reason="unreadable")
