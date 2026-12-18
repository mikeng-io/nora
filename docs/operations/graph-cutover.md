---
class: operations
subject: the offline cutover that replaces a pre-graph production database with a finished backfill copy
owns:
  - "graph cutover: the stopped, backed-up, verified replacement of a pre-graph production database by a finished backfill copy"
  - "cutover catch-up: the transfer of every production change made after the backfill's snapshot into the finished copy"
links:
  - {to: docs/design/cognition/storage.md, rel: uses}
  - {to: docs/operations/graph-cutover-catch-up.md, rel: uses}
  - {to: docs/operations/runbook.md, rel: uses}
tracked_by: "GitHub issue #518"
---

# Graph cutover

This procedure applies once per installation: production is at schema `0164_resource_registry`, and
a backfill has built the Cognitive Graph in a separate copy. It replaces the production database
with that copy at `0169_source_coverage` and starts the release that reads it.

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
| The finished copy converts and rebuilds | [every comparison](#convert-and-rebuild-the-finished-copy) shows no difference |
| The whole procedure is rehearsed | every stage timed on production-sized data, rollback included |
| The release is built and not deployed | its bundle is selected on `deployments`; `nora-release-poll` is off |
| The installed wrapper accepts that bundle | it matches the reviewed `scripts/komodo_deploy.py`; no `release-attempt.json` is outstanding |
| The candidate settings validate | the two commands in [Settings](#settings) exit 0 with the release image |
| The host can serve the graph | the `embedder` container runs and is healthy with its model files |
| The scripts are the reviewed ones | `RELEASE_SRC` is a clean checkout of the release commit; the runtime root's copies can be older |
| There is room on the disk | free space covers the backup, both dumps, the work server and a second production database |

Keep the backfill's own database untouched as the source. Conversion,
catch-up and finalize run in that order on a second copy of it. Give that copy a name starting `nora_backfill_`, which the backfill command requires, and put its
address in `CLONE_URL`. Never rely on an inherited `NORA_BACKFILL_DATABASE_URL`: it may name the source.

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
If the release needs a new value in `secret.toml` or `.env`, prepare that file the same way.

## The catch-up

The finished copy starts from a snapshot, and production keeps writing after it. Replacing the
database without a catch-up loses all of that. A catch-up is acceptable only if it carries:

- **New rows in every table production writes**, not only messages: bridge events and work, media
  objects, presence, schedules, documents, jobs, music, channel observations and logs.
- **Changes to older rows**: edits, deletions, hides, forget requests, retention and its tombstones,
  revocations. A deletion or revocation also reaches whatever the graph derived from that row.
- **Reminders, matched to intentions.** Production delivers from `reminders`. The release delivers
  only from `intention`, and no migration turns one into the other. Each open production reminder
  needs exactly one open intention with the same time, rooms and people. Each intention whose
  reminder production delivered or cancelled must be closed.
- **Identity as production holds it.** Every `managed_*` table comes from production, unchanged by the
  backfill, and agrees with the live `kratos` and `keto` databases, which the cutover never replaces.
- **Stable ids.** Production's ids are kept. Both sides took new ids from the same sequences, above all
  in `row_history`, so the rows the backfill added need a stated renumbering, references included.
  Every sequence then ends past the highest id.
- **Registration.** Each arriving row is registered in its unit by
  `python -m nora.memory.adapters.register_stored`, from the source revision that matches the copy's
  schema. It needs an offline Discord channel directory and, for managed identity, a reachable
  Kratos and Keto, which are stopped in the window.
- **One rule per table that both sides changed**. Silent overwriting in either direction is a failure.
- **A stated owner for the gap**: each arriving input is either worked by the backfill or left
  pending for the live reflection loop, never both and never neither.

It is proved when, with production stopped, every row of every production table is either identical
in the finished copy or named by one of those rules, with a count for each rule.

[Graph cutover catch-up](graph-cutover-catch-up.md) says how each of these is met.

Two further checks belong to it, because the backfill ran the whole of Nora:

- **Outward work.** Everything in the finished copy that can still reach a person matches something
  production holds: open intentions that choose their moment, by time, by recurrence or by condition,
  and pending jobs, schedules, bridge work and stimuli. `--finalize-at` closes only past reminders.
  It leaves future, recurring and condition intentions open, so it doesn't replace this check.
- **Files.** Every object key and file path the finished copy names exists in production's storage.

## Convert and rebuild the finished copy

The backfill runs on a simulated clock. It leaves the schema `nora_eval_clock` in its database, and
points the time defaults and the history trigger at it, so its output is not a production database as
it stands. The rebuild takes the schema from a new database at head and only the rows from the copy.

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
work createdb finished
work pg_restore -d finished --exit-on-error --no-owner < "$FINISHED_DUMP"
```

`$POSTGRES_IMAGE` is the `db` image in `docker-compose.yml`, by digest. `$FINISHED_DUMP` is a
`pg_dump -Fc` of the copy taken after its last backfill command.

Save this as `digest.sql`. It prints a row count and an order-independent content digest per table.
With `across=0169` it leaves out what that migration changes on purpose: source readings, their
registrations with their history, and the three new `coverage` columns. A reading someone asked to
forget keeps its history, so that history stays in the comparison.

```sql
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SET TimeZone = 'UTC';
SELECT format(
  'SELECT %L, count(*), coalesce(sum(hashtextextended(%s::text, 0)::numeric), 0) FROM public.%I t %s',
  tablename,
  CASE WHEN :'across' = '0169'
        AND tablename IN ('presence_event', 'intention_verdict', 'graph_stimulus')
       THEN '(to_jsonb(t) - ''coverage'')' ELSE 'to_jsonb(t)' END,
  tablename,
  CASE WHEN :'across' <> '0169' THEN ''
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
       ELSE '' END)
  FROM pg_tables
 WHERE schemaname = 'public'
   AND (:'across' <> '0169' OR tablename NOT IN ('source_health', 'alembic_version'))
 ORDER BY tablename
\gexec
SELECT format('SELECT ''sequence'', %L, last_value, is_called FROM public.%I',
              sequencename, sequencename)
  FROM pg_sequences WHERE schemaname = 'public' ORDER BY sequencename
\gexec
```

**Convert.** The migration compares every unit's readings inside its own transaction, and stops with
nothing changed when they differ or when a graph row still names a registration. If it stops, fix
the cause in code. Never delete the named rows by hand.

```bash
work psql -d finished -X -v across=0169 < digest.sql > before.txt
to_head finished
work psql -d finished -X -v across=0169 < digest.sql > after.txt
diff before.txt after.txt
test "$(work psql -d finished -XAtc "SELECT version_num FROM alembic_version")" = 0169_source_coverage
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

**Rebuild.** Column rules and plain checks exist before the rows load. Triggers, indexes and foreign
keys come after, so no trigger rewrites a row and every foreign key is checked against the rows.
`pg_dump` warns about circular foreign keys; this order is what makes them safe.

A constraint the schema marks `NOT VALID` is not checked by that load. Registration validated most of
them in the finished copy, and a schema from a new database forgets it. The last part validates the
same ones again, which fails on any row that breaks one, and then compares both databases.

```bash
work createdb fresh
to_head fresh
work createdb -T template0 rebuilt
work pg_dump -d fresh -Fc --schema-only > schema.dump
work pg_dump -d finished -Fc --data-only --exclude-schema=nora_eval_clock > rows.dump
work pg_restore -d rebuilt --exit-on-error --no-owner --section=pre-data < schema.dump
work pg_restore -d rebuilt --exit-on-error --no-owner < rows.dump
work pg_restore -d rebuilt --exit-on-error --no-owner --section=post-data < schema.dump
work psql -d rebuilt -X -v ON_ERROR_STOP=1 -c ANALYZE

work psql -d finished -X -v across=none < digest.sql > finished.txt
work psql -d rebuilt -X -v across=none < digest.sql > rebuilt.txt
diff finished.txt rebuilt.txt
for table in claim intention edge; do
  work psql -d rebuilt -XAt -v ON_ERROR_STOP=1 \
    -c "SELECT '$table', unit, count(*) FROM $table GROUP BY unit ORDER BY unit"
done > per-unit.txt

shape() { work pg_dump -d "$1" --schema-only --no-owner --no-privileges | grep -v '^\\'; }
diff <(shape fresh) <(shape rebuilt)
shape rebuilt | { ! grep -q nora_eval_clock; }

valid() { work psql -d "$1" -XAt -v ON_ERROR_STOP=1 -c "SELECT conrelid::regclass::text, conname
  FROM pg_constraint WHERE contype IN ('c', 'f') AND convalidated
   AND connamespace = 'public'::regnamespace ORDER BY 1, 2"; }
LC_ALL=C comm -23 <(valid finished | LC_ALL=C sort) <(valid rebuilt | LC_ALL=C sort) |
  while IFS='|' read -r table name; do
    echo "ALTER TABLE $table VALIDATE CONSTRAINT $name;"
  done > validate.sql
work psql -d rebuilt -X -v ON_ERROR_STOP=1 < validate.sql
diff <(valid finished) <(valid rebuilt)

work pg_dump -d rebuilt -Fc > cutover.dump
sha256sum cutover.dump
```

Every `diff` prints nothing and every command exits 0. Anything else stops the cutover.
`per-unit.txt` is the baseline for the read-back.

## Rehearse

Rehearse on isolated storage with a copy of production's backup, in the order of the window:
convert, catch-up, finalize, rebuild, then
`"$RELEASE_SRC/scripts/restore_database.sh" rehearsal --container NAME --dump cutover.dump`.
Start the release image against the result with no platform credentials and no route to a bridge,
and make the [read-back](#read-back) checks that need no platform. Then rehearse the rollback.

Record the time and peak disk use of each stage. Their sum, with a margin, is the window to ask for.
If it is too long, shorten the stages before the window: run the catch-up repeatedly beforehand so
that only the last changes remain.

## The window

Hold `/tmp/nora-deploy.lock` for steps 1 to 7, as
[the deploy procedure](../../.agents/skills/nora-deploy/SKILL.md) describes, and release it before
step 8, which takes it again. Record the time and the exit code of each step.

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
4. **Catch up** from the stopped production database, and prove it against the contract above.
5. **Finalize** with the release's source revision, at the instant production stopped, written
   with its UTC offset. It closes reminders due before then as history, so none is delivered late:
   `python -m nora.subject.backfill --database-url "$CLONE_URL" --unit UNIT --finalize-at INSTANT`,
   with every unit named. Exit code 3 means a partial wake still needs a ruling. This comes before
   the rebuild because it installs the simulated clock again.
6. **Rebuild** as above, from a dump taken now and restored as `finished` on an empty work server.
   Earlier output is out of date. The conversion was done before the first catch-up.
7. **Install.** Record the databases present, so that the one kept aside can be told from an older one:
   `docker exec nora-db-1 psql -U nora -d postgres -XAtc 'SELECT datname FROM pg_database'`. Copy the
   three validated settings files in place, keeping their inodes. Then replace the database. The
   script keeps the old one as `nora_before_restore_<time>`:

   ```bash
   "$RELEASE_SRC/scripts/restore_database.sh" production \
     --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump cutover.dump
   ```

   It must print `RESTORED 0169_source_coverage`. Run `ANALYZE` on `nora`, and compare its
   `across=none` digest with `rebuilt.txt`. Write the scoped `config-reload.json` request for the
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

- The revision is `0169_source_coverage`, and `to_regnamespace('nora_eval_clock')` is null.
- A new row's recorded time is the real time, not a time from the backfill.
- The claim, intention and edge counts per unit are at least those in `per-unit.txt`.
- Events a bridge captured before the stop are worked, and no bridge reports retained or uncertain work.
- One permitted message per platform is recorded and answered. An old fact is recalled in its own
  unit and refused in another. A message deleted before the window stays gone.
- No reminder or message from before the window is sent.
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
