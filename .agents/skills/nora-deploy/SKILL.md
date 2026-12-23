---
name: nora-deploy
description: Follows automatic Nora deployment and verifies it when required; handles explicit manual deployment, host config changes and failure recovery. Confirms Komodo owns the installation, serializes deployment, validates config and reads back owned services. Load for deploy, ship, rebuild, recreate, restart or live config edits. Not for trace/metric/row evidence (nora-readback).
---

# nora-deploy

PostgreSQL init/process-ownership changes require a planned database recreation;
a merge or application image rollout does not apply them. Preserve the database
volume, obtain operator coordination, and read back Docker `HostConfig.Init` plus
an uninterrupted backend before claiming the ownership repair is live.

Check [deployment authority](../../../docs/engineering/orchestration.md#escalation) before acting.
Ordinary merged code, doctrine, Dreamer and runtime skills ship through the
release/image/Komodo pipeline. Do not add a manual deploy to the landing flow.
Use deployment read-back when acceptance requires live evidence. Manual dispatch,
rebuild or recreation is reserved for an explicit operator request, host config
changes or failure recovery; the procedures below do not expand task scope.

Examples: SSH alias `nora-host`, runtime root `~/workspace/nora`; substitute installed paths.
Background: `AGENTS.md`, `docs/engineering/conventions-rationale.md`, `docs/operations/runbook.md` (§3/3b).

- Run multi-line work as `ssh nora-host bash -s <<'EOF' ... EOF`, never a long
  `ssh nora-host '...'` ([host notes](reference.md)).
- Capture every rc before reading its log: `cmd > log 2>&1; RC=$?`. Never pipe
  a step whose success matters.
- Report each item as VERIFIED (with the reading), UNVERIFIED (why) or FAILED.

## 0. Confirm Komodo owns deployment

Inspect production `/etc/komodo/nora-deploy/{release-deploy,release-attempt}.json`
on the host (through existing Periphery if needed); never use rehearsal state.
Unreadable state, unavailable Periphery or both files absent is UNVERIFIED: stop
and report it, since Komodo is the only deployment path.
An outstanding attempt requires native failure recovery, even without a success receipt.

**Receipt exists: Komodo owns deployment.** Use the existing production Stack and
runtime root, following [the procedure](../../../deploy/komodo/README.md):

- Code, doctrine, Dreamer and runtime skills ship through a complete release or
  manually selected master bundle and native Stack deployment. A master pull alone
  changes none of those image-owned files; never rebuild local tags or restore source mounts.
- Config/identity/policy edits follow step 3: hot-reloaded edits need no Stack
  call; restart-only and loaded-once edits use the scoped reload request and manual
  `DeployStack` even when Git files have not changed. Hold the shared lock for file
  edits, then **release it before calling the native Stack**: its wrapper acquires
  the same lock and validates again.
- Rollback reverts the selecting commit on `deployments`, then uses the native
  Stack. This does not roll back database schema or host config (step 4).

## 1. What deploys

Deployment starts at a complete bundle that Stack `nora-releases` reads from the
`deployments` branch: a published stable Release or an owner-dispatched master
snapshot. A master push builds and deploys nothing directly: it prepares release
metadata, and only the published Release triggers `release-images.yml`, which
commits `compose.json` and `release.json` after every image finishes. Release
policy, breaking-change notes and standing authority belong to `nora-release`;
bundle publication to [the Komodo flow](../../../deploy/komodo/README.md#ownership-and-flow).

The owner's snapshot entry follows [Manual Deploy master](../../../deploy/komodo/README.md#manual-deploy-master).
Keep `MASTER_DEPLOY_ENABLED` absent/false until the operator verifies the reviewed
**installed** wrapper outside the fetched clone: the old wrapper refuses snapshot
stamps, and merging the source does not install it. Preserve `RELEASE_IMAGES_ENABLED`.
Publication is not deployment; an identical-source rerun is refused without claiming success.

The enabled `nora-release-poll` Procedure calls `DeployStackIfChanged` every ten
minutes. Let it apply ordinary releases. Use native `DeployStack` manually only
for an explicit operator request, host config changes or failure recovery.
The installed wrapper holds the shared deploy lock, validates config, reconciles
changed services through native Compose and verifies the whole owned cohort, then
writes `release-deploy.json`.

## 2. Read back the selected release

Compare `deployments`' `release.json` version, source SHA and image digests with
`/etc/komodo/nora-deploy/release-deploy.json`, every owned service's running image
and Nora's live `/app/nora/version.json` stamp. Check health and restarts too;
a successful workflow or an old receipt alone does not prove deployment.
Follow [the installed procedure](../../../deploy/komodo/README.md#failure-and-recovery).
Then prove the requested behaviour through `nora-readback` when applicable.

## 3. Config change

`~/workspace/nora` remains the live runtime root for `config.toml`, `policy.toml`,
`identity.toml`, `secret.toml`, `.env`, `data/` and `state/`, plus infrastructure and the
computer unit. **Do not delete or reset it.** Doctrine and Dreamer are image-owned in
Komodo mode; a host `git pull` does not update them.

**Select the authority first.** `[identity] backend` decides who owns bindings and
access. In `file` mode, `identity.toml` and `policy.toml` grants are file edits. In
`managed` mode, person/account bindings and scoped access belong to the managed
services and a file edit does not change them
([configuration](../../../docs/operations/configuration.md#managed-identity-and-access)).
Changing the backend is a restart boundary.

**Edit under the lock.** Hold `flock -o -E 75 -w 900 /tmp/nora-deploy.lock`. Back up
first, edit a candidate copy, validate it through the running container, then copy
it into place in situ (preserving the mount inode). On failure restore the backup
under the lock. Never `sed -i` the live file: it writes a new inode that a running
container never sees. Never bind-mount from `~/workspace/nora` to validate: Docker
creates a missing source as root.

**Then branch once on what the edit touches** ([live policy change](../../../docs/design/identity/resources.md#live-policy-change)):

| edit | applies by | after the copy |
|---|---|---|
| `identity.toml` / `policy.toml`: rooms, admission, people, accounts, names, labels, tools, trust flags | in-process hot reload within three seconds | release the lock; read each consumer's `nora_config_reloads_total` `applied` outcome and `/health` config staleness (`stale` false with a non-null `disk_mtime`; a null `disk_mtime` proves nothing). `refused` keeps the last good file: fix or restore the copy |
| workspace structure, a unit's workspace, which unit is primary (outcome `restart_required`, which refuses the whole file) | restart only | scoped reload request |
| `config.toml`, `secret.toml`, `.env` | loaded once | scoped reload request |

**Scoped reload request.** While still locked, write mode-0600
`/etc/komodo/nora-deploy/config-reload.json` naming the files, e.g.
`{"files":["config.toml"]}`: names only, no values or private hashes. Release the
lock, then run manual native `DeployStack`: the wrapper reacquires it, validates
again and force-recreates only owned readers of the named files
([procedure](../../../deploy/komodo/README.md#loaded-once-host-file-reload)). Without
the request unchanged containers retain their IDs and loaded-once state. The
request clears only after verified success. Then repeat receipt, image, health and
process-config readback; on failure use native Stack recovery.

Secret delivery, the installed helper and credential recreation follow
[configuration](../../../docs/operations/configuration.md#host-migration-and-installed-files);
`.env`-only examples are legacy compatibility. Never print values or copy rotating
OAuth state into the bootstrap source.

## 4. Rollback

Revert the selecting commit on `deployments` to select a previous complete image
bundle. Wait for the poller or use manual native `DeployStack`, then repeat step 2.
The wrapper refuses only an identical failed fingerprint; it does not enforce
version order. Preserve failure evidence and follow native recovery for a retry.

A revert does **not** roll back database schema: migrations upgrade to head on
startup. It also does not roll back host config. Check schema/config compatibility
before selecting an older bundle; otherwise roll forward or use a coordinated,
tested database restore. Never use local retag/recreate commands. A revert PR that
rolls forward keeps its migration file: the database is already at that revision.
