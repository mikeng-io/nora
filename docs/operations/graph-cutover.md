---
class: operations
subject: the offline cutover that replaces a pre-graph production database with a copy of itself that carries the backfill's graph
owns:
  - "graph cutover: the stopped, backed-up, verified replacement of a pre-graph production database by a copy of itself that carries the backfill's graph"
  - "cutover catch-up: the joining of production's data at the stop with the graph of the finished copy, in one new database"
links:
  - {to: docs/design/cognition/storage.md, rel: uses}
  - {to: docs/operations/graph-cutover-catch-up.md, rel: uses}
  - {to: docs/operations/runbook.md, rel: uses}
tracked_by: "GitHub issue #518"
---

# Graph cutover

This procedure applies once per installation: production is at schema `0164_resource_registry`, and
a backfill has built the Cognitive Graph in a separate copy, the finished copy. The procedure takes
production's data at the stop, adds that graph to it in a new database at the release's head
revision, installs the result and starts the release that reads it.

Run it only in a maintenance window the operator has approved for a named release, source commit
and backup location. A rehearsal, a merged change or a finished backfill approves nothing.

**Nothing may start the new release against the old database.** `nora`, `presence`, `analytics`,
`signal-bridge` and `discord-bridge` each migrate to head when they start. That would carry
production past `0164_resource_registry` with an empty graph. `0165_cognitive_graph_cutover` has no
downgrade; only a backup undoes it.

## Before the window

Every line needs its evidence recorded on the tracking issue. One missing line stops the cutover.

| required | evidence |
|---|---|
| The backfill is done for every unit | the last line of each unit's checkpoint file is `done`, its cursor has reached the agreed `--until`, and no partial wake lacks a ruling. Exit code 0 is not enough: a paused or interrupted run also returns it |
| The [catch-up](#the-catch-up) has a reviewed command | its rehearsal meets the whole contract below |
| The finished copy is converted | [every comparison](#convert-the-finished-copy) shows no difference |
| The whole procedure is rehearsed | every stage timed on production-sized data, rollback included, and the operator accepts the length of the window |
| The release is built and not deployed | its bundle is selected on `deployments`; `nora-release-poll` is off |
| The installed wrapper accepts that bundle | it matches the reviewed `scripts/komodo_deploy.py`; no `release-attempt.json` is outstanding |
| The candidate settings validate | the two commands in [Settings](#settings) exit 0 with the release image |
| The host can serve the graph | the `embedder` container runs and is healthy with its model files |
| The scripts are the reviewed ones | `RELEASE_SRC` is a clean checkout of the release commit; the runtime root's copies can be older |
| There is room on the disk | free space covers the backup, every dump, the work server's three databases and a second production database |

Keep the backfill's own database untouched as the source. Only a dump of it is converted. Don't run the
backfill's `--finalize-at` on it: the catch-up settles every intention against production instead.

## Settings

Prepare candidate copies of `config.toml`, `policy.toml` and `identity.toml` outside the runtime
root, mode 0600. Apply every `BREAKING CHANGE` footer between the running version and the release:

```bash
git log "$RUNNING_SHA..$RELEASE_SHA" --format='%h %s%n%b' \
  --grep='BREAKING CHANGE'
git diff "$RUNNING_SHA" "$RELEASE_SHA" -- \
  config.example.toml policy.example.toml identity.example.toml secret.example.toml .env.example
```

The second command matters as much as the first: a removed key can be missing from the footers.
Then validate all three files with the release image. The deployment wrapper validates only
`config.toml`, so the second command is the only check of the other two before start:

```bash
check() { docker run --rm --network none --user "$(id -u):$(id -g)" \
  -v "$CANDIDATE:/candidate:ro" --entrypoint "$1" "$IMAGE" "${@:2}"; }
check /app/.venv/bin/nora config validate --config /candidate/config.toml
check /app/.venv/bin/python -c '
from pathlib import Path
from nora.persons import load_persons
from nora.policy import load_policy
load_persons(Path("/candidate/identity.toml")); load_policy(Path("/candidate/policy.toml"))'
```

`$IMAGE` is the `nora` image digest in the release's `release.json`, never a tag. Rooms, people,
units and grants must be the same before and after; only the key names and the approved values differ.
If the release needs a new value in `secret.toml` or `.env`, prepare that file the same way, in a
directory of its own: `$CANDIDATE` is mounted into containers and holds no secret.

## The catch-up

The finished copy starts from a snapshot, and production keeps writing after it. Installing the
finished copy would lose all of that. So the catch-up starts from production and adds the graph.
[Graph cutover catch-up](graph-cutover-catch-up.md) owns its steps, its rules and its proof. It is
acceptable only if the result:

- **holds production as it stood at the stop**: every row, edit, deletion, id and history version, with
  the identity tables that agree with the live `kratos` and `keto`, which the cutover never replaces;
- **holds the whole graph**, with the release's own rules applied to what production has since
  withdrawn or let expire, and every claim's support counted again by the release's tally;
- **keeps each promise once**: one open intention for each reminder obligation left after the operator's
  rulings, and nothing else that can speak first;
- **gives each input one owner**: the backfill worked it, or it waits for the live reflection loop;
- **names only files that exist** in production's storage.

A list for the operator that isn't ruled on fails the proof, and a failed proof stops the cutover.

## Convert the finished copy

The backfill's database is at the revision the backfill ran on. The catch-up reads it at head. Convert
it as soon as the backfill is done, because nothing in the window changes it.

The backfill also ran on a simulated clock, which its time defaults and its history trigger still use.
That stays behind: the catch-up takes rows from this copy, never its schema.

Use a separate work server with no network. Only clients that share its loopback can reach it.

Work in one private folder, in `bash`. Save this there as `cutover.sh`. At its top, set `IMAGE`, `CANDIDATE`,
`POSTGRES_IMAGE`, `FINISHED_DUMP` and `BUCKET`, and `PRODUCTION_DUMP` in the window. Run `source cutover.sh` in
every shell of the conversion and the window. It changes no database, so it can be sourced again at any time:

```bash
umask 077
export LC_ALL=C
WORK=nora-cutover-work
work() { docker exec -i -e PGUSER=nora -e PGOPTIONS='-c max_parallel_maintenance_workers=0' "$WORK" "$@"; }
analyze() { work psql -d "$1" -X -v ON_ERROR_STOP=1 -c ANALYZE; }
to_head() { docker run --rm --network "container:$WORK" \
  -e DATABASE_URL="postgresql+asyncpg://nora@127.0.0.1:5432/$1" \
  --entrypoint /app/.venv/bin/python "$IMAGE" -c '
import os
from nora.infra.sql.migrations_runner import run_migrations
run_migrations(os.environ["DATABASE_URL"])'; }
at_head() { test -n "$REVISION" &&
  test "$(work psql -d "$1" -XAtc "SELECT version_num FROM alembic_version")" = "$REVISION"; }
release() { docker run --rm --network "container:$WORK" --user "$(id -u):$(id -g)" \
  -e DATABASE_URL="postgresql+asyncpg://nora@127.0.0.1:5432/result" \
  -e CUTOVER_FINISHED_URL="postgresql+asyncpg://nora@127.0.0.1:5432/finished" \
  -v "$CANDIDATE:/candidate:ro" --entrypoint /app/.venv/bin/python "$IMAGE" "$@"; }
catch_up() { release -m "nora.memory.adapters.$1" "${@:2}" --config /candidate/config.toml \
  --channel-directory /candidate/channels.json; }
statistics() { release -m nora.analytics rebuild --config /candidate/config.toml; }
statistics_current() { local code
  code=$(release -c 'from nora.analytics.runner import CODE_VERSION; print(CODE_VERSION)') &&
  test "$(work psql -d result -XAtc "SELECT code_version FROM rollup_build WHERE status = 'current'
    AND NOT nora_aggregate_unavailable('', 'rollup_build', id::text)")" = "$code"; }
REVISION=$(docker run --rm --network none --entrypoint /app/.venv/bin/python "$IMAGE" -c '
from nora.infra.sql.migrations_runner import head_revision
print(head_revision())')
echo "release at ${REVISION:-UNKNOWN: the image did not answer}"
```

Every block below that is in brackets stops at its first failure and then prints its exit code.
**Only `exit 0` means that it passed.** Your shell and its definitions stay either way. Don't write `&&` or
`||` after the closing bracket: `bash` would then go on past a failure inside it.

Create the server once, then load the finished copy. The second block can be run again:

```bash
( set -euo pipefail
  docker run -d --name "$WORK" --network none --shm-size 1g -e POSTGRES_USER=nora \
    -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" "$POSTGRES_IMAGE" \
    -c fsync=off -c full_page_writes=off -c synchronous_commit=off \
    -c autovacuum_naptime=15s -c autovacuum_vacuum_threshold=2000000000 \
    -c autovacuum_vacuum_insert_threshold=-1 \
    -c maintenance_work_mem=1GB -c max_wal_size=16GB -c checkpoint_timeout=30min
  until docker exec "$WORK" pg_isready -q -h 127.0.0.1 -U nora; do sleep 1; done
); echo "exit $?"
```

```bash
( set -euo pipefail
  work dropdb --if-exists finished
  work createdb finished
  work pg_restore -d finished --exit-on-error --no-owner < "$FINISHED_DUMP"
  analyze finished
); echo "exit $?"
```

These settings give up safety after a crash for speed, which is safe here: the server is thrown away,
the dump taken from it is checked by digest and by the checks after the install, and a crash of the host
means starting the step again. The three `autovacuum` settings leave it only its `ANALYZE`: the
registration fills tables that were empty, and with stale statistics it took 32 minutes instead of 10,
while a vacuum of the large tables only keeps the disk busy. Each large load is still followed by an
`ANALYZE`, because the next step starts at once.

`$POSTGRES_IMAGE` is the `db` image in `docker-compose.yml`, by digest. `$FINISHED_DUMP` is a
`pg_dump -Fc` of the copy taken after its last backfill command. `$REVISION` is the release's head, and
`$BUCKET` is `[media.rustfs] bucket`.

Save this as `digest.sql`. It prints a row count and an order-independent content digest per table.
With `across=head` it leaves out only what the migrations after `0168_document_search` change on
purpose:

- source readings, their registrations and the history of both (`0169`). A reading someone asked to
  forget keeps its history, so that history stays in the comparison;
- the stretches of those readings, which `0224` makes from them;
- the columns those migrations add, listed under `added`;
- the platform that `0181` puts before a bare room: the seven tables under `placed` compare the full
  room on both sides;
- the search rows of a pass's own output, which `0173` deletes;
- any table without rows and any sequence never used, because a migration can add one. A table that
  loses all its rows still shows, as a line missing afterwards.

One such change still shows. `0172` keeps one row of `managed_authority_block` per person and drops
three of its columns, so a copy that holds such a block differs in that table: read it there. A
migration that changes any other row makes the comparison fail: read it, and name its change here,
before going on.

A real copy has ten million history rows and three million registrations, so each lookup per row must
be by a key that an index serves:

```sql
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SET TimeZone = 'UTC';
WITH added(tablename, columns) AS (VALUES
  ('presence_event', '{coverage}'), ('intention_verdict', '{coverage}'),
  ('presence_fixes', '{arrived_ms}'), ('claim', '{title,summary,attribute,value,sort,part_of_day,parts_checked_at,places,due,owed_by,owed_to,repeats}'),
  ('graph_stimulus', '{coverage,platform,event_kind}'),
  ('graph_stimulus_claim', '{trigger_rule,trigger_room,close_reason,deferred}'),
  ('pending_pass_stimulus', '{lost_tools,lost_room,lost_intention}'),
  ('intention', '{date_moves,event}'), ('messages', '{direct_owner}'),
  ('social_perception', '{faces}'), ('managed_operation', '{actor}'),
  ('managed_person', '{client_sign_ins_ended}'),
  ('resource_channel_observation', '{category}')
), placed(tablename, room) AS (
  SELECT unnest('{messages,graph_exchange}'::text[]), 'SELECT t.platform, t.conversation_id'
  UNION ALL
  SELECT unnest('{message_edit,message_reaction,message_delete,media_item}'::text[]),
         'SELECT m.platform, m.conversation_id FROM public.messages m WHERE m.id = t.message_id'
  UNION ALL
  SELECT 'graph_search',
         'SELECT m.platform, m.conversation_id FROM public.media_item i
            JOIN public.messages m ON m.id = i.message_id
           WHERE (i.graph_id, i.unit) = (t.graph_id, t.unit)
          UNION ALL SELECT x.platform, x.conversation_id FROM public.graph_exchange x
           WHERE (x.graph_id, x.unit) = (t.graph_id, t.unit)'
)
SELECT format(
  'SELECT %L, count(*), coalesce(sum(hashtextextended((%s)::text, 0)::numeric), 0) FROM public.%I t %s %s',
  tablename,
  CASE WHEN :'across' <> 'head' THEN 'to_jsonb(t)'
       ELSE format('(to_jsonb(t) - %L::text[])', coalesce(columns, '{}'))
         || CASE WHEN room IS NULL THEN '' ELSE format(' || jsonb_build_object(''origin_room'',
              coalesce((SELECT concat(r.platform, '':'', r.conversation_id) FROM (%s) r
                         WHERE r.conversation_id = t.origin_room), t.origin_room))', room) END END,
  tablename,
  CASE WHEN :'across' <> 'head' THEN ''
       WHEN tablename = 'registry' THEN 'WHERE t.table_name IS DISTINCT FROM ''source_health'''
       WHEN tablename = 'graph_search'
       THEN 'WHERE t.table_name IS DISTINCT FROM ''nora_pass_output'''
       WHEN tablename = 'row_history' THEN
         'WHERE (t.table_name <> ''source_health'' OR EXISTS (
              SELECT FROM public.forget_request f CROSS JOIN unnest(f.targets) x(id)
               WHERE f.state = ''live'' AND f.unit = t.image->>''unit''
                 AND x.id = t.image->>''graph_id''))
            AND t.image->>''table_name'' IS DISTINCT FROM ''source_health''
            AND NOT (t.table_name = ''registry'' AND EXISTS (
              SELECT FROM public.registry r WHERE r.table_name = ''source_health''
                 AND r.id = t.row_key->>''id'' AND r.unit = t.row_key->>''unit''))'
       ELSE '' END,
  CASE WHEN :'across' = 'head' THEN 'HAVING count(*) > 0' ELSE '' END)
  FROM pg_tables LEFT JOIN added USING (tablename) LEFT JOIN placed USING (tablename)
 WHERE schemaname = 'public'
   AND (:'across' <> 'head' OR tablename NOT IN (
         'source_health', 'source_health_stretch', 'alembic_version'))
 ORDER BY tablename
\gexec
SELECT format('SELECT ''sequence'', %L, last_value, is_called FROM public.%I %s',
              sequencename, sequencename,
              CASE WHEN :'across' = 'head' THEN 'WHERE is_called' ELSE '' END)
  FROM pg_sequences WHERE schemaname = 'public'
   AND (:'across' <> 'head' OR sequencename <> 'source_health_stretch_id_seq') ORDER BY sequencename
\gexec
```

**Convert.** `0169_source_coverage` compares every unit's readings inside its own transaction, and stops
with nothing changed when they differ or when a graph row still names a registration. If it stops, fix
the cause in code. Never delete the named rows by hand.

```bash
( set -euo pipefail
  work psql -d finished -X -v across=head < digest.sql > before.txt
  to_head finished
  at_head finished
  analyze finished
  work psql -d finished -X -v across=head < digest.sql > after.txt
  test "$(work psql -d finished -XAtc "SELECT
    (SELECT count(*) FROM presence_event WHERE coverage IS NOT NULL)
    + (SELECT count(*) FROM intention_verdict WHERE coverage IS NOT NULL)
    + (SELECT count(*) FROM graph_stimulus WHERE coverage IS NOT NULL)")" = 0
  diff before.txt after.txt
); echo "exit $?"
```

A second run would compare the converted copy with itself, so load the copy again before it.

Then compare the number of readings kept with the number of different readings:

```bash
work psql -d finished -XAt -c 'SELECT count(*), count(DISTINCT
  (source, scope, event, outcome, detail, at_ms, recorded_at)) FROM source_health'
```

The migration joins a reading's copies only when one transaction registered them, and the simulated
clock gives each copy its own time. A first number well above the second means readings were
registered on that clock. Every unit still reads the right coverage, but the table keeps the extra
rows. Record both numbers; register before the backfill's first command to avoid it.

Keep the work server for the window. Both the rehearsal and the window read this copy.

## Compare the result with production

Step 6 uses two more scripts. Neither writes.

Save this as `rows.sql`. It prints the number of rows of each table, and of each table's history, at
either revision. `0165` renames six tables, so the old names print as the new ones. It leaves out
`participation_window_state`, which `0165` drops, and `managed_authority_block`, of which `0172` keeps
one row per person.

```sql
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
CREATE TEMP VIEW renamed AS SELECT unnest(CASE WHEN to_regclass('public.registry') IS NULL THEN
  '{entity,relation,relation_evidence,memory_work_item,graph_refusal,graph_arrival}'::text[]
  ELSE '{}' END) AS old;
SELECT format('SELECT %L, count(*) FROM public.%I',
              CASE WHEN old IS NULL THEN '' ELSE 'legacy_' END || tablename, tablename)
  FROM pg_tables LEFT JOIN renamed ON old = tablename
 WHERE schemaname = 'public' AND tablename NOT IN
       ('alembic_version', 'participation_window_state', 'managed_authority_block')
\gexec
SELECT 'history of ' || CASE WHEN old IS NULL THEN '' ELSE 'legacy_' END || table_name, count(*)
  FROM public.row_history LEFT JOIN renamed ON old = table_name GROUP BY 1;
```

A table may gain rows: registration copies a social row for each unit, and the import adds what the
graph names. None may lose one. This shows that the rows are there, not that their values are: the
migrations' own tests prove those.

Save this as `files.sql`. It prints the key of each file that a message, a document, a page, a sticker,
an export, a held object, or a reminder or compute job still to run names, without the stories whose
bytes were deleted on purpose. The tables that the migrations add hold no file yet:

```sql
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SELECT DISTINCT key[1] FROM (
  SELECT regexp_matches(media_json, '[0-9a-f]{64}', 'g') FROM public.messages
  UNION ALL SELECT media FROM (SELECT ARRAY[unnest(media)] FROM public.document_revision) d(media)
  UNION ALL SELECT ARRAY[blob_key] FROM public.fetched_pages
  UNION ALL SELECT ARRAY[sha256] FROM public.sticker_index
  UNION ALL SELECT ARRAY[blob_key] FROM public.computer_exports
  UNION ALL SELECT regexp_matches(output_ref::text, '[0-9a-f]{64}', 'g') FROM public.computer_events
  UNION ALL SELECT regexp_matches(media_ref, '[0-9a-f]{64}', 'g') FROM public.social_item
  UNION ALL SELECT ARRAY[sha256] FROM public.media_objects WHERE source <> 'social'
  UNION ALL SELECT regexp_matches(payload::text, '[0-9a-f]{64}', 'g') FROM public.reminders
   WHERE state IN ('pending', 'firing')
  UNION ALL SELECT regexp_matches(payload::text, '[0-9a-f]{64}', 'g') FROM public.compute_jobs
   WHERE state IN ('pending', 'firing')
) named(key)
 WHERE key[1] ~ '^[0-9a-f]{64}$'
   AND NOT EXISTS (SELECT FROM public.blob_tombstone b WHERE b.sha256 = key[1]);
```

A key missing from storage that production already names was missing before the window: record the
number. One that only the result names came with the graph, and stops the cutover. If most of
production's files are missing, `held.txt` is wrong, not storage: read it before going on.

## Rehearse

Rehearse on isolated storage with a copy of production's backup, in the order of steps 4 to 6 of
[the window](#the-window), then
`"$RELEASE_SRC/scripts/restore_database.sh" rehearsal --container NAME --dump cutover.dump`.
Start the release image against the result with no platform credentials and no route to a bridge,
and make the [read-back](#read-back) checks that need no platform. Then rehearse the rollback.

Record the time and peak disk use of each stage. Their sum, with a margin, is the window to ask for.
Registering every row is the longest stage. If the window is too long, make that stage faster and
rehearse again. Nothing of it can be done before the stop, because the rows aren't final until then.

## The window

Hold `/tmp/nora-deploy.lock` for steps 1 to 7, as
[the deploy procedure](../../.agents/skills/nora-deploy/SKILL.md) describes, and release it before
step 8, which takes it again. Record the time and the exit code of each step. Run `source cutover.sh`
first, in every shell of the window: it also keeps the dumps and the operator's JSON, which hold private
data, closed to others. A block in brackets [passed only if it prints `exit 0`](#convert-the-finished-copy).

1. **Confirm the ground.** The releases workflow and the poller are off, no attempt is outstanding,
   and the running version and database revision are the ones rehearsed. Record the open work, and let
   the running version finish it if it can:

   ```bash
   docker exec nora-db-1 psql -U nora -d nora -XAtc "SELECT kind, state, count(*) FROM bridge_work
     WHERE state IN ('pending', 'running', 'retryable_failure') GROUP BY 1, 2 ORDER BY 1, 2"
   ```

   The new version works what is left of `ingest`, `turn`, `stimulus` and `receipt`. Four kinds it no
   longer does: it ends `memory_feed` as a retained failure, and never takes `participation`,
   `participation_fire` or `trace_debrief`, which would wait for ever and page. Step 6 cancels the open ones. A row that is `failed_retained`
   already stays as it is.
2. **Stop every writer.** Seven containers write this database: the four bridges, `nora`, `presence` and
   `analytics`. So does the host: the computer's units record events in it, and its backup timer
   fires at night. Stop by container id and unit name, because bare Compose fails on a host whose
   credentials are in `secret.toml`, and does not know the Ory containers:

   ```bash
   ( set -euo pipefail
     docker ps --no-trunc --filter label=com.docker.compose.project=nora \
       --format '{{.ID}} {{.Names}}' > running.txt
     systemctl --user list-units --state=active,activating,reloading --plain --no-legend 'nora-computer*' |
       awk '{print $1}' > units.txt
     xargs -r systemctl --user stop < units.txt
     awk '{print $1}' running.txt | xargs -r docker stop
   ); echo "exit $?"
   ```

   If it fails, stop what is left by hand from the two files. A second run would write them again without
   what is already stopped, and turning back needs the whole lists.

3. **Back up, with only storage running**: `docker start nora-db-1 nora-redis rustfs`. Confirm that
   `SELECT count(*) FROM pg_stat_activity WHERE datname = 'nora'`, asked from the `postgres` database,
   returns 0. Take the coordinated set that [the runbook](runbook.md), section 9, lists, with
   `docker exec nora-db-1 pg_dump` and `docker cp` in place of the Compose forms, and with `kratos`,
   `keto` and the cluster globals when Ory is deployed. Check the dump and the archive before
   continuing. The Redis volume and `state/` stay in place: they hold events a bridge captured before
   the stop and Nora has not finished, and the new release works them after start.
4. **Restore and migrate.** Restore the dump of step 3 in the work server twice: once as `production`, which
   is only read, and once as `result`, which is migrated to head:

   ```bash
   ( set -euo pipefail
     work dropdb --if-exists production
     work createdb production
     work pg_restore -d production --exit-on-error --no-owner < "$PRODUCTION_DUMP"
     analyze production
   ); echo "exit $?"
   ```

   ```bash
   ( set -euo pipefail
     work dropdb --if-exists result
     work createdb -T production result
     to_head result
     at_head result
     analyze result
   ); echo "exit $?"
   ```

   Whenever step 5 or 6 fails for a cause that is then repaired, start again from this second block.
   When Ory is deployed, restore the dumps of `kratos` and `keto` too, for a private Kratos and Keto
   that registration can ask.
5. **Catch up.** Register, import, build the statistics and settle in `result`, as
   [the catch-up](graph-cutover-catch-up.md) says. `$CANDIDATE/cutover.json` is
   [the operator's JSON](graph-cutover-catch-up.md#the-command), and `channels.json` the offline Discord
   channel directory:

   ```bash
   ( set -euo pipefail
     catch_up register_stored --no-search-rebuild
     analyze result
     work psql -d result -X -v across=none < digest.sql > registered.txt
     catch_up cutover import --cutover /candidate/cutover.json
     analyze result
     statistics
     statistics
     statistics_current
     analyze result
   ); echo "exit $?"
   ```

   The release computes stays, trips and the units' statistics in another way, so its first start would
   build them all again while nobody can write a message. Built here, a failure costs nothing. They come
   before the settle because beliefs cite stays: the new version withdraws some stays, brings back others
   that the import had marked as missing, and only the settle counts evidence. They are built twice
   because the old version's build ends by the clock, which can be later than the last reading. The first
   build can keep that end. The next one ends at the last reading of the slowest source, without those more
   than 15 minutes behind the newest, and a stay that ended between the two goes until a later reading
   shows its end. It needs no Redis and no other service in file identity. With `[analytics] enabled` false,
   leave out the three `statistics` lines here and in step 6.

   Then rule on every list `plan` gives, and run it again until it prints `exit 0`. A list that waits is no
   failure. The settle runs once: it refuses a database in which it has started before.

   ```bash
   catch_up cutover plan --cutover /candidate/cutover.json; echo "exit $?"
   ```

   ```bash
   catch_up cutover settle --cutover /candidate/cutover.json; echo "exit $?"
   ```

   With managed identity, `config.toml` in a copy of `$CANDIDATE` must name the private Kratos and Keto
   of step 4 at addresses the work server's network reaches, because that network has no other host.
   Export their credentials and pass each by name, `-e NAME`, in `release`, so that no value is in a command
   line. The copy is only for this step, never installed.

6. **Finish, check, then dump.** Each part must pass before the next.

   *The rows and the files*, with [the two scripts](#compare-the-result-with-production):

   ```bash
   ( set -euo pipefail
     work psql -d result -X -v across=none < digest.sql > settled.txt
     docker exec rustfs ls "/data/$BUCKET" | sort > held.txt
     for db in production result; do
       work psql -d "$db" -X -q < rows.sql | sort -t '|' -k1,1 > "rows-$db.txt"
       work psql -d "$db" -X -q < files.sql | sort > "files-$db.txt"
     done
     join -t '|' -a 1 -e 0 -o 0,1.2,2.2 rows-production.txt rows-result.txt |
       awk -F '|' '$3 < $2' > lost-rows.txt
     comm -23 files-result.txt held.txt > missing.txt
     comm -23 missing.txt files-production.txt > lost-files.txt
     wc -l missing.txt files-production.txt held.txt
     cat lost-rows.txt lost-files.txt
     test ! -s lost-rows.txt
     test ! -s lost-files.txt
   ); echo "exit $?"
   ```

   After the numbers it prints each table that lost rows, with both counts, and each file that only the
   result names and storage lacks. One such line stops the cutover. Production's tables in `settled.txt`
   equal `registered.txt`, apart from the audit rows the import adds and the tables of the statistics:
   `rollup_*`, `presence_stays`, `presence_trips`, `presence_derived_places`, `presence_corridors`,
   `presence_occupancy` and `presence_place_rhythm`.

   *The old work.* Cancel what the new version has no worker for:

   ```bash
   work psql -d result -X -v ON_ERROR_STOP=1 -c "UPDATE bridge_work SET state = 'cancelled'
     WHERE kind IN ('memory_feed', 'participation', 'participation_fire', 'trace_debrief')
       AND state IN ('pending', 'running', 'retryable_failure')"; echo "exit $?"
   ```

   *The statistics, once more*, so that the first start has nothing to build even if the settle marked the
   build as out of date. Then *the catch-up's own [checks](graph-cutover-catch-up.md#the-checks)*, which come
   last so that they see what this build changed:

   ```bash
   ( set -euo pipefail
     statistics
     statistics_current
     work psql -d result -XAtc 'SELECT max(id) FROM rollup_build' > build.txt
     catch_up cutover check --cutover /candidate/cutover.json
   ); echo "exit $?"
   ```

   The check names each count that isn't zero under `waiting`. `stale_support` there means that this last build
   changed what a belief cites. Nothing later counts that again, so stop and find the cause. Do the same for
   `cited_only_in_old_builds`: a belief that cites such a row can't be read.

   *The dump* that is installed, with the baselines for the next steps:

   ```bash
   ( set -euo pipefail
     analyze result
     work psql -d result -X -v across=none < digest.sql > result.txt
     for table in claim intention edge; do
       work psql -d result -XAt -v ON_ERROR_STOP=1 \
         -c "SELECT '$table', unit, count(*) FROM $table GROUP BY unit ORDER BY unit"
     done > per-unit.txt
     work pg_dump -d result -Fc > cutover.dump
     sha256sum cutover.dump
   ); echo "exit $?"
   ```

7. **Install.** Record the databases present, so that the one kept aside can be told from an older one:
   `docker exec nora-db-1 psql -U nora -d postgres -XAtc 'SELECT datname FROM pg_database'`. Copy the
   three validated settings files in place, keeping their inodes. Then replace the database. The
   script keeps the old one as `nora_before_restore_<time>`:

   ```bash
   "$RELEASE_SRC/scripts/restore_database.sh" production \
     --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump cutover.dump
   ```

   It must print `RESTORED` and `$REVISION`. Run `ANALYZE` on `nora`, and compare its
   `across=none` digest with `result.txt`. Write the scoped `config-reload.json` request for the
   changed files.
8. **Decide, then deploy.** This is the last point where turning back loses nothing. With the
   operator's word, run `docker start embedder`, wait until it is healthy, release the lock and run
   native `DeployStack` on `nora-releases`. The deployment starts no storage and no embedder.
9. **Read back**, then start the units in `units.txt` and run `nora-computer sync-events --all`, which
   adds any event the new database lacks. Only then announce anything or turn the poller on again.

The database is already at head when the services start, so their own migration does nothing. If one
is seen migrating, the wrong database is installed: stop and roll back.

## Read back

Make the checks in section 3b of [the runbook](runbook.md), then:

- The revision is `$REVISION`, and `to_regnamespace('nora_eval_clock')` is null.
- A new row's recorded time is the real time, not a time from the backfill.
- The claim, intention and edge counts per unit are at least those in `per-unit.txt`.
- Events a bridge captured before the stop are worked, and no bridge reports retained or uncertain work.
- One permitted message per platform is recorded and answered. An old fact is recalled in its own
  unit and refused in another. A message deleted before the window stays gone.
- No reminder or message from before the window is sent, except a reminder the operator ruled is
  still to be sent.
- The reflection loop completes a wake for new messages, within its configured budget.
- The statistics were not built again: the highest `rollup_build` id is the one in `build.txt`, and the
  `analytics` log has no `rebuilding` line.

The first hour can be slow and healthy. Search answers by words where a row still waits for its vector,
the reflection loops work the whole gap one wake at a time, and the bridges' backlog is answered in
order: each of these counts falls, and no container restarts. Only these readings justify turning back:
the revision or a per-unit count is wrong, something is shown in a unit that must not see it, a message
from before the window is sent again, new messages are not recorded, or a service cannot stay up.

Each platform can lose what it delivered while its bridge was stopped. Compare the room's history
with the record for the window and report any gap.

## Turn back

| when | do |
|---|---|
| before step 7 | production's database and settings are unchanged: start what was running |
| during or after step 7, before step 8 | put back the database, then the settings; remove `config-reload.json`, so that no later deployment acts on it; start what was running |
| from step 8 on | the five steps below |

Work under the lock until a step says to release it. **Start what was running** means the same old
containers and units, then releasing the lock:

```bash
docker start nora-db-1 nora-redis rustfs
awk '{print $1}' running.txt | xargs -r docker start
xargs -r systemctl --user start < units.txt
```

**Put back the settings** means the settings files alone, in place. Never unpack the backup's `state/`
over the live one: it would replay spent sign-in tokens.

**Put back the database.** A restore can stop at any point, and it prints the name of the database it
kept only when it succeeds. Read the state; never assume it:

```bash
pg() { docker exec nora-db-1 psql -U nora -d postgres -XAt -v ON_ERROR_STOP=1 "$@"; }
pg -c "SELECT datname FROM pg_database WHERE datname LIKE 'nora%' ORDER BY datname"
```

| `nora` | a `nora_before_restore_<time>` made in this window | state | do |
|---|---|---|---|
| present | absent | the restore changed nothing: `nora` is the old database | nothing |
| absent | present | the restore stopped before it created the new one | the second rename |
| present | present | `nora` is the new one, whole or partial | both renames |
| absent | absent | the old database is missing | restore the window's backup with the script |

```bash
KEPT=nora_before_restore_TIME    # the name read above
pg -c 'ALTER DATABASE nora RENAME TO nora_cutover_rejected'
pg -c "ALTER DATABASE $KEPT RENAME TO nora"
docker exec nora-db-1 psql -U nora -d nora -XAtc 'SELECT version_num FROM alembic_version'
```

Start nothing until the last command prints `0164_resource_registry`.

**From step 8 on**, with the poller still off:

1. Take the lock and stop every writer again. Keep `units.txt` as it is: listing the units now would
   empty it. `running.txt` no longer names the containers, because the deployment made new ones.

   ```bash
   xargs -r systemctl --user stop < units.txt
   docker ps -q --filter label=com.docker.compose.project=nora | xargs -r docker stop
   docker start nora-db-1 nora-redis rustfs
   ```

   Confirm that `nora` has no session.
2. Put back the database.
3. When Ory is deployed, put back `kratos` and `keto`, which the deployment migrates before it starts
   any service. On this server their roles still exist, so leave the globals dump alone. Rename each
   database aside, create it again with its own role as owner, and restore its dump into the empty
   one with the owners it names. Never use `pg_restore --clean`. The deployment sets the roles again.
4. Put back the settings, with a `config-reload.json` request for them. The old version refuses the
   new keys. Select the previous bundle on `deployments`, and follow
   [native recovery](../../deploy/komodo/README.md#failure-and-recovery) for an outstanding attempt.
5. Run `docker start embedder`, release the lock and run native `DeployStack`: selecting a bundle
   deploys nothing while the poller is off. Make the checks in section 3b of
   [the runbook](runbook.md), start the units in `units.txt` and run `nora-computer sync-events --all`.

After step 8 the new database holds messages that the old one does not, and their queue entries are
already finished. Turning back then loses them from Nora's record. Prefer a fix that rolls forward,
and turn back only with the operator's decision.

Keep `nora_before_restore_<time>`, the backup and the finished copy until the operator accepts the
cutover. They hold private data: delete them, the work server and its volume, and every dump together.
