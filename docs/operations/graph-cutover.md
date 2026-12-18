---
class: operations
subject: the offline cutover that replaces a pre-graph production database with a finished backfill copy
owns:
  - "graph cutover: the stopped, backed-up, verified replacement of a pre-graph production database by a finished backfill copy"
  - "cutover catch-up: the transfer of every production change made after the backfill's snapshot into the finished copy"
links:
  - {to: docs/design/cognition/storage.md, rel: uses}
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
| The backfill is done for every unit | exit code 0 for each, and no partial wake without a ruling |
| The [catch-up](#the-catch-up) has a reviewed command | its rehearsal meets the whole contract below |
| The finished copy converts and rebuilds | [the two comparisons](#convert-and-rebuild-the-finished-copy) show no difference |
| The whole procedure is rehearsed | every stage timed on production-sized data, rollback included |
| The release is built and not deployed | its bundle is selected on `deployments`; `nora-release-poll` is off |
| The installed wrapper accepts that bundle | it matches the reviewed `scripts/komodo_deploy.py`; no `release-attempt.json` is outstanding |
| The candidate settings validate | the two commands in [Settings](#settings) exit 0 with the release image |
| There is room on the disk | free space covers the backup, both dumps, the work server and a second production database |

Keep the backfill's own database untouched as the source. Everything below works on copies of it.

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

## The catch-up

The finished copy starts from a snapshot, and production keeps writing after it. Replacing the
database without a catch-up loses all of that. A catch-up is acceptable only if it carries:

- **New rows in every table production writes**, not only messages: bridge events and work, acts,
  presence, schedules, documents, jobs, usage.
- **Changes to older rows**: edits, deletions, hides, forget requests, retention, revocations,
  delivered or cancelled reminders, account links. A deletion or revocation also reaches whatever
  the graph derived from that row.
- **Stable identity**: production's ids are kept, every sequence ends past the highest id, and each
  arriving row is registered in its unit. `python -m nora.memory.adapters.register_stored` does the
  registration and needs an offline Discord channel directory.
- **One rule per table that both sides changed**. Silent overwriting in either direction is a failure.
- **A stated owner for the gap**: each arriving input is either worked by the backfill or left
  pending for the live reflection loop, never both and never neither.

It is proved when, with production stopped, every row of every production table is either identical
in the finished copy or named by one of those rules, with a count for each rule.

Two further checks belong to it, because the backfill ran the whole of Nora:

- **Outward work.** Every pending or retryable send, job, schedule and reminder in the finished copy
  also exists in production. A send that only the backfill created would reach people at start.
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
registrations with their history, and the three new `coverage` columns.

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
         'WHERE t.table_name <> ''source_health''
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
SELECT 'sequence', sequencename, last_value FROM pg_sequences
 WHERE schemaname = 'public' ORDER BY sequencename;
```

**Convert.** The migration compares every unit's readings inside its own transaction, and stops with
nothing changed when they differ or when a graph row still names a registration. If it stops, fix
the cause in code. Never delete the named rows by hand.

```bash
work psql -d finished -X -v across=0169 < digest.sql > before.txt
to_head finished
work psql -d finished -X -v across=0169 < digest.sql > after.txt
diff before.txt after.txt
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

**Rebuild.** Rows load before any trigger, constraint or index exists, so no trigger rewrites them
and every constraint is then checked against them. `pg_dump` warns about circular foreign keys; the
order below is what makes that safe.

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

shape() { work pg_dump -d "$1" --schema-only --no-owner --no-privileges | grep -v '^\\'; }
diff <(shape fresh) <(shape rebuilt)
shape rebuilt | { ! grep -q nora_eval_clock; }
work pg_dump -d rebuilt -Fc > cutover.dump
sha256sum cutover.dump
```

All three `diff` runs print nothing and exit 0. Any output stops the cutover.

## Rehearse

Rehearse on isolated storage with a copy of production's backup, in the order of the window:
catch-up, finalize, convert, rebuild, then
`scripts/restore_database.sh rehearsal --container NAME --dump cutover.dump`. Start the release image
against the result with no platform credentials and no route to a bridge, and make the
[read-back](#read-back) checks that need no platform. Then rehearse the rollback.

Record the time and peak disk use of each stage. Their sum, with a margin, is the window to ask for.
If it is too long, shorten the stages before the window: run the catch-up repeatedly beforehand so
that only the last changes remain.

## The window

Hold `/tmp/nora-deploy.lock` for steps 1 to 7, as
[the deploy procedure](../../.agents/skills/nora-deploy/SKILL.md) describes, and release it before
step 8, which takes it again. Record the time and the exit code of each step.

1. **Confirm the ground.** The releases workflow and the poller are off, no attempt is outstanding,
   and the running version and database revision are the ones rehearsed.
2. **Stop and back up.** Take the coordinated backup in [the runbook](runbook.md), section 9, with
   the `kratos` and `keto` databases when they are deployed. It stops every service. Seven of them
   write this database: the four bridges, `nora`, `presence` and `analytics`. Check the dump and the
   archive before continuing. The Redis volume and `state/` stay in place: they hold events a bridge
   captured and Nora has not finished, and the new release works them after start.
3. **Start only storage**: `docker compose start db redis rustfs`. Confirm that `nora` has no
   session: `SELECT count(*) FROM pg_stat_activity WHERE datname = 'nora'` returns 0 from the
   `postgres` database.
4. **Catch up** from the stopped production database, and prove it against the contract above.
5. **Finalize** with the source revision the backfill used, at the instant production stopped. It
   closes reminders due before then as history, so none is delivered late:
   `python -m nora.subject.backfill --unit UNIT --finalize-at INSTANT`, with every unit named.
   Exit code 3 means a partial wake still needs a ruling.
6. **Convert and rebuild** as above, from a dump taken now. Earlier output is out of date.
7. **Install.** Copy the three validated settings files in place, keeping their inodes. Then replace
   the database; the script keeps the old one as `nora_before_restore_<time>`:

   ```bash
   ~/workspace/nora/scripts/restore_database.sh production \
     --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump cutover.dump
   ```

   It must print `RESTORED 0169_source_coverage`. Run `ANALYZE` on `nora`, and compare its digest
   with `rebuilt.txt`. Write the scoped `config-reload.json` request for the changed files.
8. **Decide, then deploy.** This is the last point where turning back loses nothing. With the
   operator's word, start `embedder` and run native `DeployStack` on `nora-releases`.
9. **Read back** before announcing anything or turning the poller on again.

The database is already at head when the services start, so their own migration does nothing. If one
is seen migrating, the wrong database is installed: stop and roll back.

## Read back

Make the checks in section 3b of [the runbook](runbook.md), then:

- The revision is `0169_source_coverage`, and `to_regnamespace('nora_eval_clock')` is null.
- A new row's recorded time is the real time, not a time from the backfill.
- The claim, intention and edge counts per unit are at least those in `rebuilt.txt`.
- Events queued during the window are worked, and no bridge reports retained or uncertain work.
- One permitted message per platform is recorded and answered. An old fact is recalled in its own
  unit and refused in another. A message deleted before the window stays gone.
- No reminder or message from before the window is sent.
- The reflection loop completes a wake for new messages, within its configured budget.

Each platform can lose what it delivered while its bridge was stopped. Compare the room's history
with the record for the window and report any gap.

## Turn back

| when | do |
|---|---|
| before step 7 | restore nothing: production's database and settings are unchanged. Start the stopped containers |
| after step 7, before step 8 | put the old database and settings back as below, then start the stopped containers |
| after step 8 | stop every service, put the old database and settings back, and select the previous bundle on `deployments` |

```bash
docker exec nora-db-1 psql -U nora -d postgres -X -v ON_ERROR_STOP=1 \
  -c 'ALTER DATABASE nora RENAME TO nora_cutover_rejected' \
  -c "ALTER DATABASE $KEPT RENAME TO nora"
```

`$KEPT` is the name the restore printed. If that database is missing or damaged, restore the window's
backup with the same script. The previous bundle needs the previous settings: the old version refuses
the new keys. Follow [native recovery](../../deploy/komodo/README.md#failure-and-recovery) for an
outstanding attempt.

After step 8 the new database holds messages that the old one does not, and their queue entries are
already finished. Turning back then loses them from Nora's record. Prefer a fix that rolls forward,
and turn back only with the operator's decision.

Keep `nora_before_restore_<time>`, the backup and the finished copy until the operator accepts the
cutover. They hold private data: delete them, the work server and its volume, and every dump together.
