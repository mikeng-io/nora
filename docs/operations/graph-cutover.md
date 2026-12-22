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
git log "$RUNNING_SHA..$RELEASE_SHA" --format='%h %s%n%(trailers:key=BREAKING CHANGE)' \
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

Use a separate work server with no network. Only clients that share its loopback can reach it:

```bash
set -euo pipefail
umask 077
WORK=nora-cutover-work
docker run -d --name "$WORK" --network none --shm-size 1g -e POSTGRES_USER=nora \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" "$POSTGRES_IMAGE"
until docker exec "$WORK" pg_isready -q -h 127.0.0.1 -U nora; do sleep 1; done
work() { docker exec -i -e PGUSER=nora -e PGOPTIONS='-c max_parallel_maintenance_workers=0' "$WORK" "$@"; }
to_head() { docker run --rm --network "container:$WORK" \
  -e DATABASE_URL="postgresql+asyncpg://nora@127.0.0.1:5432/$1" \
  --entrypoint /app/.venv/bin/python "$IMAGE" -c '
import os
from nora.infra.sql.migrations_runner import run_migrations
run_migrations(os.environ["DATABASE_URL"])'; }
REVISION=$(docker run --rm --network none --entrypoint /app/.venv/bin/python "$IMAGE" -c '
from nora.infra.sql.migrations_runner import head_revision
print(head_revision())')
work createdb finished
work pg_restore -d finished --exit-on-error --no-owner < "$FINISHED_DUMP"
```

`$POSTGRES_IMAGE` is the `db` image in `docker-compose.yml`, by digest. `$FINISHED_DUMP` is a
`pg_dump -Fc` of the copy taken after its last backfill command. `$REVISION` is the release's head.

Save this as `digest.sql`. It prints a row count and an order-independent content digest per table.
With `across=head` it leaves out what the migrations after the backfill's revision change on purpose:
source readings, their registrations with their history, the three new `coverage` columns, the origin
and the wake rule of a stimulus, and any table without rows or sequence never used, because a migration
can add one. A table that loses all its rows still shows, as a line missing afterwards. A reading
someone asked to forget keeps its history, so that history stays in the comparison. A migration that
changes any other row makes the comparison fail: read it, and name its change here, before going on.

```sql
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SET TimeZone = 'UTC';
SELECT format(
  'SELECT %L, count(*), coalesce(sum(hashtextextended(%s::text, 0)::numeric), 0) FROM public.%I t %s %s',
  tablename,
  CASE WHEN :'across' <> 'head' THEN 'to_jsonb(t)'
       WHEN tablename IN ('presence_event', 'intention_verdict') THEN '(to_jsonb(t) - ''coverage'')'
       WHEN tablename = 'graph_stimulus'
       THEN '(to_jsonb(t) - ''{coverage,platform,event_kind}''::text[])'
       WHEN tablename = 'graph_stimulus_claim'
       THEN '(to_jsonb(t) - ''{trigger_rule,trigger_room}''::text[])'
       ELSE 'to_jsonb(t)' END,
  tablename,
  CASE WHEN :'across' <> 'head' THEN ''
       WHEN tablename = 'registry' THEN 'WHERE t.table_name IS DISTINCT FROM ''source_health'''
       WHEN tablename = 'row_history' THEN
         'WHERE (t.table_name <> ''source_health'' OR EXISTS (
              SELECT FROM public.forget_request f CROSS JOIN unnest(f.targets) x(id)
               WHERE f.state = ''live'' AND f.unit = t.image->>''unit''
                 AND x.id = t.image->>''graph_id''))
            AND t.image->>''table_name'' IS DISTINCT FROM ''source_health''
            AND NOT (t.table_name = ''registry'' AND EXISTS (
              SELECT FROM public.registry r WHERE r.table_name = ''source_health''
                 AND t.row_key = jsonb_build_object(''id'', r.id, ''unit'', r.unit)))'
       ELSE '' END,
  CASE WHEN :'across' = 'head' THEN 'HAVING count(*) > 0' ELSE '' END)
  FROM pg_tables
 WHERE schemaname = 'public'
   AND (:'across' <> 'head' OR tablename NOT IN ('source_health', 'alembic_version'))
 ORDER BY tablename
\gexec
SELECT format('SELECT ''sequence'', %L, last_value, is_called FROM public.%I %s',
              sequencename, sequencename,
              CASE WHEN :'across' = 'head' THEN 'WHERE is_called' ELSE '' END)
  FROM pg_sequences WHERE schemaname = 'public' ORDER BY sequencename
\gexec
```

**Convert.** `0169_source_coverage` compares every unit's readings inside its own transaction, and stops
with nothing changed when they differ or when a graph row still names a registration. If it stops, fix
the cause in code. Never delete the named rows by hand.

```bash
work psql -d finished -X -v across=head < digest.sql > before.txt
to_head finished
work psql -d finished -X -v across=head < digest.sql > after.txt
diff before.txt after.txt
test "$(work psql -d finished -XAtc "SELECT version_num FROM alembic_version")" = "$REVISION"
test "$(work psql -d finished -XAtc "SELECT
  (SELECT count(*) FROM presence_event WHERE coverage IS NOT NULL)
  + (SELECT count(*) FROM intention_verdict WHERE coverage IS NOT NULL)
  + (SELECT count(*) FROM graph_stimulus WHERE coverage IS NOT NULL)")" = 0
```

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
step 8, which takes it again. Record the time and the exit code of each step. Run `umask 077` first, in
every shell of the window: the dumps and the operator's JSON hold private data.

1. **Confirm the ground.** The releases workflow and the poller are off, no attempt is outstanding,
   and the running version and database revision are the ones rehearsed.
2. **Stop every writer.** Seven containers write this database: the four bridges, `nora`, `presence` and
   `analytics`. So does the host: the computer's units record events in it, and its backup timer
   fires at night. Stop by container id and unit name, because bare Compose fails on a host whose
   credentials are in `secret.toml`, and does not know the Ory containers:

   ```bash
   docker ps --no-trunc --filter label=com.docker.compose.project=nora \
     --format '{{.ID}} {{.Names}}' > running.txt
   systemctl --user list-units --state=active,activating,reloading --plain --no-legend 'nora-computer*' |
     awk '{print $1}' > units.txt
   xargs -r systemctl --user stop < units.txt
   awk '{print $1}' running.txt | xargs -r docker stop
   ```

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
   work createdb production
   work pg_restore -d production --exit-on-error --no-owner < "$PRODUCTION_DUMP"
   work createdb -T production result
   to_head result
   test "$(work psql -d result -XAtc "SELECT version_num FROM alembic_version")" = "$REVISION"
   ```

   When Ory is deployed, restore the dumps of `kratos` and `keto` too, for a private Kratos and Keto
   that registration can ask.
5. **Catch up.** Register, import and settle in `result`, as [the catch-up](graph-cutover-catch-up.md)
   says. `$CANDIDATE/cutover.json` is [the operator's JSON](graph-cutover-catch-up.md#the-command), and
   `channels.json` the offline Discord channel directory. Rule on every list `plan` gives, and run it
   again until it exits 0:

   ```bash
   catch_up() { docker run --rm --network "container:$WORK" --user "$(id -u):$(id -g)" \
     -e DATABASE_URL="postgresql+asyncpg://nora@127.0.0.1:5432/result" \
     -e CUTOVER_FINISHED_URL="postgresql+asyncpg://nora@127.0.0.1:5432/finished" \
     -v "$CANDIDATE:/candidate:ro" --entrypoint /app/.venv/bin/python "$IMAGE" \
     -m "nora.memory.adapters.$1" "${@:2}" --config /candidate/config.toml \
     --channel-directory /candidate/channels.json; }
   catch_up register_stored --no-search-rebuild
   work psql -d result -X -v across=none < digest.sql > registered.txt
   catch_up cutover import --cutover /candidate/cutover.json
   catch_up cutover plan --cutover /candidate/cutover.json
   catch_up cutover settle --cutover /candidate/cutover.json
   ```

   With managed identity, `config.toml` in a copy of `$CANDIDATE` must name the private Kratos and Keto
   of step 4 at addresses the work server's network reaches, because that network has no other host.
   Export their credentials and pass each by name, `-e NAME`, so that no value is in a command line. The
   copy is only for this step, never installed.

6. **Check, then dump.** `catch_up cutover check --cutover /candidate/cutover.json` exits 0, so every
   [check](graph-cutover-catch-up.md#the-checks) is zero, and production's
   tables in `result.txt` below equal `registered.txt`, apart from the audit rows the import adds. Then
   take the dump that is installed, with the baselines for the next steps:

   ```bash
   work psql -d result -X -v ON_ERROR_STOP=1 -c ANALYZE
   work psql -d result -X -v across=none < digest.sql > result.txt
   for table in claim intention edge; do
     work psql -d result -XAt -v ON_ERROR_STOP=1 \
       -c "SELECT '$table', unit, count(*) FROM $table GROUP BY unit ORDER BY unit"
   done > per-unit.txt
   work pg_dump -d result -Fc > cutover.dump
   sha256sum cutover.dump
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
