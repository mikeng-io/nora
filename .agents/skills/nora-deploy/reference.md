# nora-deploy: reference host notes

The host notes apply in both modes. Everything under
[Legacy checkout mode](#legacy-checkout-mode) applies only where SKILL step 0 confirmed
checkout mode; Komodo installations follow SKILL steps 1–4.

- A host login shell may be zsh, where an unquoted `$VAR` holding several args
  reaches the program as one. Use `bash -s` with a heredoc or `bash -c` to make
  the command interpreter explicit.
- On hosts with filtered DNS, a blocked domain may resolve to `0.0.0.0` and fail
  like a refused connection. `getent ahosts <domain>` against
  `dig +short <domain> @1.1.1.1` tells them apart; the fix is the operator's.
- Every compose `build:` sets `network: host` (operational constraint 1), so
  `docker compose build` needs no flag. `scripts/build-image.sh`, which
  `docs/operations/runbook.md` 3b uses, builds the same unstamped `nora:latest`.
- Container python is `/app/.venv/bin/python`. `uv run` in the container
  installs dev extras over the live venv.

## Heredoc stdin

`ssh nora-host bash -s <<'EOF'` feeds the script on stdin, and the docker client
drains stdin whenever interactive is on, which `docker compose exec` has by
default (`-T` only drops the TTY), even when the container never reads it. The
exec swallows the REST OF THE SCRIPT and ssh exits 0: a validation can print `ok`
while nothing after it runs. Put `</dev/null` on every `docker compose exec`,
`docker exec -i` and `docker compose run` in a heredoc or piped script (`cp`,
`logs`, `up -d` and `inspect` measured harmless), and read the log for `VAL_RC=` /
`UP_RC=`, never the ssh rc alone.

## Lock

Every locked script runs as `ssh nora-host "$LOCK bash -s"` with
`LOCK='flock -o -E 75 -w 900 /tmp/nora-deploy.lock'`. `-o` closes the lock's
descriptor before the script runs, so nothing it starts can inherit the lock: an
inherited lock outlives the deploy in a long-lived child (a sandbox process, a
containerd shim), and every later deploy times out on a lock no deploy holds.
Exit 75 is a held lock. If no `docker build` or `docker compose up` is running
and `fuser -v /tmp/nora-deploy.lock` names a long-lived process, the lock
leaked from a script without `-o`: tell that process's owner; never kill it.

## Legacy checkout mode

Komodo is the normal deployment path. This procedure serves only an installation
where SKILL step 0 confirmed both Komodo state files absent; never apply it to a
Komodo installation. Do not delete or reset `~/workspace/nora`: it remains a live
runtime root. The force-recreate commands require a runtime `.env` sufficient for
Compose interpolation (see
[configuration](../../../docs/operations/configuration.md#host-migration-and-installed-files)).
Use the Compose file at the chosen revision to identify any external networks.

### Change selection

| changed | reaches the process through | needs |
|---|---|---|
| `nora/` (except doctrine, dreamer), `nora/skills`, `evals/`, `pyproject.toml`, `uv.lock` | `COPY` in the `Dockerfile` | rebuild `nora:latest`, recreate `nora presence analytics` (step 3) |
| `nora/doctrine`, `nora/dreamer` | directory bind-mount, `reload = "mtime"` in the live config | pull only (step 4), for an edit. Never for deleting or renaming a dreamer file the code maps (a skill in `AGENDA_SKILLS`, `cognition-prelude`): the running image fails at its next start or session; image and pull together |
| `config.toml`, `identity.toml`, `policy.toml` | file mounts in each reader | host edit (step 5) |
| `deploy/<svc>/`, `app/` | that service's own `build:` image | `docker compose build <svc>`, recreate it |

Readers of a host file come from the Compose file at the selected revision, never
from a fixed list. Step 5 derives the running ones:

```bash
docker compose config --format json </dev/null | jq -r --arg f config.toml \
  '.services | to_entries[] | select(any(.value.volumes[]?; .type == "bind" and (.source | endswith("/" + $f)))) | .key'
```

A mount names a possible reader, not how it applies a change. `config.toml`,
`secret.toml` and `.env` are loaded once: recreate every reader. A valid
`identity.toml` / `policy.toml` edit hot-reloads only in a process that reports
`nora_config_reloads_total` for that file; recreate any reader that does not, and
every reader for a restart-only edit (SKILL step 3).

- Pull plus `restart` deploys no code: the old image keeps running.
- `--force-recreate nora` alone leaves `presence` and `analytics` on the old
  image, and they crash-loop on a new config key.
- `nora`, `voice-sidecar` and `voice-wake` images move together or not at all
  (`docs/operations/runbook.md` 3b). Music lives in `voice-sidecar`: restarting `nora`
  fixes nothing there.
- A read through `docker compose exec` proves the FILE, not the process. A
  loaded-once file is in effect only in a container started after the edit.

### 1. The change is merged

```bash
gh pr view <N> --json state,mergeCommit -q '.state+" "+.mergeCommit.oid'
```

Check: `MERGED <sha>`. Keep it as `SHA`; step 3 proves nora-host's HEAD contains it.

### 2. One deployer at a time, in checkout mode

Every checkout deploy, config edit and rollback holds the shared lock through
util-linux `flock` and refuses unlocked Docker build/up ([Lock](#lock)). Under the
lock, before any mutation, each script first rechecks the mode: the installation can
change between step 0 and the lock. Set both once:

```bash
LOCK='flock -o -E 75 -w 900 /tmp/nora-deploy.lock'
MODE_CHECK='for d in /etc/komodo /etc/komodo/nora-deploy; do
  [ ! -e "$d" ] || { [ -r "$d" ] && [ -x "$d" ]; } || { echo "MODE_UNKNOWN $d"; exit 15; }
done
for f in release-deploy.json release-attempt.json; do
  [ ! -e "/etc/komodo/nora-deploy/$f" ] || { echo "KOMODO_MODE $f"; exit 15; }
done'
```

Every script below runs as `: "${MODE_CHECK:?…}" && { printf '%s\n' "$MODE_CHECK";
cat <<'EOF' … EOF } | ssh nora-host "$LOCK bash -s"`, so the check runs inside the
lock, and an unset or empty `MODE_CHECK` stops the command before `ssh` runs.
`KOMODO_MODE` or `MODE_UNKNOWN` (exit 15): nothing changed; stop and return to
SKILL step 0. Unreadable state is never checkout mode.

### 3. Build, recreate, verify (one locked script)

```bash
: "${MODE_CHECK:?set MODE_CHECK, step 2}" && { printf '%s\n' "$MODE_CHECK"; cat <<'EOF'
set -u
if pgrep -af 'docker( compose)? (build|up)'; then echo "UNLOCKED_DEPLOY_RUNNING"; exit 75; fi
cd ~/workspace/nora || exit 1
git fetch -q --tags origin || { echo "FETCH_FAILED"; exit 2; }
git status -sb | head -1
AHEAD=$(git rev-list --count origin/master..HEAD)
DIRTY=$(git status --porcelain --untracked-files=no)
if [ "$AHEAD" != 0 ] || [ -n "$DIRTY" ]; then echo "CHECKOUT_NOT_CLEAN ahead=$AHEAD"; echo "$DIRTY"; exit 3; fi
git merge -q --ff-only origin/master || { echo "FF_FAILED"; exit 4; }
git merge-base --is-ancestor "$SHA" HEAD || { echo "SHA_NOT_IN_HEAD"; exit 5; }
git log --oneline -1
V=; rm -f nora/version.json; python3 scripts/gen_version_manifest.py && V=$(python3 -c 'import json; print(json.load(open("nora/version.json"))["version"])'); echo "VERSION=${V:-unstamped}"  # DEC-314
T=$(mktemp -d) || exit 6; trap 'rm -rf "$T"' EXIT
NORA_VERSION=$V NORA_GIT_SHA=$(git rev-parse HEAD) NORA_BUILT_AT=$(date -u +%FT%TZ) docker compose build nora > "$T/build.log" 2>&1; BUILD_RC=$?
echo "BUILD_RC=$BUILD_RC"; grep -E 'Built|ERROR' "$T/build.log" | tail -n 3
[ "$BUILD_RC" = 0 ] || exit 6
cp config.toml "$T/live.toml" && chmod 0644 "$T/live.toml" || exit 14   # never bind-mount from the checkout
docker run --rm -v "$T/live.toml":/tmp/live.toml:ro --entrypoint /app/.venv/bin/nora nora:latest \
  config validate --config /tmp/live.toml </dev/null; CFG_RC=$?
echo "CFG_RC=$CFG_RC"; [ "$CFG_RC" = 0 ] || { echo "LIVE_CONFIG_REFUSED_BY_NEW_IMAGE"; exit 14; }
docker compose up -d --force-recreate nora presence analytics; UP_RC=$?
echo "UP_RC=$UP_RC"; [ "$UP_RC" = 0 ] || exit 7
python3 scripts/verify-deploy.py; VD_RC=$?
echo "VD_RC=$VD_RC"; [ "$VD_RC" = 0 ] || exit "$VD_RC"
H=$(git rev-parse --short HEAD); docker tag nora:latest "nora:sha-$H" || { echo TAG_FAILED; exit 8; }
mkdir -p ~/nora-backups && echo "$(date -Is) $H $(docker image inspect -f '{{.Id}}' nora:latest)" \
  >> ~/nora-backups/deploys.log || { echo LOG_FAILED; exit 13; }
tail -n 2 ~/nora-backups/deploys.log
EOF
} | ssh nora-host "SHA=$SHA ${LOCK:?set LOCK, step 2} bash -s" > deploy.log 2>&1
DEPLOY_RC=$?; echo "DEPLOY_RC=$DEPLOY_RC"; cat deploy.log
```

Check: `DEPLOY_RC=0`; `VERSION=vX.Y.Z[-N-g<sha>]` (`unstamped` deploys by design: read why above); `BUILD_RC=0 UP_RC=0 VD_RC=0`; every `nora:latest`
container `ok`; the log's last line names this commit. Only a VERIFIED deploy
is tagged and logged, so a failed one is never a rollback target (step 6). On failure:

- Exit 75 with no output / `UNLOCKED_DEPLOY_RUNNING`: another deploy is live.
  Wait, then rerun; never kill it. A leaked lock: [Lock](#lock).
- Exit 15: step 2.
- `LIVE_CONFIG_REFUSED_BY_NEW_IMAGE`: master changed a config key the live file
  still has; nothing was recreated ([below](#live_config_refused_by_new_image)).
- `CHECKOUT_NOT_CLEAN`: the checkout holds someone else's work, as unpushed
  commits (`ahead`), uncommitted changes, or both. Stop and report the ahead count
  and the listed paths privately to the operator; the owner resolves both. Rerun
  only once `ahead=0` and the tree is clean. Never push, commit, reset, stash or
  force it yourself.
- `FETCH_FAILED`, `FF_FAILED`, `UP_RC` nonzero: [Other step 3 failures](#other-step-3-failures).
- `VD_RC=1`: `STALE` names a container to recreate, `DOWN` says
  `docker logs <name> --tail 30`. Fix and rerun `verify-deploy.py` until 0.
  `VD_RC=2`: no container declares `nora:latest`.

Other images (voice, the rest): [Other images](#other-images).

Then prove THIS change works: the one metric, row, trace or log line that only
the new code produces (nora-readback). The deploy is not done without it.

### 4. Doctrine or dreamer only

Run step 3's script, mode check included, up to `git log --oneline -1` (no tag,
build or up). Check: `curl -s localhost:9100/health | jq -r .doctrine_sha256` differs from its
value before the pull, and `nora_doctrine_reload_failures_total` in
`localhost:9100/metrics` did not move (a bad parse keeps the last good
doctrine, `docs/operations/runbook.md` section 2). A dreamer objective shows at its next
pass: read that pass's trace (nora-readback).

### 5. Config-only change

`nora config set` inside the container fails `EBUSY` on the file bind-mount, so
the CLI validates and the host edits. Edit a COPY, validate the copy through the
running container, and only then put it in place; a bad key reaches no process,
and the backup comes back on any failure. The log carries line numbers and
statuses, never values:

```bash
: "${MODE_CHECK:?set MODE_CHECK, step 2}" && { printf '%s\n' "$MODE_CHECK"; cat <<'EOF'
set -u
cd ~/workspace/nora || exit 1
CFG_JSON=$(docker compose config --format json </dev/null) || { echo COMPOSE_CONFIG_FAILED; exit 1; }
RUNNING=$(docker compose ps --services --status running </dev/null) || { echo PS_FAILED; exit 1; }
READERS=$(printf '%s\n' "$CFG_JSON" | jq -r '.services | to_entries[] | select(any(.value.volumes[]?; .type == "bind" and (.source | endswith("/config.toml")))) | .key' \
  | grep -Fx -f <(printf '%s\n' "$RUNNING") | tr '\n' ' ')
[ -n "$READERS" ] || { echo NO_RUNNING_READERS; exit 1; }; echo "READERS=$READERS"
T=$(mktemp -d) || exit 1; C="$T/config.toml"; IN=/tmp/config.candidate.toml   # IN: the container's copy
trap 'rm -rf "$T"; docker compose exec -T --user root nora rm -f "$IN" </dev/null >/dev/null 2>&1' EXIT
mkdir -p ~/nora-backups; B=~/nora-backups/config.toml.$(date +%Y%m%dT%H%M%S)
cp config.toml "$B" && cp config.toml "$C" && chmod 0644 "$C" || { echo BACKUP_FAILED; exit 1; }
grep -n '^<key> *=' "$C" | cut -d: -f1   # line numbers only; several: pick one
sed -i '<line>s/^<key> = .*/<key> = <value>/' "$C" || { echo EDIT_FAILED; exit 9; }
DF=$(diff "$B" "$C"); DIFF_RC=$?
[ "$DIFF_RC" = 1 ] && [ "$(printf '%s\n' "$DF" | grep -c '^[<>]')" = 2 ] && printf '%s\n' "$DF" | grep -qx '<line>c<line>' \
  || { echo "NOT_ONE_LINE_CHANGE DIFF_RC=$DIFF_RC"; exit 9; }
echo "CHANGED_LINE=<line>"
docker compose cp "$C" nora:"$IN" </dev/null || { echo CANDIDATE_COPY_FAILED; exit 1; }
docker compose exec -T nora /app/.venv/bin/nora config validate --config "$IN" </dev/null; VAL_RC=$?
docker compose exec -T --user root nora rm -f "$IN" </dev/null || echo "CONTAINER_COPY_NOT_REMOVED"
echo "VAL_RC=$VAL_RC"; [ "$VAL_RC" = 0 ] || { echo "INVALID, live file untouched"; exit 9; }
COPIED_AT=$(date -u +%s)
if cp "$C" config.toml && cmp -s "$C" config.toml; then   # cp writes in place: same inode as the mount
  docker compose up -d --force-recreate $READERS </dev/null; UP_RC=$?
  python3 scripts/verify-deploy.py; VD_RC=$?
  LOADED_RC=0
  for s in $READERS; do
    ID=$(docker compose ps -q "$s" </dev/null); STARTED=$(docker inspect -f '{{.State.StartedAt}}' "$ID" 2>/dev/null)
    [ -n "$STARTED" ] && [ "$(date -d "$STARTED" +%s)" -ge "$COPIED_AT" ] || { echo "NOT_RESTARTED_AFTER_COPY $s"; LOADED_RC=1; }
  done
else
  echo COPY_FAILED; UP_RC=-; VD_RC=-; LOADED_RC=1
fi
echo "UP_RC=$UP_RC VD_RC=$VD_RC LOADED_RC=$LOADED_RC"
if [ "$UP_RC" != 0 ] || [ "$VD_RC" != 0 ] || [ "$LOADED_RC" != 0 ]; then
  if cp "$B" config.toml && cmp -s "$B" config.toml; then echo "RESTORED $B"; else echo "RESTORE_FAILED $B"; fi
  docker compose up -d --force-recreate $READERS </dev/null; echo "RESTORE_UP_RC=$?"
  python3 scripts/verify-deploy.py; echo "RESTORE_VD_RC=$?"; exit 10
fi
echo LOADED_OK
EOF
} | ssh nora-host "${LOCK:?set LOCK, step 2} bash -s" > cfg.log 2>&1
```

The candidate lives in a private temporary directory removed on exit, and the
container's copy is removed after validation and again on exit.
Check: `CHANGED_LINE`, `VAL_RC=0`, `UP_RC=0 VD_RC=0 LOADED_RC=0`, `LOADED_OK`, no
`RESTORED`. Every reader started after the copy, so the new file is the loaded one.
After a `RESTORED`, production is healthy only if `RESTORE_UP_RC=0` and
`RESTORE_VD_RC=0`; `RESTORE_FAILED` needs the operator now. `verify-deploy.py`
checks only `nora:latest`: read other readers back as in [Other images](#other-images).
Backups go to `~/nora-backups/`, never into the repo.

- Never `sed -i` the live file: it writes a new inode, a running container
  keeps reading the old one, and `/health`'s `stale` flag cannot see it.
- `policy.toml` / `identity.toml`: validate the candidate, then copy it in place
  with the same private candidate, backup, `cp` and `cmp` checks. Valid edits hot-reload within three
  seconds; a restart-only edit, or a reader without the reload counter, needs the
  recreate above with that file in the readers query. Read each consumer's
  `nora_config_reloads_total{file,outcome}` and `/health` config: `stale` false with
  a non-null `disk_mtime` means disk content matches the applied snapshot; a null
  `disk_mtime` means the file was unreadable, which proves nothing. `refused` keeps
  the last good file; fix or restore the copy. `restart_required` refuses the whole
  file; recreate every reader (SKILL step 3).
- Never bind-mount from the deploy checkout to validate anything: Docker
  creates a missing source directory as root and the next pull fails.

### 6. Rollback

Step 3 logs every verified deploy to `~/nora-backups/deploys.log` and tags its
image `nora:sha-<sha>`. The target is the newest logged image that is not
running and was never rolled back FROM (by image id, in two passes, not by
line: after one deploy, the line before is the running image). The image
runs `alembic upgrade head` at start, so an older image cannot run against a
schema a newer deploy migrated: the script refuses and you roll FORWARD with a
revert PR (nora-land, then step 3). A rollback is logged only after its retag,
recreate and verification all succeed.

```bash
: "${MODE_CHECK:?set MODE_CHECK, step 2}" && { printf '%s\n' "$MODE_CHECK"; cat <<'EOF'
set -u
cd ~/workspace/nora || exit 1
CUR=$(docker inspect -f '{{.Image}}' nora) || exit 1; echo "CUR=$CUR"
L=~/nora-backups/deploys.log; PREV=$(awk -v c="$CUR" 'NR==FNR {if ($2=="ROLLBACK") bad[$3]=1; next} $2!="ROLLBACK" && $3!=c && !($3 in bad) {p=$2} END {print p}' "$L" "$L" 2>/dev/null)
[ -n "$PREV" ] && docker image inspect "nora:sha-$PREV" >/dev/null || { echo "NO_PREVIOUS"; exit 11; }
git rev-parse -q --verify "$PREV^{commit}" >/dev/null || { echo "PREV_UNRESOLVED $PREV"; exit 11; }
MIG=$(git diff --name-only "$PREV" HEAD -- nora/infra/sql/migrations/versions) || { echo "MIGRATION_DIFF_FAILED"; exit 12; }
[ -z "$MIG" ] || { echo "MIGRATION_SINCE $PREV: roll forward"; echo "$MIG"; exit 12; }
docker tag "nora:sha-$PREV" nora:latest || { echo "TAG_FAILED"; exit 8; }
docker compose up -d --force-recreate nora presence analytics; UP_RC=$?; echo "UP_RC=$UP_RC"
[ "$UP_RC" = 0 ] || exit 7
python3 scripts/verify-deploy.py; VD_RC=$?; echo "VD_RC=$VD_RC"
[ "$VD_RC" = 0 ] || exit "$VD_RC"
echo "$(date -Is) ROLLBACK $CUR -> $PREV" >> "$L" || { echo "LOG_FAILED"; exit 13; }
EOF
} | ssh nora-host "${LOCK:?set LOCK, step 2} bash -s" > rollback.log 2>&1
```

Check: rc 0 with `UP_RC=0 VD_RC=0`. `NO_PREVIOUS` (no logged deploy yet),
`PREV_UNRESOLVED`, `MIGRATION_DIFF_FAILED` or `MIGRATION_SINCE`: nothing changed;
roll forward instead. `TAG_FAILED` changed nothing. A nonzero `UP_RC` or `VD_RC`
leaves `nora:latest` naming the older image and nothing logged: stop, read the log, and recover with step 3 or by
retagging the printed `CUR` id. The checkout, doctrine and config
stay at the new commit: revert `config.toml` and `policy.toml` keys the old
image does not know first (step 5), or it crash-loops. Then land a revert PR
and deploy it with step 3, so the checkout and the image agree again.

### Compose rename orphans

When a recreate fails with `container name "/<name>" is already in use`:

```bash
ssh nora-host 'docker inspect <name> --format "{{.State.Status}} {{.State.StartedAt}}"'
```

`created 0001-01-01T00:00:00Z` means a compose rename orphan that never
started: `docker rm <name>`, then rerun the step 3 script (it holds the lock and
re-runs the `up` and `verify-deploy.py`). Any other
state: stop and read it. Remove only the container the error names; other
`Created` containers on the host are not yours.

### Other step 3 failures

- `FETCH_FAILED` with `Permission denied (publickey)`: rerun with `ssh -A`.
- `FF_FAILED` on untracked files in the way: move them aside and tell the
  operator; never `git clean` (they may be someone's).
- `UP_RC` nonzero with `container name ... is already in use`: [Compose rename orphans](#compose-rename-orphans).

### LIVE_CONFIG_REFUSED_BY_NEW_IMAGE

Step 3 validates the live `config.toml` against the freshly built image before
recreating anything. A merge that removes or renames a config key the live file
still has would otherwise crash-loop `nora`, `presence` and `analytics` on the next
deploy, whoever runs it. Apply the key change through step 5's validated copy,
then rerun step 3. Such a merge marks the host change as `nora-release` §1
requires, so the release notes carry it.

### Other images

ADD the service to the build and up lines (voice: `nora voice-sidecar voice-wake`
together). `verify-deploy.py` sees only `nora:latest`, so read each other image back
per container, as `docs/operations/runbook.md` 3b shows: `docker inspect --format '{{.Image}}' <svc>` must
equal `docker image inspect <svc-image> --format '{{.Id}}'`.

### A revert PR keeps its migration

`MIGRATION_SINCE` sends a rollback forward, and the revert PR that follows must KEEP
the migration file: the database is already at that revision, and every container
fails at start on a revision its image does not know. Revert the code that uses the
table, never the file that creates it.
