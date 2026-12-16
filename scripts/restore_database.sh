#!/usr/bin/env bash
# Restore a pg_dump into a fresh `nora` database, keeping the current one renamed aside.
#
#   restore_database.sh rehearsal --container NAME --dump FILE [--runtime-root DIR]
#       Restores into another Postgres container. Refuses before touching anything when
#       NAME is the production server, or when the production server cannot be identified.
#   restore_database.sh production --confirm-production NAME --dump FILE [--runtime-root DIR]
#       The operator-approved rollback into the runtime Compose `db`. NAME must be that
#       container; nothing else reaches production.
#
# The production server is the one the runtime Compose `db` serves (DIR, default
# ~/workspace/nora), identified by its Postgres system identifier, not by a name or a port.
set -euo pipefail

usage() {
  sed -n '4,9p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

mode=${1:-}
[ "$mode" = rehearsal ] || [ "$mode" = production ] || usage
shift
runtime="$HOME/workspace/nora" container="" confirm="" dump=""
while [ $# -gt 0 ]; do
  case $1 in
    --container) container=${2:-}; shift 2 ;;
    --confirm-production) confirm=${2:-}; shift 2 ;;
    --dump) dump=${2:-}; shift 2 ;;
    --runtime-root) runtime=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[ -r "$dump" ] || { echo "REFUSED: --dump names no readable file"; exit 1; }

here=$(cd "$(dirname "$0")" && pwd)
PRODUCTION=(python3 "$here/secret_delivery.py" --runtime-root "$runtime" --compose-exec -T db)
server_id() { "$@" psql -U nora -d postgres -XAtc "SELECT system_identifier FROM pg_control_system()"; }
production_id=$(server_id "${PRODUCTION[@]}" 2>/dev/null) || production_id=""

if [ "$mode" = rehearsal ]; then
  [ -n "$container" ] || usage
  [ -n "$production_id" ] || {
    echo "REFUSED: cannot identify the production server through $runtime; a rehearsal never runs blind"
    exit 1
  }
  DB=(docker exec -i "$container")
  target_id=$(server_id "${DB[@]}")
  [ "$target_id" != "$production_id" ] || {
    echo "REFUSED: $container is the production server; a rehearsal restores only into another server"
    exit 1
  }
else
  [ -n "$confirm" ] || {
    echo "REFUSED: a production restore needs --confirm-production <the runtime db container>"
    exit 1
  }
  [ -n "$production_id" ] || { echo "REFUSED: cannot reach the runtime db through $runtime"; exit 1; }
  confirmed_id=$(server_id docker exec -i "$confirm" 2>/dev/null) || confirmed_id=""
  [ "$confirmed_id" = "$production_id" ] || {
    echo "REFUSED: $confirm is not the runtime db container"
    exit 1
  }
  DB=("${PRODUCTION[@]}")
fi

want=$("${DB[@]}" pg_restore --data-only --table=alembic_version --file=- < "$dump" \
  | awk '/^COPY /{on=1; next} /^\\\.$/{on=0} on' | sort | paste -sd, -)
[ -n "$want" ] || { echo "REFUSED: no alembic revision in the dump"; exit 1; }
count_nora() { "${DB[@]}" psql -U nora -d postgres -Atc "SELECT count(*) FROM pg_database WHERE datname = 'nora'"; }
kept="no database was replaced"
if [ "$(count_nora)" != 0 ]; then
  aside="nora_before_restore_$(date +%Y%m%d%H%M%S)"
  # Fails while any session holds `nora`: every writer must be stopped first.
  "${DB[@]}" psql -U nora -d postgres -v ON_ERROR_STOP=1 -c "ALTER DATABASE nora RENAME TO $aside"
  kept="the replaced database is kept as $aside"
fi
[ "$(count_nora)" = 0 ] || { echo "REFUSED: a database named nora still exists"; exit 1; }
"${DB[@]}" createdb -U nora nora
# Serial index builds: a parallel build can exhaust the container's 64 MB /dev/shm.
"${DB[@]}" env PGOPTIONS="-c max_parallel_maintenance_workers=0" \
  pg_restore -U nora -d nora --exit-on-error --no-owner < "$dump"
got=$("${DB[@]}" psql -U nora -d nora -Atc \
  "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version")
[ "$got" = "$want" ] || { echo "FAILED: restored revision $got, dump has $want"; exit 1; }
echo "RESTORED $want into $mode; $kept"
