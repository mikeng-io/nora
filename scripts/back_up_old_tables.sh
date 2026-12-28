#!/usr/bin/env bash
# Back up a database that still holds the tables from before the graph, prove the backup by restoring
# it, and leave the proof in the database. The migration that drops those tables asks for it.
#
#   back_up_old_tables.sh --out FILE [--container NAME] [--database NAME]
#       FILE must not exist and gets the whole database; keep it outside the installation.
#       Defaults: the container nora-db-1 and the database nora.
#
# Nora may keep running: from the release before the drop on, those tables only lose rows. The restore
# runs in a container of its own without a network, and needs as much free disk as the database.
set -euo pipefail
umask 077

# The same tables as in the migration that drops them; a test compares the two.
TABLES="artifacts cognition_carry cognition_self_wake cognition_session cognition_session_close
cognition_wake cognition_wake_outcome comprehend_result comprehend_web_page consolidation_watermark
culture culture_revision dream_schedule_state event_revision event_rsvps events exchange_observation
extraction extraction_attempt extraction_claim extraction_queue fact fact_asserter fact_candidate
fact_entity fact_premise language_observation legacy_entity legacy_graph_arrival legacy_graph_refusal
legacy_memory_work_item legacy_relation legacy_relation_evidence lesson lesson_revision memo
memo_revision memory_edge memory_index_state memory_node memory_projection_queue note note_candidate
note_entity note_merge_decision note_revision notebook_entry notebook_entry_revision
presence_corridor_speed profile profile_dispute profile_line reminders rendered_claim room_exchange
room_lexeme room_portrait standing standing_commitment standing_commitment_revision standing_decision
standing_decision_revision standing_revision standing_thread standing_thread_revision stimulus
stimulus_claim stimulus_pending stimulus_retraction turn_verdict version_announcements"

refuse() { echo "REFUSED: $*" >&2; exit 1; }
usage() { sed -n '5,7p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

container=nora-db-1 database=nora out=""
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case $1 in
    --container) container=$2 ;;
    --database) database=$2 ;;
    --out) out=$2 ;;
    *) usage ;;
  esac
  shift 2
done
[ -n "$out" ] || usage
[ ! -e "$out" ] || refuse "$out exists already"
[[ $database =~ ^[a-zA-Z0-9_]+$ ]] || refuse "$database is no plain name of a database"
user=$(docker exec "$container" printenv POSTGRES_USER) || refuse "cannot read the container $container"
if command -v sha256sum > /dev/null; then sum=(sha256sum); else sum=(shasum -a 256); fi

read_from() { docker exec -i "$1" psql -U "$2" -d "$3" -X -q -At -v ON_ERROR_STOP=1; }
live() { read_from "$container" "$user" "$database"; }
values=$(for t in $TABLES; do printf "('%s')," "$t"; done)
there=$(live <<< "SELECT string_agg(t, ' ' ORDER BY t) FROM (VALUES ${values%,}) o(t)
  WHERE to_regclass('public.' || quote_ident(t)) IS NOT NULL")
[ -n "$there" ] || { echo "NOTHING TO DO: $database holds none of the tables from before the graph"; exit 0; }
counts="SELECT json_object_agg(t, n) FROM ("
for t in $there; do counts+="SELECT '$t' AS t, count(*) AS n FROM public.$t UNION ALL "; done
# Their history counts too: it can hold rows where the tables themselves are empty by now.
counts+="SELECT 'row_history', count(*) FROM public.row_history WHERE table_name = ANY('{${TABLES//[[:space:]]/,}}') ) c"
upto="SELECT coalesce(max(id), 0) FROM public.row_history"

taken=$(date -u +%Y-%m-%dT%H:%M:%SZ)
trial="nora-old-tables-$$" proved=""
cleanup() {
  docker rm -fv "$trial" > /dev/null 2>&1 || true
  [ -n "$proved" ] || rm -f "$out"
}
trap cleanup EXIT
# Bash ends on this signal without the trap above, and the restored copy would stay.
trap 'exit 141' PIPE
docker exec "$container" pg_dump -U "$user" -d "$database" -Fc > "$out"
sha=$("${sum[@]}" "$out" | cut -d ' ' -f 1)

docker run -d --name "$trial" --network none --shm-size 1g -e POSTGRES_USER=nora -e POSTGRES_DB=nora \
  -e POSTGRES_HOST_AUTH_METHOD=trust "$(docker inspect -f '{{.Config.Image}}' "$container")" > /dev/null
# The image starts a server of its own to prepare the data; only the lasting one listens on TCP.
for _ in $(seq 120); do
  if docker exec "$trial" pg_isready -q -h 127.0.0.1 -U nora; then break; fi
  sleep 1
done
docker exec -i "$trial" pg_restore -U nora -d nora --exit-on-error --no-owner --no-acl < "$out" ||
  refuse "the backup $out cannot be restored, so it proves nothing"
rows=$(read_from "$trial" nora nora <<< "$counts")
upto=$(read_from "$trial" nora nora <<< "$upto")
[ "$("${sum[@]}" "$out" | cut -d ' ' -f 1)" = "$sha" ] || refuse "$out changed while it was read"
# From here on the file stays whatever happens: the database may name it at any moment now.
proved=1

# Beside the revision, so that it stays readable when the tables are gone and names the file they are in.
live << SQL || refuse "$out is a good backup, but maybe $database has no proof of it: keep it and
  run this again with another file"
SELECT json_build_object('taken', '$taken', 'sha256', '$sha', 'rows', '$rows'::json,
                         'history_upto', $upto) AS proof \gset
COMMENT ON TABLE public.alembic_version IS :'proof';
SQL
held=$(live <<< "SELECT pg_size_pretty(sum(pg_total_relation_size(('public.' || quote_ident(t))::regclass)))
  FROM unnest(string_to_array('$there', ' ')) t")
echo "PROVED $out"
echo "sha256 $sha"
echo "$(wc -w <<< "$there" | tr -d ' ') tables hold $held in $database; the drop gives that back to the disk"
