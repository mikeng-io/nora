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

All Nora state lives under one runtime root (for example `~/workspace/nora/`), in Docker volumes owned by Compose project `nora`, and (when installed) in the computer VM's workspaces. Back them up together so database rows, media blobs, sessions and credentials stay consistent.

## What must be backed up together

| store | location | notes |
|---|---|---|
| PostgreSQL (`nora`) | named volume `db-data` (`/var/lib/postgresql`) | message record, Cognitive Graph, operations and access |
| Ory databases (`kratos`, `keto`, `hydra`) | same `db` service (`db-data`) | present only when managed identity or the issuer is installed ([ory](ory.md)); each database is owned by its own role (`kratos`, `keto`, `hydra`) |
| Object store | named volume `rustfs-data` (`rustfs:/data`) | media and file bytes referenced by hash from PostgreSQL |
| Settings and credentials | `.env`, `config.toml`, `identity.toml`, `policy.toml`, `secret.toml` | keep `secret.toml` mode `0600`; includes `ORY_HYDRA_PAIRWISE_SALT` (required for stable pairwise subject identifiers) and rotating OAuth state |
| Data bind mount | `${NORA_DATA_HOST_ROOT:-./data}` (`/app/data`) | Nora's local data directory; back up any custom `NORA_DATA_HOST_ROOT` separately |
| State bind mount | `./state` (`/app/state`) | includes `state/signal-cli/` (the full Signal device store), `state/whatsapp/`, `state/instagram/`, and `state/bridge/` journals/attachments |
| Audio controller state | named volume `audio-controller-state` (`voice-sidecar:/var/lib/audio-controller`) | optional; present only when Discord voice is installed |
| Computer workspaces | host archives in `~/nora-backups/computer-workspace/` | backed up through `nora-computer`, separate from the Compose dump (see [Computer workspaces](#computer-workspaces)) |

Store every backup outside the runtime root, access-restricted (mode `0700`) and encrypted at rest. Record the deployed release version and source commit from `/etc/komodo/nora-deploy/release-deploy.json` alongside it.

Do not assume Redis (`redis-data`) substitutes for PostgreSQL or bridge journals; PostgreSQL and RustFS cannot be rebuilt and must match each other.

## Coordinated backup

Coordinate maintenance with Komodo so an automatic release cannot race the backup:

1. Disable the `nora-release-poll` Procedure and wait for any active deploy to finish.
2. Acquire the shared deploy lock (`flock -o -E 75 -w 900 /tmp/nora-deploy.lock`) for the backup window.
3. Stop writer services by name (never run project-wide `docker compose down`, `--remove-orphans`, or volume pruning):
   - Application cohort: `nora`, `presence`, `analytics`, `app`, `http-egress`, `stt`, `voice-sidecar`, `voice-wake`, `signal-bridge`, `discord-bridge`, `whatsapp-bridge`, `instagram-bridge`, `bridge-projection` (plus `telegram-bridge`, `face-recogniser`, and Ory services when installed).
4. Keep `db` running and dump PostgreSQL with the host helper (`scripts/secret_delivery.py --compose-exec`):

```bash
RUNTIME="$HOME/workspace/nora"
BACKUP="$HOME/backups/nora-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 -p "$BACKUP"
cp /etc/komodo/nora-deploy/release-deploy.json "$BACKUP/release-deploy.json"
python3 "$RUNTIME/scripts/secret_delivery.py" --runtime-root "$RUNTIME" \
  --compose-exec -T db pg_dump -U nora -d nora -Fc > "$BACKUP/postgres.dump"
```

When Ory is installed, dump `kratos`, `keto`, and `hydra` separately from the same `db` container using their owning roles (or the Postgres superuser) before stopping `db`.

5. Archive settings, `state`, `data`, RustFS, and (when installed) `audio-controller-state`:

```bash
cd "$RUNTIME"
config_files=(.env config.toml identity.toml policy.toml)
[ ! -f secret.toml ] || config_files+=(secret.toml)
tar -czf "$BACKUP/config-state-data.tar.gz" "${config_files[@]}" state data
docker cp rustfs:/data "$BACKUP/rustfs"
# If voice is installed:
# docker cp voice-sidecar:/var/lib/audio-controller "$BACKUP/audio-controller"
```

6. Verify every command exited `0`, confirm the dump is non-empty and readable (`docker exec -i nora-db-1 pg_restore --list < "$BACKUP/postgres.dump" > /dev/null`), and test `tar -tzf "$BACKUP/config-state-data.tar.gz" > /dev/null`.
7. Release the deploy lock, resume services through Komodo `DeployStack`, verify `/health` and one admitted message, then re-enable `nora-release-poll`.

Preserve the complete `state/signal-cli/` directory; copying individual files inside it can lose the device registration.

## Computer workspaces

Host backup preserves scoped workspaces before destructive lifecycle actions and on its operational schedule. It is not an off-host guarantee, and it never publishes private browser profiles or credentials to the artifact catalog.

The scheduled archive excludes every scope's `browser/` directory — a Chromium profile is a credential store — while the archive taken before a destructive lifecycle action is complete, browser profiles included, and stays host-private. It accounts for every regular file, including user-authored files in environments; unsafe links, sockets and FIFOs may be omitted only with exact receipts. Source inventory reconciles against actual entries and allowed omissions, so a missing regular file fails rather than creating a plausible-looking backup.

Restore preserves scope ownership and content digests, recreates interpreter and runtime links through their owning tools and refuses unaccounted paths. A failed backup or restore leaves the prior archive and working state intact.

A destructive recreate requires a verified backup or an explicit operator decision. Recovery never remaps one scope into another or trusts a VM-supplied manifest over the source inventory.

For exact `nora-computer backup`, `nora-computer restore`, timer setup and verification commands, see [deploy/computer/README.md](../../deploy/computer/README.md#backup-and-restore).

## Restore

Rehearse restores on an isolated Postgres container before touching production. Never use `pg_restore --clean`: when the database has migrated past the dump, `--clean` fails on objects renamed by later migrations and leaves mixed tables under an old `alembic_version`.

`scripts/restore_database.sh` restores into a staging database (`nora_restoring`) and swaps it into place as `nora`, keeping the previous database renamed aside as `nora_before_restore_<timestamp>`. It checks the restored `alembic_version` against the dump's and refuses any failure:

- **Rehearsal:**
  ```bash
  "$RUNTIME/scripts/restore_database.sh" rehearsal --container <other-pg-container> --dump "$BACKUP/postgres.dump"
  ```
  Refuses if the target is the production container or shares its Postgres `system_identifier`.
- **Production** (with `nora-release-poll` disabled, deploy lock held, and all writers stopped):
  ```bash
  tar -C "$RUNTIME" -xzf "$BACKUP/config-state-data.tar.gz"
  docker cp "$BACKUP/rustfs/." rustfs:/data
  # If saved:
  # docker cp "$BACKUP/audio-controller/." voice-sidecar:/var/lib/audio-controller
  "$RUNTIME/scripts/restore_database.sh" production \
    --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump "$BACKUP/postgres.dump"
  ```

Resume only after the script prints `RESTORED`. If it exits without `RESTORED` and a `nora_before_restore_*` database exists, follow the recovery steps in [runbook §9](runbook.md#9-where-does-everything-live-read-this-first-months-later).

Recognition consent answers are carried over from the replaced database (the later answer wins). If somebody who said no is missing from the dump, the script refuses before modifying anything; set `[media.recognition] members = "asked"` for Nora and the public door, keep it set, and re-run with `--members-asked`.

For an ordinary config rollback, keep current rotating OAuth state rather than restoring an older chain ([credential recovery](configuration.md#secret-free-functional-readback-and-recovery)). After restoring, resume through Komodo `DeployStack`, verify `/health`, account linkage and one admitted message, and re-enable `nora-release-poll`. Drop `nora_before_restore_*` only after verification.

## Upgrades

On a Komodo-managed host, ordinary releases deploy automatically ([Komodo procedure](../../deploy/komodo/README.md), [GitHub maintenance](github.md#automatic-releases)):

1. Each releasable push to `master` updates the release PR and publishes a patch release when merged.
2. `release-images.yml` builds or reuses images and commits `compose.json` and `release.json` to the `deployments` branch.
3. The `nora-release-poll` Procedure calls `DeployStackIfChanged` every ten minutes. The installed wrapper holds `/tmp/nora-deploy.lock`, validates config, reconciles changed services and writes `/etc/komodo/nora-deploy/release-deploy.json`.

Two upgrades need extra care before deploying:

- **Protocol changes between Nora and bridges/voice:** follow the stop/replace order in [bridge operations](bridge-operations.md#replacing-the-bridges-together-with-nora).
- **`signal-cli` upgrades:** take and verify a backup of `state/signal-cli/` outside the checkout first. Store migrations inside `signal-cli` can be one-way.

Verify every deploy by comparing `deployments`' `release.json` against `/etc/komodo/nora-deploy/release-deploy.json`, running container images, `/app/nora/version.json`, and `/health` ([nora-deploy step 2](../../.agents/skills/nora-deploy/SKILL.md#2-read-back-the-selected-release)).

## Rollback

Revert the selecting commit on `deployments`, then let `nora-release-poll` apply it or run manual native `DeployStack`.

Rollback selects an older image bundle only. It does **not** roll back:

- **Database schema.** Alembic migrations upgrade forward on startup. Compare `nora/infra/sql/migrations/versions/` in both releases before reverting; if the newer release added a migration, roll forward or restore a matching backup instead.
- **Host configuration or secrets.** Revert `config.toml`, `policy.toml`, `identity.toml`, `secret.toml`, or `.env` separately under the deploy lock with a scoped reload request ([nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change)).
- **Rotating OAuth state.** Keep the current rotating state so a spent token is not replayed.

The installed wrapper refuses only an identical failed fingerprint; it does not enforce version order.
