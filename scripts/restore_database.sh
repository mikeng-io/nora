#!/usr/bin/env bash
# Restore a pg_dump into a fresh `nora` database, keeping the current one renamed aside.
#
#   restore_database.sh rehearsal --container NAME --dump FILE
#       Restores into another Postgres container. Refuses before touching anything when
#       NAME is the production container or serves the production server.
#   restore_database.sh production --confirm-production CONTAINER_ID --dump FILE
#       The operator-approved rollback. CONTAINER_ID must be the production container's
#       full Docker ID; nothing else reaches production.
#
# Production is the one running container labelled Compose project `nora`, service `db`.
# The labels are fixed here: no Compose file, project setting or environment value moves them.
set -euo pipefail

usage() {
  sed -n '4,9p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}
refuse() { echo "REFUSED: $*"; exit 1; }

mode=${1:-}
[ "$mode" = rehearsal ] || [ "$mode" = production ] || usage
shift
container="" confirm="" dump=""
while [ $# -gt 0 ]; do
  case $1 in
    --container) container=${2:-}; shift 2 ;;
    --confirm-production) confirm=${2:-}; shift 2 ;;
    --dump) dump=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
[ -r "$dump" ] || refuse "--dump names no readable file"

container_id() { docker inspect -f '{{.Id}}' "$1" 2>/dev/null || true; }
server_id() {
  docker exec "$1" psql -U nora -d postgres -XAtc \
    "SELECT system_identifier FROM pg_control_system()" 2>/dev/null || true
}
is_container_id() { [[ $1 =~ ^[0-9a-f]{64}$ ]]; }
is_server_id() { [[ $1 =~ ^[0-9]+$ ]]; }

matches=$(docker ps -q --no-trunc \
  --filter label=com.docker.compose.project=nora --filter label=com.docker.compose.service=db)
production=$matches
is_container_id "$production" ||
  refuse "cannot identify one running production db container (found: ${matches:-none})"
production_server=$(server_id "$production")
is_server_id "$production_server" || refuse "cannot read the production server's identity"

if [ "$mode" = rehearsal ]; then
  [ -n "$container" ] || usage
  target=$(container_id "$container")
  is_container_id "$target" || refuse "no container named $container"
  [ "$target" != "$production" ] || refuse "$container is the production container"
  target_server=$(server_id "$target")
  is_server_id "$target_server" || refuse "cannot read the server identity of $container"
  # A physical copy of production shares its identity: a rehearsal never writes to one.
  [ "$target_server" != "$production_server" ] ||
    refuse "$container serves the production server or a physical copy of it"
else
  [ -n "$confirm" ] || refuse "a production restore needs --confirm-production <production container ID>"
  [ "$confirm" = "$production" ] || refuse "$confirm is not the production container ID"
  target=$production
fi
DB=(docker exec -i "$target")

want=$("${DB[@]}" pg_restore --data-only --table=alembic_version --file=- < "$dump" \
  | awk '/^COPY /{on=1; next} /^\\\.$/{on=0} on' | sort | paste -sd, -)
[ -n "$want" ] || refuse "no alembic revision in the dump"
count_nora() {
  local n
  n=$("${DB[@]}" psql -U nora -d postgres -XAtc "SELECT count(*) FROM pg_database WHERE datname = 'nora'")
  [[ $n =~ ^[01]$ ]] || { echo "FAILED: cannot count databases named nora" >&2; exit 1; }
  echo "$n"
}
kept="no database was replaced"
present=$(count_nora)
if [ "$present" = 1 ]; then
  aside="nora_before_restore_$(date +%Y%m%d%H%M%S)"
  # Fails while any session holds `nora`: every writer must be stopped first.
  "${DB[@]}" psql -U nora -d postgres -X -v ON_ERROR_STOP=1 -c "ALTER DATABASE nora RENAME TO $aside"
  kept="the replaced database is kept as $aside"
fi
left=$(count_nora)
[ "$left" = 0 ] || refuse "a database named nora still exists"
"${DB[@]}" createdb -U nora nora
# Serial index builds: a parallel build can exhaust the container's 64 MB /dev/shm.
"${DB[@]}" env PGOPTIONS="-c max_parallel_maintenance_workers=0" \
  pg_restore -U nora -d nora --exit-on-error --no-owner < "$dump"
got=$("${DB[@]}" psql -U nora -d nora -XAtc \
  "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version")
[ "$got" = "$want" ] || { echo "FAILED: restored revision $got, dump has $want"; exit 1; }
echo "RESTORED $want into $mode; $kept"
