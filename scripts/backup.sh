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

# 先校验 KIND，避免任意 argv 值进入状态文件 / webhook JSON。
case "$KIND" in
  db|outputs) ;;
  *) echo "用法: scripts/backup.sh [db|outputs]" >&2; exit 2 ;;
esac

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
started_epoch="$(date +%s)"
target=""

log() { printf '[backup] %s %s\n' "$(date -u +%FT%TZ)" "$*"; }

mkdir -p "$BACKUP_DIR/db" "$BACKUP_DIR/outputs"
chmod 700 "$BACKUP_DIR/db" "$BACKUP_DIR/outputs"
# 顶层目录 0755：容器内 appuser(10001) 需要穿越 /backups 读取状态文件；dump 子目录仍为 0700。
chmod 755 "$BACKUP_DIR"

# 尽力而为的并发锁：按类型隔离，db 与 outputs 可并行；Linux 有 flock 时生效，macOS 自动降级。
if command -v flock >/dev/null 2>&1; then
  exec 9>"$BACKUP_DIR/.backup-$KIND.lock"
  flock -n 9 || { log "已有 $KIND 备份在运行，跳过"; exit 0; }
fi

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
  # 用 python3 生成 JSON，避免 KIND/错误码中的特殊字符破坏报文。
  local body
  body="$(KIND="$KIND" TARGET="${target:-backup}" CODE="$code" python3 -c 'import json,os;print(json.dumps({"app":"newmedia","event":"backup_failed","kind":os.environ["KIND"],"resource_id":os.environ["TARGET"],"tenant_id":"","error_code":os.environ["CODE"]}))')"
  curl -fsS --max-time 3 -X POST -H 'Content-Type: application/json' \
    --data "$body" "$url" >/dev/null || log "webhook 投递失败"
}

cleanup_tmp() { rm -f "$BACKUP_DIR/$KIND"/*.tmp.* 2>/dev/null || true; }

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
  local tmp="$target.tmp.$$"
  log "开始数据库备份 -> $target"
  "${COMPOSE[@]}" exec -T "$DB_SERVICE" \
    pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$tmp"
  local size
  size="$(wc -c < "$tmp" | tr -d ' ')"
  [[ "$size" -gt 0 ]] || { log "备份文件为空"; rm -f "$tmp"; return 1; }
  mv "$tmp" "$target"
  chmod 600 "$target"
  find "$BACKUP_DIR/db" -type f -name '*.dump' -mtime +"$DB_RETENTION_DAYS" -delete
  write_status "ok" "db" "$target" "$size" ""
  log "数据库备份完成 size=$size"
}

backup_outputs() {
  target="$BACKUP_DIR/outputs/outputs-$timestamp.tar.gz"
  local tmp="$target.tmp.$$"
  log "开始 outputs 备份 -> $target"
  "${COMPOSE[@]}" run --rm --no-deps -T worker \
    tar -czf - -C /data/outputs . > "$tmp"
  local size
  size="$(wc -c < "$tmp" | tr -d ' ')"
  [[ "$size" -gt 0 ]] || { log "备份文件为空"; rm -f "$tmp"; return 1; }
  mv "$tmp" "$target"
  chmod 600 "$target"
  find "$BACKUP_DIR/outputs" -type f -name '*.tar.gz' -mtime +"$OUTPUTS_RETENTION_DAYS" -delete
  write_status "ok" "outputs" "$target" "$size" ""
  log "outputs 备份完成 size=$size"
}

case "$KIND" in
  db) backup_db ;;
  outputs) backup_outputs ;;
  *) log "未知备份类型: $KIND"; exit 2 ;;
esac
