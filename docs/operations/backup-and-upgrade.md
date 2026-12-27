---
class: operations
subject: how Nora's data is backed up, restored, upgraded and rolled back
owns:
  - "computer backup: the host archives of every scope's workspace, taken on a schedule and before a destructive lifecycle action"
  - "backup set: the coordinated snapshot of PostgreSQL databases, object store, settings, state directories and optional volumes taken with writers stopped under the deploy lock"
links:
  - {to: docs/design/computer/sandbox.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/ory.md, rel: uses}
  - {to: docs/operations/bridge-operations.md, rel: uses}
  - {to: docs/operations/runbook.md, rel: uses}
---

# Backup, restore and upgrade

Nora's state is one set: database rows name files in the object store, and both are readable only with
the keys in the settings. Take it together, prove it, and restore it together.

## What belongs to the set

| item | where | lost without it |
|---|---|---|
| database `nora` | `db` (volume `db-data`) | messages, memory, people and access |
| databases `kratos`, `keto`, `hydra` ([Ory](ory.md), when installed) | the same `db` | sign-in, permissions, connected apps |
| roles of the database server | the same `db`, as "globals" | a new server refuses the dumps: they name owners it does not have |
| object store | `rustfs:/data` | every picture and file |
| `config.toml`, `identity.toml`, `policy.toml`, `.env`, `secret.toml`, `compose.d/` | the installation directory | settings, people, trust, credentials and overlays |
| `MEDIA_ENCRYPTION_KEY` | `secret.toml`, or wherever yours comes from | all encrypted media stays unreadable |
| Kratos' cipher and Hydra's system secret and pairwise salt | the same | Ory's data cannot be decrypted; with another salt every person is a stranger to every app |
| `state/` | the installation directory | Signal, WhatsApp and Instagram sign-ins, bridge journals, rotating logins |
| `data/`, or your `NORA_DATA_HOST_ROOT` | the installation directory, or that path | Nora's local files |
| audio controller (when Discord voice is installed) | `voice-sidecar:/var/lib/audio-controller` | which voice channels to return to |
| social write state (when installed) | `nora-social-write:/app/data` | a halt is lifted, spent tokens and the day's count start again |
| computer workspaces | their own archives, [below](#computer-workspaces) | files people made there |
| computer controller | `~/.local/state/nora-computer`, `~/.config/nora/computer-lifecycle.toml` | scope endpoints, unsent audit events, its settings |
| browser profile of the [social desktop](runbook.md#10-the-social-desktop-vnc-chrome-opencli) | `~/.local/share/nora-browser` | the Instagram, X and LinkedIn sign-ins |
| browser profile of [Nora's own accounts](../../deploy/accounts-sandbox/README.md) (when installed) | inside its sandbox; `nora-accounts save` writes it to a file | her own X and LinkedIn sign-ins |

The steps below take everything down to the social write state. Copy the last four yourself: they hold private
files and signed-in sessions. Redis is not in the set; what matters there is also in PostgreSQL and the
bridge journals.

Keep each set outside the installation directory, readable by you alone and encrypted at rest. **Keep one copy on
another machine, and the keys of `secret.toml` and of the backup store itself in a third place**, such as a password
manager. A backup whose key died with the server restores nothing.

## Take a backup

Nora is away meanwhile. Disable the `nora-release-poll` Procedure in Komodo first (skip what concerns Komodo
when you do not use it), then open a shell of its own and stay in it. A failing command closes that shell and
frees the lock, and Nora stays stopped. Then open the shell again, set `BACKUP` to the path that was printed,
and do step 5 before you try again: a second run would list only what is still running.

```bash
bash
```

**1. Name the set and take the deploy lock.** Set `DATA` to your `NORA_DATA_HOST_ROOT` if you have one. Go on only
after `LOCKED`.

```bash
set -euo pipefail
umask 077
RUNTIME="$HOME/workspace/nora"
DATA="$RUNTIME/data"
BACKUP="$HOME/backups/nora-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP"
exec 9>>/tmp/nora-deploy.lock
flock -w 900 9
echo "LOCKED, writing to $BACKUP"
```

**2. Stop every writer, and write down what ran.** The computer is archived first, because a stopped one is
skipped; exit code 4 means that there is none. The database stays up.

```bash
if [ -d "$HOME/.local/state/nora-computer" ]; then "$RUNTIME/deploy/computer/nora-computer" backup || [ $? = 4 ]; fi
docker ps --no-trunc --filter label=com.docker.compose.project=nora \
  --format '{{.ID}} {{.Label "com.docker.compose.service"}}' > "$BACKUP/running.txt"
systemctl --user list-units --state=active,activating,reloading --plain --no-legend 'nora-computer*' |
  awk '{print $1}' > "$BACKUP/units.txt"
xargs -r systemctl --user stop < "$BACKUP/units.txt"
awk '$2 != "db" {print $1}' "$BACKUP/running.txt" | xargs -r docker stop
```

With scoped computers, archive each as [its guide](../../deploy/computer/README.md#backup-and-restore) says.

**3. Copy.** `pg_dump` runs per database, and the roles are dumped beside them.

```bash
databases=$(docker exec nora-db-1 psql -U nora -d postgres -XAtc \
  "SELECT datname FROM pg_database WHERE datname IN ('nora', 'kratos', 'keto', 'hydra')")
for d in $databases; do
  docker exec nora-db-1 pg_dump -U nora -d "$d" -Fc > "$BACKUP/$d.dump"
done
docker exec nora-db-1 pg_dumpall -U nora --globals-only > "$BACKUP/globals.sql"
settings=()
for f in .env config.toml identity.toml policy.toml secret.toml compose.d; do
  if [ -e "$RUNTIME/$f" ]; then settings+=("$f"); fi
done
tar -C "$RUNTIME" -cf "$BACKUP/settings.tar" "${settings[@]}"
tar -C "$RUNTIME" -cf "$BACKUP/state.tar" state
tar -C "$DATA" -cf "$BACKUP/data.tar" .
for v in rustfs:/data voice-sidecar:/var/lib/audio-controller nora-social-write:/app/data; do
  if docker container inspect "${v%%:*}" > /dev/null 2>&1; then
    docker cp "$v" - > "$BACKUP/volume-${v%%:*}.tar"
  fi
done
docker ps -a --no-trunc --filter label=com.docker.compose.project=nora \
  --format '{{.Label "com.docker.compose.service"}} {{.Image}}' > "$BACKUP/images.txt"
```

Copy `state/` whole. Single files out of `state/signal-cli/` can lose the Signal device registration.

**4. Prove it.** Read every dump and archive to its end; `pg_restore --list` reads only the table of contents and
passes a dump that was cut off. Then restore into a throwaway server.

```bash
for f in "$BACKUP"/*.dump; do docker exec -i nora-db-1 pg_restore -f /dev/null < "$f"; done
for f in "$BACKUP"/*.tar; do tar -tf "$f" > /dev/null; done
docker run -d --name nora-rehearsal --network none --shm-size 1g -e POSTGRES_USER=nora -e POSTGRES_DB=nora \
  -e POSTGRES_PASSWORD="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" \
  "$(docker inspect -f '{{.Config.Image}}' nora-db-1)" > /dev/null
until docker exec nora-rehearsal pg_isready -q -h 127.0.0.1 -U nora; do sleep 1; done
docker exec -i nora-rehearsal psql -U nora -d postgres -q < "$BACKUP/globals.sql"
"$RUNTIME/scripts/restore_database.sh" rehearsal --container nora-rehearsal --dump "$BACKUP/nora.dump" < /dev/null
for d in $databases; do
  if [ "$d" = nora ]; then continue; fi
  docker exec nora-rehearsal createdb -U nora -O "$d" "$d"
  docker exec -i nora-rehearsal pg_restore -U nora -d "$d" --exit-on-error < "$BACKUP/$d.dump"
done
docker rm -fv nora-rehearsal > /dev/null
echo "PROVED $BACKUP"
```

`role "nora" already exists` is expected. The set is good only when `PROVED` appears; if a run stopped here, remove
`nora-rehearsal` before the next. The rehearsal needs as much free disk as the databases.

**5. Resume.** The same list that was stopped is started again, because a deploy starts only part of it.

```bash
exec 9>&-
awk '$2 != "db" {print $1}' "$BACKUP/running.txt" | xargs -r docker start
xargs -r systemctl --user start < "$BACKUP/units.txt"
```

Check `/health` and one message, enable `nora-release-poll` again, and leave the shell with `exit`.

## Computer workspaces

Host backup preserves scoped workspaces before destructive lifecycle actions and on its operational schedule.
It is not an off-host guarantee, and it never publishes private browser profiles or credentials to the
artifact catalog.

The scheduled archive, and the one that `nora-computer destroy` takes first, leave out every scope's `browser/`
directory: a Chromium profile is a credential store. **So a destroy loses those sign-ins.** Only
`nora-computer scope backup` takes the whole workspace, browser included; keep that archive on the host.

A scheduled archive accounts for every other regular file, including user-authored files in environments; unsafe links,
sockets and FIFOs may be omitted only with exact receipts. Source inventory reconciles against actual entries and
allowed omissions, so a missing regular file fails rather than creating a plausible-looking backup.

Restore preserves scope ownership and content digests, recreates interpreter and runtime links through their
owning tools and refuses unaccounted paths. A failed backup or restore leaves the prior archive and working
state intact.

A destructive recreate requires a verified backup or an explicit operator decision. Recovery never remaps one
scope into another or trusts a VM-supplied manifest over the source inventory.

For exact `nora-computer backup`, `nora-computer restore`, timer setup and verification commands, see
[deploy/computer/README.md](../../deploy/computer/README.md#backup-and-restore).

## Restore

This replaces what is there. Use the release that made the set (`images.txt`): an older one stops at a newer
schema. The containers and volumes must exist, so on a new server install that release first, with the kept
`.env` and `secret.toml`, and let it start once: Redis and the object store keep the passwords they are first given. To
undo an upgrade, select the older release on `deployments` first ([rollback](#rollback)), but do not deploy it yet.

**1. Put today's state aside.** Do steps 1 to 3 of [Take a backup](#take-a-backup) in a shell of its own. That
set is the way back. Stay in that shell, with everything stopped and the lock held, and name both sets:

```bash
ASIDE="$BACKUP"
BACKUP="$HOME/backups/nora-20260101T000000Z"   # the set to restore
echo "way back: $ASIDE"
```

**When step 3 of the copying fails,** because something is too damaged, open `bash` again and paste step 1 of the backup
with the path it had printed as `BACKUP`, never the set to restore: copying would overwrite it. Do not repeat step 2.
Delete the unfinished file, paste step 3 again without the damaged part (a database: take its name out of the first
command), and then the block above.

**When a later step fails or the script refuses,** that shell closes and the lock is free. Start nothing, and do not
repeat step 1: it would list only the database as running. Remove the reason, open `bash` again, set `DATA` as you did
before, and go on at the step that failed:

```bash
set -euo pipefail
umask 077
RUNTIME="$HOME/workspace/nora"
DATA="$RUNTIME/data"
ASIDE="$HOME/backups/nora-20260102T000000Z"    # the way back, as step 1 printed it
BACKUP="$HOME/backups/nora-20260101T000000Z"   # the set to restore
exec 9>>/tmp/nora-deploy.lock
flock -w 900 9
echo LOCKED
```

To give up instead, set `BACKUP="$ASIDE"` there, do again every step that had begun to change something, the failed
one included, and resume. A database that the way back lacks is still there as `…_before_restore_…`: rename it back.

**2. The database first.** The script may refuse, and then nothing has changed yet. On a **new server only**,
give it the roles before that; `role "nora" already exists` is expected:

```bash
docker exec -i nora-db-1 psql -U nora -d postgres < "$BACKUP/globals.sql"
```

```bash
"$RUNTIME/scripts/restore_database.sh" production \
  --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump "$BACKUP/nora.dump"
```

Go on only after `RESTORED`. If it refused or stopped, read [what the script does](#what-the-restore-script-does).

**3. Ory's databases**, when the set has them. The current ones are kept under another name.

```bash
stamp=$(date +%Y%m%d%H%M%S)
for d in kratos keto hydra; do
  if [ ! -f "$BACKUP/$d.dump" ]; then continue; fi
  there=$(docker exec nora-db-1 psql -U nora -d postgres -XAtc "SELECT count(*) FROM pg_database WHERE datname = '$d'")
  if [ "$there" = 1 ]; then
    docker exec nora-db-1 psql -U nora -d postgres -Xqc "ALTER DATABASE $d RENAME TO ${d}_before_restore_$stamp"
  fi
  docker exec nora-db-1 createdb -U nora -O "$d" "$d"
  docker exec -i nora-db-1 pg_restore -U nora -d "$d" --exit-on-error < "$BACKUP/$d.dump"
done
```

**4. Settings and local files.** The settings are unpacked beside the installation and copied in place, because
containers hold on to the file itself.

```bash
rm -rf "$ASIDE/unpacked"
mkdir "$ASIDE/unpacked"
tar -C "$ASIDE/unpacked" -xf "$BACKUP/settings.tar"
cp -R "$ASIDE/unpacked/." "$RUNTIME/"
find "$DATA" -mindepth 1 -delete
tar -C "$DATA" -xf "$BACKUP/data.tar"
```

This brings back the old `config.toml`. If the script asked for `members = "asked"`, or said to keep recognition off,
set that in it again now, before anything starts.

**5. `state/`, only when it is lost or damaged.** It holds session keys and logins that change with every use.
An older copy offers spent tokens again and can end the Signal, WhatsApp or image sign-in.

```bash
find "$RUNTIME/state" -mindepth 1 -delete
tar -C "$RUNTIME" -xf "$BACKUP/state.tar"
```

**6. The volumes.** Each is emptied first, or files newer than the backup would stay. As a tar stream every file
keeps its owner; copied as plain files, the object store could not write them. A container of its own unpacks
them, because `docker cp` refuses a service that is read-only.

```bash
for v in rustfs:/data voice-sidecar:/var/lib/audio-controller nora-social-write:/app/data; do
  c=${v%%:*} path=${v#*:}
  if [ ! -f "$BACKUP/volume-$c.tar" ]; then continue; fi
  docker run --rm -i --network none --volumes-from "$c" --user 0 --entrypoint sh \
    "$(docker inspect -f '{{.Config.Image}}' nora-db-1)" -c \
    "find $path -mindepth 1 -delete && tar --numeric-owner -xpf - -C $(dirname "$path")" < "$BACKUP/volume-$c.tar"
done
```

**7. Resume** as in step 5 of the backup, with today's list:

```bash
BACKUP="$ASIDE"
```

**To undo an upgrade, use this instead of the backup's step 5.** The newer Nora is still installed, and started once she would
migrate the restored database again. So only what no release owns is started here:

```bash
exec 9>&-
awk '$2 ~ /^(redis|rustfs|embedder|face-recogniser|firecrawl-.*)$/ {print $1}' "$BACKUP/running.txt" | xargs -r docker start
xargs -r systemctl --user start < "$BACKUP/units.txt"
```

Then, in every case, run `DeployStack`, or without Komodo your usual `docker compose up -d`. A container that is only
started keeps the passwords and keys it was made with, not the restored ones. The deploy also starts what is still
stopped, at the selected release, and closes Ory's new databases, which let every role in until then. A role of your
own, such as a monitor, needs `GRANT CONNECT` on them once more.

Then check `/health`, account linkage, one old picture and one permitted message. Keep the set put aside and the
`…_before_restore_…` databases until all of that holds, then drop them.

A backup also brings back the access of its day. Where people have changed since, follow [managed identity
recovery](runbook.md#managed-identity-activation-and-recovery). To take back a setting alone, change that file
and keep the current logins ([credential
recovery](configuration.md#secret-free-functional-readback-and-recovery)).

### What the restore script does

`scripts/restore_database.sh` makes the restored database ready as `nora_restoring` and only then, in one
step, renames the current `nora` to `nora_before_restore_<time>` and the new one to `nora`. It never uses
`pg_restore --clean`: once the database has been migrated past the dump, that fails on renamed objects and
leaves newer tables beside an old `alembic_version`.

- **`rehearsal --container NAME`** restores into another Postgres container. It refuses when NAME is the production
  container or serves the same Postgres server, a physical copy included, or when production cannot be identified.
- **`production --confirm-production CONTAINER_ID`** refuses unless that is the full ID of the one container labelled Compose
  project `nora`, service `db`, and it is running. No setting or environment value moves those labels.

Both stop at the first failure, refuse while anybody is connected to `nora`, look at the containers again
right before the first write, and compare the restored `alembic_version` with the dump's.

| it ended with | what to do |
|---|---|
| `REFUSED` or `NOT RESTORED` | `nora` is as it was. Remove the reason and run it again |
| no `RESTORED`, and there is a **new** `nora_before_restore_…`, made by this run | that one was the live database, and answers given during the run may be in it alone. Drop the `nora` beside it, if there is one, rename it back to `nora`, and run again. An older one is from an earlier restore: leave it |
| `RESTORED` | go on |

What people answered to being [recognised](../design/media/consent.md#whose-yes-it-takes) is carried over from
the replaced database, and the later answer wins, so a no given after the dump stands. It is given to every id
its person had by then.

- **Somebody who said no is not in the dump:** the script refuses, because they would be registered anew without their no.
  Set `[media.recognition] members = "asked"` for Nora and the public door, keep it so, and run it again with `--members-asked`.
- **The dump is older than these answers:** they wait in the table `person_consent_kept`, and a migration takes them in when
  a later release first starts on that database.
- **There is no database to replace:** the answers are lost, and everybody the dump knows is turned off until they turn it on
  themselves. Nobody can tell who said no and is not in it, so keep `members = "asked"` then.

## Upgrades

On a Komodo-managed host, ordinary releases deploy automatically ([Komodo
procedure](../../deploy/komodo/README.md), [GitHub maintenance](github.md#automatic-releases)):

1. Each releasable push to `master` updates the release PR and publishes a patch release when merged.
2. `release-images.yml` builds or reuses images and commits `compose.json` and `release.json` to the `deployments` branch.
3. The `nora-release-poll` Procedure calls `DeployStackIfChanged` every ten minutes. The installed wrapper holds `/tmp/nora-deploy.lock`, validates config, reconciles changed services and writes `/etc/komodo/nora-deploy/release-deploy.json`.

A new release can migrate the database, and there is no way back from that but a backup. **For an upgrade you
may want to undo,** disable `nora-release-poll` before the release is published, take and prove a backup, then
run `DeployStack`.

Three upgrades need extra care before deploying:

- **Protocol changes between Nora and bridges/voice:** follow the stop/replace order in [bridge operations](bridge-operations.md#replacing-the-bridges-together-with-nora).
- **`signal-cli` upgrades:** its store can migrate one way. Take and prove a backup first.
- **From a release that knew workspaces:** the instance takes their place. What stood on the only workspace of
  `policy.toml` moves to the instance, with its history. With several, a statement, a member, a nickname or an
  unfinished change on one of them stops Nora, because moving it would widen it to every unit; she says how many
  stand on which, and moves nothing. What stands on a workspace that `policy.toml` does not name applies to nobody
  today, and goes. Look first; where the file names more than one, no row may name one of those:

  ```bash
  docker exec nora-db-1 psql -U nora -d nora -c "
  SELECT 'statements' AS what, resource_key AS workspace, count(*) FROM access_statement
    WHERE resource_kind = 'workspace' GROUP BY 2
  UNION ALL SELECT 'members', scope_id, count(*) FROM managed_membership
    WHERE scope_kind = 'workspace' AND state = 'member' GROUP BY 2
  UNION ALL SELECT 'nicknames', scope_id, count(*) FROM managed_scoped_name WHERE scope_kind = 'workspace' GROUP BY 2
  UNION ALL SELECT 'unfinished', place->>'id', count(*) FROM managed_operation, LATERAL (VALUES
    (snapshot->'target_scope'), (snapshot->'scope'), (snapshot->'profile_scope')) AS named(place)
    WHERE state <> 'complete' AND place->>'kind' = 'workspace' GROUP BY 2"
  ```

  The way out is to give the same on the units that workspace holds, before the upgrade or once Nora has stopped at
  it. Set the first line to the workspace and to its units in `policy.toml`, and run it once for each workspace. An
  unfinished change is closed as refused, so ask for it again afterwards. Nora takes it from there when she starts.

  ```bash
  workspace=home units=unit-a,unit-b
  docker exec -i nora-db-1 psql -U nora -d nora -1 -v ON_ERROR_STOP=1 -v workspace="$workspace" -v units="$units" <<'SQL'
  INSERT INTO access_statement (subject_id, action, resource_kind, resource_key, effect, source, operation_id)
    SELECT subject_id, action, 'unit', unit, effect, source, operation_id
    FROM access_statement, unnest(string_to_array(:'units', ',')) AS unit
    WHERE resource_kind = 'workspace' AND resource_key = :'workspace' ON CONFLICT DO NOTHING;
  INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source)
    SELECT person_id, 'unit', unit, state, source
    FROM managed_membership, unnest(string_to_array(:'units', ',')) AS unit
    WHERE scope_kind = 'workspace' AND scope_id = :'workspace' AND state = 'member' ON CONFLICT DO NOTHING;
  INSERT INTO managed_membership_support (person_id, scope_kind, scope_id, source)
    SELECT person_id, 'unit', unit, source
    FROM managed_membership_support, unnest(string_to_array(:'units', ',')) AS unit
    WHERE scope_kind = 'workspace' AND scope_id = :'workspace' ON CONFLICT DO NOTHING;
  INSERT INTO managed_scoped_name (person_id, scope_kind, scope_id, nickname, operation_id)
    SELECT person_id, 'unit', unit, nickname, operation_id
    FROM managed_scoped_name, unnest(string_to_array(:'units', ',')) AS unit
    WHERE scope_kind = 'workspace' AND scope_id = :'workspace' ON CONFLICT DO NOTHING;
  DELETE FROM access_statement WHERE resource_kind = 'workspace' AND resource_key = :'workspace';
  DELETE FROM managed_membership WHERE scope_kind = 'workspace' AND scope_id = :'workspace';
  DELETE FROM managed_membership_support WHERE scope_kind = 'workspace' AND scope_id = :'workspace';
  DELETE FROM managed_scoped_name WHERE scope_kind = 'workspace' AND scope_id = :'workspace';
  UPDATE managed_operation SET state = 'complete', outcome = 'denied', detail = 'unknown-scope', updated_at = now()
    WHERE state <> 'complete' AND jsonb_build_object('kind', 'workspace', 'id', :'workspace')
      IN (snapshot->'target_scope', snapshot->'scope', snapshot->'profile_scope');
  SQL
  ```

  A `scope` of kind `workspace` in `config.toml` stops Nora from then on. Where `policy.toml` names one workspace, it
  is `{ kind = "instance", id = "instance" }`. Where it names several, the instance would widen the rule to every unit:
  name each unit of that workspace there with a scope, or a rule, of its own. The `workspace` keys of `policy.toml`
  have to stay as they are until Nora has started once, which is how she knows what there was. After that they mean
  nothing; keep them while you may want to [go back](#back-to-a-release-that-knew-workspaces).

Verify every deploy by comparing `deployments`' `release.json` against
`/etc/komodo/nora-deploy/release-deploy.json`, running container images, `/app/nora/version.json`, and
`/health` ([nora-deploy step 2](../../.agents/skills/nora-deploy/SKILL.md#2-read-back-the-selected-release)).

## Rollback

Revert the selecting commit on `deployments`, then let `nora-release-poll` apply it or run manual native `DeployStack`.

Rollback selects an older image bundle only. It does **not** roll back:

- **Database schema.** Alembic migrations upgrade forward on startup. Compare `nora/infra/sql/migrations/versions/` in both releases before reverting; if the newer release added a migration, roll forward or [restore](#restore) a matching backup instead.
- **Ory's schemas and the `signal-cli` store.** Both move forward only; the way back is the matching backup.
- **Host configuration or secrets.** Revert `config.toml`, `policy.toml`, `identity.toml`, `secret.toml`, or `.env` separately under the deploy lock with a scoped reload request ([nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change)).
- **Rotating OAuth state.** Keep the current rotating state so a spent token is not replayed.

The installed wrapper refuses only an identical failed fingerprint; it does not enforce version order.

### Back to a release that knew workspaces

Restoring the backup set is the whole way back. This one keeps what was written since, and holds while no later
migration has run. An older Keto model follows none of the newer entries, so somebody denied on the instance would be let
in, and the older Nora could not delete them. So Keto is emptied before the older release starts: until that has published,
everybody is refused.

1. Every unit in `policy.toml` needs its `workspace` again. A change that is unfinished on the instance stops the way
   back; Nora finishes one within minutes, so let her run until this counts 0:

   ```bash
   docker exec nora-db-1 psql -U nora -d nora -c "SELECT count(*) FROM managed_operation, LATERAL (VALUES
     (snapshot->'target_scope'), (snapshot->'scope'), (snapshot->'profile_scope')) AS named(place)
     WHERE state <> 'complete' AND place->>'kind' = 'instance'"
   ```

2. Do steps 1 to 4 of [Take a backup](#take-a-backup) and stay in that shell. Only the database runs now, and nothing
   may start before the last step: Nora would publish what the older release cannot read.
3. Take back *manage settings* and *manage credentials* from whoever holds them. The older release knows neither.

   ```bash
   docker exec nora-db-1 psql -U nora -d nora -c \
     "DELETE FROM access_statement WHERE action IN ('manage_settings', 'manage_credentials')"
   ```

4. Move the rows back, in a container of its own from the newer image. What stands on the instance goes to each
   workspace, with its history.

   ```bash
   export DATABASE_URL="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' nora | sed -n 's/^DATABASE_URL=//p')"
   docker run --rm -i --network container:nora-db-1 --volumes-from nora:ro -e DATABASE_URL \
     --entrypoint /app/.venv/bin/python "$(docker inspect -f '{{.Image}}' nora)" - <<'PY'
   import os
   from alembic import command
   from alembic.script import ScriptDirectory
   from nora.infra.sql.migrations_runner import alembic_config
   from nora.policy import load_policy
   config = alembic_config(os.environ["DATABASE_URL"], workspaces=load_policy("/app/policy.toml").workspaces)
   instance, = (step for step in ScriptDirectory.from_config(config).walk_revisions() if step.revision.endswith("_instance"))
   command.downgrade(config, instance.down_revision)
   print("BACK at", instance.down_revision)
   PY
   unset DATABASE_URL
   ```

5. Only after `BACK`, empty Keto.

   ```bash
   docker exec nora-db-1 psql -U nora -d keto -c 'TRUNCATE keto_relation_tuples'
   ```

6. Select the older release as above, free the lock with `exec 9>&-` and run `DeployStack`. Do not start the stopped
   containers yourself: they are the newer release, and Nora would migrate again. What the deploy leaves stopped is in
   `$BACKUP/running.txt`. Nora publishes when she starts; then ask for one permitted and one refused message.
