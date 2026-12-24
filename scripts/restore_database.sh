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
# Production is the one container, in any state, labelled Compose project `nora`, service
# `db`, and it must be running. The labels are fixed here: no Compose file, project setting
# or environment value moves them. Every read must exit 0 before its output is used.
set -euo pipefail

usage() {
  sed -n '4,9p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}
refuse() { echo "REFUSED: $*" >&2; exit 1; }
# capture VAR WHAT CMD...: VAR gets CMD's output, or the run is refused when CMD fails.
capture() {
  local __var=$1 __what=$2 __out
  shift 2
  __out=$("$@") || refuse "cannot read $__what"
  printf -v "$__var" '%s' "$__out"
}
is_container_id() { [[ $1 =~ ^[0-9a-f]{64}$ ]]; }
is_server_id() { [[ $1 =~ ^[0-9]+$ ]]; }
server_id() {
  docker exec "$1" psql -U nora -d postgres -XAtc "SELECT system_identifier FROM pg_control_system()"
}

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
[ "$mode" = production ] || [ -n "$container" ] || usage

# Sets `production`, `target` and their server identities, or refuses.
resolve() {
  local running
  capture production "the containers labelled as production" docker ps -a -q --no-trunc \
    --filter label=com.docker.compose.project=nora --filter label=com.docker.compose.service=db
  is_container_id "$production" ||
    refuse "need exactly one container labelled as production, in any state (found: ${production:-none})"
  capture running "the production container's state" \
    docker inspect -f '{{.State.Running}}' "$production"
  [ "$running" = true ] || refuse "the production container is not running"
  capture production_server "the production server's identity" server_id "$production"
  is_server_id "$production_server" || refuse "the production server's identity is malformed"
  if [ "$mode" = production ]; then
    [ -n "$confirm" ] || refuse "a production restore needs --confirm-production <production container ID>"
    [ "$confirm" = "$production" ] || refuse "$confirm is not the production container ID"
    target=$production
    return
  fi
  capture target "the container $container" docker inspect -f '{{.Id}}' "$container"
  is_container_id "$target" || refuse "no container named $container"
  [ "$target" != "$production" ] || refuse "$container is the production container"
  capture target_server "the server identity of $container" server_id "$target"
  is_server_id "$target_server" || refuse "the server identity of $container is malformed"
  # A physical copy of production shares its identity: a rehearsal never writes to one.
  [ "$target_server" != "$production_server" ] ||
    refuse "$container serves the production server or a physical copy of it"
}

resolve
resolved="$production $target"
DB=(docker exec -i "$target")
count_nora() {
  capture "$1" "the count of databases named nora" "${DB[@]}" psql -U nora -d postgres -XAtc \
    "SELECT count(*) FROM pg_database WHERE datname = 'nora'"
  [[ ${!1} =~ ^[01]$ ]] || refuse "the count of databases named nora is malformed"
}

want=$("${DB[@]}" pg_restore --data-only --table=alembic_version --file=- < "$dump" \
  | awk '/^COPY /{on=1; next} /^\\\.$/{on=0} on' | sort | paste -sd, -) ||
  refuse "cannot read the dump's alembic revision"
[ -n "$want" ] || refuse "no alembic revision in the dump"
count_nora present

# The first write follows: production and the target must still be the ones checked above.
resolve
[ "$production $target" = "$resolved" ] || refuse "production or the target changed during the run"
kept="no database was replaced" aside=""
if [ "$present" = 1 ]; then
  aside="nora_before_restore_$(date +%Y%m%d%H%M%S)"
  # Fails while any session holds `nora`: every writer must be stopped first.
  "${DB[@]}" psql -U nora -d postgres -X -v ON_ERROR_STOP=1 -c "ALTER DATABASE nora RENAME TO $aside"
  kept="the replaced database is kept as $aside"
fi
count_nora left
[ "$left" = 0 ] || refuse "a database named nora still exists"
"${DB[@]}" createdb -U nora nora
# Serial index builds: a parallel build can exhaust the container's 64 MB /dev/shm.
"${DB[@]}" env PGOPTIONS="-c max_parallel_maintenance_workers=0" \
  pg_restore -U nora -d nora --exit-on-error --no-owner < "$dump"
capture got "the restored revision" "${DB[@]}" psql -U nora -d nora -XAtc \
  "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version"
[ "$got" = "$want" ] || { echo "FAILED: restored revision $got, dump has $want" >&2; exit 1; }

# Whether somebody may be recognised never goes back to an older answer: a no said after the dump
# would be lost with it. Where the answers since the dump are gone, every one of them is a no.
answers_in() {
  local held
  capture held "whether $1 holds answers" "${DB[@]}" psql -U nora -d "$1" -XAtc \
    "SELECT to_regclass('public.person_consent') IS NOT NULL"
  [ "$held" = t ]
}
answers="no answers to being recognised to carry over"
if ! answers_in nora; then
  answers="the dump is older than the answers to being recognised: keep [media.recognition] off"
elif [ -n "$aside" ] && answers_in "$aside"; then
  said=$("${DB[@]}" psql -U nora -d "$aside" -X -v ON_ERROR_STOP=1 -c \
    "COPY (SELECT person_id, consent, state, set_by, set_at FROM person_consent) TO STDOUT") ||
    { echo "FAILED: the answers in $aside cannot be read" >&2; exit 1; }
  { echo "BEGIN; CREATE TEMP TABLE said (LIKE person_consent) ON COMMIT DROP; COPY said FROM STDIN;"
    [ -z "$said" ] || printf '%s\n' "$said"
    printf '%s\n' '\.' "INSERT INTO person_consent (person_id, consent, state, set_by, set_at)
      SELECT person_id, consent, state, set_by, set_at FROM said
      ON CONFLICT (person_id, consent) DO UPDATE SET state = excluded.state,
        set_by = excluded.set_by, set_at = excluded.set_at
      WHERE person_consent.set_at < excluded.set_at; COMMIT;"
  } | "${DB[@]}" psql -U nora -d nora -X -q -v ON_ERROR_STOP=1 -f -
  answers="the answers to being recognised are those of $aside"
elif [ "$mode" = production ] && [ -z "$aside" ]; then
  "${DB[@]}" psql -U nora -d nora -X -q -v ON_ERROR_STOP=1 -c "
    INSERT INTO person_consent (person_id, consent, state, set_by)
      SELECT person_id, 'recognition', 'off', 'operator' FROM managed_person
      ON CONFLICT DO NOTHING;
    UPDATE person_consent SET state = 'off', set_by = 'operator', set_at = clock_timestamp()
      WHERE state = 'on'"
  answers="answers given after the dump are lost, so nobody is recognised until they turn it on"
fi
echo "RESTORED $want into $mode; $kept; $answers"
