#!/usr/bin/env bash
# Refresh the eval SOURCE: a NEW clone of the deployment's database that the
# evaluation suite reads moments out of and never writes.
#
# Run ON the deploy host, beside the compose file, from a Nora checkout.
# Production (`nora`) is dumped, never opened by the suite: every case
# composes against a sandbox database cloned BESIDE the source
# (`nora.subject.sandbox.sandbox_database`), and `python -m evals` refuses a
# source whose name is not a clone's (`*_eval`).
#
# Each refresh makes an immutable clone, `<source>_<UTC date>_<time>_eval`,
# and only then points `latest-source-db` (`evals/source.py`) at it, so a run
# in flight keeps the clone it started on. Older clones beyond the newest
# NORA_EVAL_KEEP_CLONES (default 2) are dropped with their sandboxes and blank
# templates, but only while no run holds the clone's source lock and Postgres
# shows no connection to it; a clone in use is kept and named. The
# pre-versioning `nora_eval` and every other database are never touched.
#
# `pg_dump | psql` rather than `CREATE DATABASE ... TEMPLATE nora`: Postgres
# refuses to template a database with any session connected, and production
# always has one.
set -euo pipefail

CONTAINER="${NORA_DB_CONTAINER:-nora-db-1}"
USER_="${POSTGRES_USER:-nora}"
SOURCE="${NORA_PROD_DB:-nora}"
KEEP="${NORA_EVAL_KEEP_CLONES:-2}"
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

psql_() { docker exec -i "$CONTAINER" psql -U "$USER_" -v ON_ERROR_STOP=1 -d postgres -Atc "$1"; }
source_cli() { uv run --quiet python -m evals.source "$@"; }

# Runs under `evals.source exclusive`, which holds the clone's source lock alone.
drop_retired() {
  local old=$1 db
  [[ "${old}" =~ ^[a-z0-9_]+_[0-9]{8}_[0-9]{6}_eval$ ]] || {
    echo "refused: not a versioned eval clone" >&2
    return 2
  }
  if [ "$(psql_ "select count(*) from pg_stat_activity where datname = '${old}'")" != 0 ]; then
    echo "kept ${old}: Postgres shows connections to it"
    return 3
  fi
  # Without FORCE a connected database refuses the drop, so a live sandbox is never killed.
  for db in $(psql_ "select datname from pg_database where datname ~ '^${old}_(sb_[0-9a-f]{12}|blank|blank_run_[0-9]{8}T[0-9]{6}-[0-9a-f]+)\$'"); do
    if ! psql_ "drop database \"${db}\"" >/dev/null; then
      echo "kept ${old}: ${db} is in use"
      return 3
    fi
  done
  psql_ "drop database \"${old}\"" >/dev/null
}

if [ "${1:-}" = "--drop-retired" ]; then
  drop_retired "${2:-}"
  exit
fi

[[ "$SOURCE" =~ ^[a-z0-9_]+$ ]] || { echo "NORA_PROD_DB must be a plain database name" >&2; exit 2; }
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || { echo "NORA_EVAL_KEEP_CLONES must be a positive integer" >&2; exit 2; }
CLONE="${SOURCE}_$(date -u +%Y%m%d_%H%M%S)_eval"

created=0
published=0
discard_unpublished() {
  if [ "$created" = 1 ] && [ "$published" = 0 ]; then
    psql_ "drop database if exists \"${CLONE}\"" >/dev/null || true
  fi
}
trap discard_unpublished EXIT

echo "creating ${CLONE} from ${SOURCE}"
psql_ "create database \"${CLONE}\"" >/dev/null
created=1
docker exec "$CONTAINER" pg_dump -U "$USER_" --no-owner "$SOURCE" \
  | docker exec -i "$CONTAINER" psql -U "$USER_" -q -v ON_ERROR_STOP=1 -d "$CLONE" >/dev/null

# Read-back: the clone's message count, newest row and migration, so the run
# log says what moment the source was taken at. A clone that cannot answer is
# never published.
docker exec "$CONTAINER" psql -U "$USER_" -v ON_ERROR_STOP=1 -d "$CLONE" -Atc \
  "select 'messages='||count(*)||' newest_ts='||max(ts)||' alembic='||(select version_num from alembic_version) from messages"

source_cli set-pointer "$CLONE"
published=1
echo "latest eval source: ${CLONE}"

retired=$(psql_ "select datname from pg_database where datname ~ '^${SOURCE}_[0-9]{8}_[0-9]{6}_eval\$' order by datname desc offset ${KEEP}")
for old in $retired; do
  rc=0
  source_cli exclusive "$old" -- "$SELF" --drop-retired "$old" || rc=$?
  case $rc in
    0) echo "dropped ${old} and its sandboxes" ;;
    3) ;;  # the drop already said why it kept the clone
    75) echo "kept ${old}: an eval run is using it" ;;
    *) echo "kept ${old}: drop failed (rc=${rc})" ;;
  esac
done
