#!/usr/bin/env bash
# 恢复演练：把 dump 还原到临时库 newmedia_restore_check，校验后自动删除。
set -Eeuo pipefail
umask 077

DUMP_FILE="${1:-}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRATCH_DB="newmedia_restore_check"
# 常量固定：该值会拼进 DDL，禁止任何环境变量覆盖，避免误删生产库。
if [[ "$SCRATCH_DB" == "newmedia" ]]; then echo "拒绝对生产库执行恢复演练" >&2; exit 3; fi
DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${DB_USER:-app}"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" -f "$ROOT_DIR/docker-compose.yml")

if [[ ! -s "$DUMP_FILE" ]]; then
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

heads_output="$("${COMPOSE[@]}" run --rm --no-deps -T migrate sh -c 'alembic heads' | awk 'NF')"
head_count="$(printf '%s\n' "$heads_output" | grep -c '[^[:space:]]' || true)"
if [[ "$head_count" -gt 1 ]]; then
  echo "alembic 存在多个 head，无法自动校验:" >&2
  printf '%s\n' "$heads_output" >&2
  exit 1
fi
head_rev="$(printf '%s\n' "$heads_output" | awk 'NR==1{print $1}')"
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
