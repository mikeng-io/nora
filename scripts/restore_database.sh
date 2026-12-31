#!/usr/bin/env bash
# Restore a pg_dump into a fresh `nora` database, keeping the current one renamed aside.
#
#   restore_database.sh rehearsal --container NAME --dump FILE
#       Restores into another Postgres container. Refuses before touching anything when
#       NAME is the production container or serves the production server.
#   restore_database.sh production --confirm-production CONTAINER_ID --dump FILE [--members-asked]
#       The operator-approved rollback. CONTAINER_ID must be the production container's
#       full Docker ID; nothing else reaches production. --members-asked: [media.recognition]
#       members = "asked" is set, which some restores need and then ask for.
#
# Production is the one container, in any state, labelled Compose project `nora`, service
# `db`, and it must be running. The labels are fixed here: no Compose file, project setting
# or environment value moves them. Every read must exit 0 before its output is used.
set -euo pipefail

usage() {
  sed -n '4,11p' "$0" | sed 's/^# \{0,1\}//' >&2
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
container="" confirm="" dump="" members_asked=""
while [ $# -gt 0 ]; do
  case $1 in
    --container) container=${2:-}; shift 2 ;;
    --confirm-production) confirm=${2:-}; shift 2 ;;
    --dump) dump=${2:-}; shift 2 ;;
    --members-asked) members_asked=1; shift ;;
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

# An earlier restore that ended between its two renames left the live database under another name.
capture left_aside "the databases an earlier restore put aside" "${DB[@]}" psql -U nora -d postgres \
  -XAtc "SELECT datname FROM pg_database WHERE datname LIKE 'nora\_before\_restore\_%' ORDER BY 1 DESC LIMIT 1"
[ "$present" = 1 ] || [ -z "$left_aside" ] || refuse "there is no database named nora, but $left_aside" \
  "was put aside by a restore that did not finish. Rename it back to nora, or drop it if it is not wanted"
if [ "$present" = 1 ]; then
  capture sessions "who is connected to nora" "${DB[@]}" psql -U nora -d postgres -XAtc \
    "SELECT count(*) FROM pg_stat_activity WHERE datname = 'nora' AND backend_type = 'client backend'"
  [ "$sessions" = 0 ] || refuse "$sessions connection(s) hold nora: stop every writer first"
fi

# Whether somebody may be recognised, or their social accounts read, never goes back to an older
# answer. The answers in the database
# `$1`: in their table, in the one where a restore left them for a migration, or nowhere (empty).
answers_of() {
  local held
  capture held "whether $1 holds answers" "${DB[@]}" psql -U nora -d "$1" -XAtc \
    "SELECT string_agg('SELECT person_id, consent, state, set_by, set_at FROM ' || t, ' UNION ALL ')
     FROM unnest(ARRAY['person_consent', 'person_consent_kept']) t WHERE to_regclass(t) IS NOT NULL"
  [ -z "$held" ] ||
    echo "SELECT DISTINCT ON (person_id, consent) * FROM ($held) a ORDER BY person_id, consent, set_at DESC"
}
has_answers_table() {
  local held
  capture held "whether $1 has the table of answers" "${DB[@]}" psql -U nora -d "$1" -XAtc \
    "SELECT to_regclass('public.person_consent') IS NOT NULL"
  [ "$held" = t ]
}
# Every id with the person it belongs to now, where identities are managed.
people_in() {
  local held
  capture held "whether $1 manages identities" "${DB[@]}" psql -U nora -d "$1" -XAtc \
    "SELECT to_regclass('public.managed_alias') IS NOT NULL"
  if [ "$held" = t ]; then
    echo "SELECT former_person_id AS id, person_id AS who FROM managed_alias
      UNION SELECT person_id, person_id FROM managed_person"
  else
    echo "SELECT NULL::text AS id, NULL::text AS who WHERE false"
  fi
}
# Bring the answers of the database `$1` into `$2`. The same twice changes nothing.
# A dump from before social reading was an answer refuses it; its migration then allows the same.
both_allowed="ALTER TABLE person_consent
  DROP CONSTRAINT IF EXISTS ck_person_consent_consent, ADD CONSTRAINT ck_person_consent_consent
  CHECK (consent IN ('recognition', 'social'))"
carry_answers() {
  local given people said table=said into take
  given=$(answers_of "$1")
  people=$(people_in "$1")
  # A no counts for a person under every id. Linked after the dump, those ids are separate people
  # in it, so each of them gets the no.
  said=$("${DB[@]}" psql -U nora -d "$1" -X -v ON_ERROR_STOP=1 -c \
    "COPY (WITH people AS ($people),
      said AS (SELECT c.*, coalesce(who, c.person_id) AS who
        FROM ($given) c LEFT JOIN people ON id = c.person_id),
      refused AS (SELECT DISTINCT ON (who, consent) who, consent, set_by, set_at
        FROM said WHERE state = 'off' ORDER BY who, consent, set_at DESC)
      SELECT coalesce(id, who), consent, 'off', set_by, set_at
        FROM refused LEFT JOIN people USING (who)
      UNION SELECT person_id, consent, state, set_by, set_at FROM said
        WHERE NOT EXISTS (SELECT FROM refused r WHERE r.who = said.who AND r.consent = said.consent)
    ) TO STDOUT") || { echo "FAILED: the answers in $1 cannot be read" >&2; exit 1; }
  into="CREATE TEMP TABLE said (person_id text, consent text, state text, set_by text,
    set_at timestamptz) ON COMMIT DROP"
  has_answers_table "$2" && into="$into; $both_allowed"
  take="INSERT INTO person_consent (person_id, consent, state, set_by, set_at) SELECT * FROM said
    ON CONFLICT (person_id, consent) DO UPDATE SET state = excluded.state,
      set_by = excluded.set_by, set_at = excluded.set_at
    WHERE excluded.state = 'off' OR person_consent.set_at < excluded.set_at;"
  if ! has_answers_table "$2"; then
    # The dump is older than the answers. They wait until a migration has made their table.
    into="$into; CREATE TABLE IF NOT EXISTS person_consent_kept (person_id text NOT NULL,
      consent text NOT NULL, state text NOT NULL, set_by text NOT NULL, set_at timestamptz NOT NULL)"
    take="DELETE FROM person_consent_kept k USING said
        WHERE k.person_id = said.person_id AND k.consent = said.consent;
      INSERT INTO person_consent_kept SELECT * FROM said;"
  fi
  { echo "BEGIN; $into; COPY $table FROM STDIN;"
    [ -z "$said" ] || printf '%s\n' "$said"
    printf '%s\n' '\.' "$take COMMIT;"
  } | "${DB[@]}" psql -U nora -d "$2" -X -q -v ON_ERROR_STOP=1 -f - ||
    { echo "FAILED: the answers of $1 were not brought into $2" >&2; exit 1; }
}

# Whoever said no and has an id the dump does not know would be registered anew without it.
strangers=0 given=""
[ "$present" = 0 ] || given=$(answers_of nora)
if [ -n "$given" ]; then
  known=$("${DB[@]}" pg_restore --data-only --table=managed_person --table=managed_alias --file=- \
    < "$dump" | awk -F'\t' '
      /^COPY /{on=1; at=0; list=$0; sub(/^[^(]*\(/, "", list); sub(/\).*/, "", list)
        n=split(list, name, /, */)
        for (i=1; i<=n; i++) if (name[i] == "former_person_id" || (name[i] == "person_id" && !at)) at=i
        next}
      /^\\\.$/{on=0} on && at {print $at}') || refuse "cannot read whom the dump knows"
  people=$(people_in nora)
  capture said_no "who said no to being recognised" "${DB[@]}" psql -U nora -d nora -XAtc \
    "WITH people AS ($people), refused AS (SELECT DISTINCT who FROM people
       JOIN ($given) said ON person_id = id AND state = 'off' AND consent = 'recognition')
     SELECT id FROM people JOIN refused USING (who)"
  strangers=$(grep -Fxv -c -f <(printf '%s\n' "$known") <<< "$said_no" || true)
  [ -n "$said_no" ] || strangers=0
fi
if [ "$strangers" != 0 ] && [ -z "$members_asked" ]; then
  refuse "$strangers id(s) of people who said no to being recognised are not in the dump, so Nora would" \
    "not know their no when they are registered again. Set [media.recognition] members = \"asked\"" \
    "for Nora and the public door, keep it so, and run this again with --members-asked"
fi

# The first write follows: production and the target must still be the ones checked above.
resolve
[ "$production $target" = "$resolved" ] || refuse "production or the target changed during the run"
# Everything is made ready under another name, and `nora` is the live database until the last step.
# So a run that fails or is stopped leaves it as it was, and what it left is dropped by the next.
fresh=nora_restoring aside="" step=preparing
# Whether the databases have their new names: 1 or 0, or nothing where that cannot be read.
renamed() {
  "${DB[@]}" psql -U nora -d postgres -XAtc \
    "SELECT count(*) FROM pg_database WHERE datname = '${aside:-nora}'" || true
}
unfinished() {
  [ "$step" != finished ] || return 0
  "${DB[@]}" dropdb -U nora --if-exists --force "$fresh" >&2 || true
  if [ "$step" = preparing ] || [ "$(renamed)" = 0 ]; then
    echo "NOT RESTORED: the databases are as they were before this run" >&2
  else
    echo "NOT FINISHED: the databases may have their new names already." \
      "${aside:+If there is a $aside, it is the one that was live: put it back as nora before another run}" >&2
  fi
}
trap unfinished EXIT
"${DB[@]}" dropdb -U nora --if-exists --force "$fresh"
"${DB[@]}" createdb -U nora "$fresh"
# Serial index builds: a parallel build can exhaust the container's 64 MB /dev/shm.
"${DB[@]}" env PGOPTIONS="-c max_parallel_maintenance_workers=0" \
  pg_restore -U nora -d "$fresh" --exit-on-error --no-owner < "$dump"
capture got "the restored revision" "${DB[@]}" psql -U nora -d "$fresh" -XAtc \
  "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version"
[ "$got" = "$want" ] || { echo "FAILED: restored revision $got, dump has $want" >&2; exit 1; }

# Where the answers since the dump are gone, every one of them is a no.
answers="no answers to being recognised to carry over"
if [ -n "$given" ]; then
  carry_answers nora "$fresh"
  answers="the answers to being recognised are those of the replaced database"
  has_answers_table "$fresh" || answers="$answers, and are taken in when Nora has migrated this one"
elif ! has_answers_table "$fresh"; then
  answers="the dump is older than the answers to being recognised: keep [media.recognition] off"
elif [ "$mode" = production ] && [ "$present" = 0 ]; then
  "${DB[@]}" psql -U nora -d "$fresh" -X -q -v ON_ERROR_STOP=1 -c "
    $both_allowed;
    INSERT INTO person_consent (person_id, consent, state, set_by)
      SELECT person_id, consent, 'off', 'operator' FROM managed_person,
        (VALUES ('recognition'), ('social')) AS both_of (consent)
      ON CONFLICT DO NOTHING;
    UPDATE person_consent SET state = 'off', set_by = 'operator', set_at = clock_timestamp()
      WHERE state = 'on'"
  answers="answers given after the dump are lost, so nobody is recognised until they turn it on"
  answers="$answers, and nobody's social accounts are read until then"
fi

resolve
[ "$production $target" = "$resolved" ] || refuse "production or the target changed during the run"
kept="no database was replaced" swap="ALTER DATABASE $fresh RENAME TO nora"
if [ "$present" = 1 ]; then
  aside="nora_before_restore_$(date +%Y%m%d%H%M%S)"
  swap="ALTER DATABASE nora RENAME TO $aside; $swap"
  kept="the replaced database is kept as $aside"
fi
# Both names change or neither does. It fails while any session holds `nora`.
step=renaming
"${DB[@]}" psql -U nora -d postgres -X -q -v ON_ERROR_STOP=1 -c "BEGIN; $swap; COMMIT" ||
  [ "$(renamed)" = 1 ] || exit 1
# Nobody can write there any more, so this takes in whatever was answered while the dump was read.
[ -z "$given" ] || carry_answers "$aside" nora
step=finished
[ "$strangers" = 0 ] || answers="$answers; keep [media.recognition] members = \"asked\", because $strangers id(s) of people who said no are not in it"
echo "RESTORED $want into $mode; $kept; $answers"
