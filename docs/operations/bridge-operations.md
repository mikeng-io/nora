---
class: operations
subject: how the platform bridges' queue, telemetry, rename and cutover are run
owns:
  - bridge operations: the queue's persistence and retention settings, the bridge metrics and lifecycle logs, the order in which bridges and Nora are replaced, and the cutover and backout order
links:
  - {to: docs/design/platform/README.md, rel: derives}
---

# Persistence, telemetry and cutover

For connecting one chat platform or Discord voice, see [platforms.md](platforms.md).

## Redis lifecycle

Use a pinned supported Redis image with command flags `--appendonly yes --appendfsync everysec --maxmemory-policy noeviction --no-appendfsync-on-rewrite no`, `/data` on a named durable volume, private network and authenticated ACLs. These non-secret flags belong in Compose; named credential references follow `docs/operations/configuration.md`. No host ports, credentials in command-line examples, cache eviction, TTL on live work or `down -v`. Size disk/memory for retained backlog and AOF rewrite headroom; full disk/OOM is enqueue failure, never a successful receipt.

The default targets application interruption. Redis [documents AOF fsync trade-offs](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/): everysec may lose recent acknowledged writes under host failure. Bridge journals improve retry recovery but do not justify a blanket zero-loss promise. App restart with Redis/volumes intact is the required proof; Redis power-loss behavior is a separately documented limit.

Use XREADGROUP, XACK and XAUTOCLAIM directly, with pinned minimum Redis version supporting those commands. Reclaim pending entries before reading new entries after reader takeover. [Streams consumer groups](https://redis.io/docs/latest/develop/data-types/streams/) track pending delivery separately from retained stream length. One group is initially supported; adding another requires retention review.

Default **no automatic stream trimming** for this small installation. This is the first pending-safe retention rule, not an unbounded memory policy disguised as safety: expose usage and stop acceptance on storage failure, retaining the bridge journal. A future/manual compactor may remove only a contiguous prefix proven terminal/transferred in DB, ACKed and not pending, strictly before the group's last-delivered position. It must never remove never-delivered entries. Retain dedupe tombstones through the supported upstream replay horizon, and DB source identities while old input can recur; unknown horizon means no automatic purge. The bridges' files follow [their own rule](#what-a-bridge-keeps-and-its-first-clearing). Restart/replay tests must pass before enabling a compactor.

### Before Redis first starts with its loading rights

Redis loads its file as the user `default`. Where that user is off **and has no rights** (`user default off` and nothing
more in the entrypoint of `docker-compose.yml`), each start leaves out every entry and duplicate mark, and the log says so
([failure table](runbook.md#4e-the-platform-bridges-and-the-admission-projection)). The file still holds them. So the
first start with `user default off resetpass ~* &* +@all` would bring back all that earlier starts left out. What Nora
recorded she only acknowledges again. A message that waited at an earlier start and never reached her she would record as
new and answer, however old it is: no age stops her.

Only a Redis that still runs without the rights needs the steps below. This prints `0` for one:

```bash
docker inspect nora-redis | grep -c "default off resetpass" || true
```

They make the present state the whole file first. No release makes `redis` again, so nothing happens until they are
done; a `docker compose up -d` without them does make it again. Bridges and Nora may keep running: for the seconds that
Redis is away the bridges keep what arrives in their journals.

No release writes the `docker-compose.yml` of the runtime root, not even one that Komodo deploys: Komodo keeps the release's
own file elsewhere, and leaves Redis alone. So [fetch it there first](#what-a-bridge-keeps-and-its-first-clearing), as in step 1
of the first clearing. Then open a shell of its own, which a failing command closes:

```bash
bash
```

Compose reads only `.env`. Where credentials stand in `secret.toml` alone, open that shell like this instead. It hands over
both files as a deployment does, by the [installed helper](configuration.md#host-migration-and-installed-files), and
prints none:

```bash
cd "$HOME/workspace/nora"
python3 -c 'import os, pathlib, sys
sys.path.insert(0, "scripts")
from secret_delivery import source
os.execvpe("bash", ["bash"], source(pathlib.Path.cwd()))'
```

```bash
set -euo pipefail
cd "$HOME/workspace/nora"
exec 9>>/tmp/nora-deploy.lock
flock -w 900 9
grep -q "user default off resetpass" docker-compose.yml
grep "user nq-producer" docker-compose.yml | grep -qF "+xinfo|groups"
docker compose config -q
docker stop -t 60 nora-redis
docker logs --tail 2 nora-redis 2>&1 | grep "DB saved on disk"
docker run --rm --network none --volumes-from nora-redis --user redis --entrypoint sh \
  "$(docker inspect -f '{{.Image}}' nora-redis)" -c '
    set -e
    cd /data
    test -s dump.rdb
    test ! -e appendonly.aof
    test ! -e before-loading-rights
    mv appendonlydir before-loading-rights
    mv dump.rdb appendonly.aof'
docker compose up -d --no-deps redis
exec 9>&-
```

`DB saved on disk` is there only when Redis has written all it held to `dump.rdb`. Without it nothing has changed: find the
reason in the log and `docker start nora-redis`, which loses what waits, as each start did before. Should only the
last `docker compose up` fail, repeat that one alone, or go back as below.

**The way back** is there only right before the new start, once both `mv` are done: put both files back, then start the old Redis, which
again loses what waits. Once the new one has started, the first `mv` fails and nothing changes: go forward then.

```bash
docker run --rm --network none --volumes-from nora-redis --user redis --entrypoint sh \
  "$(docker inspect -f '{{.Image}}' nora-redis)" -c \
  'cd /data && mv appendonly.aof dump.rdb && mv before-loading-rights appendonlydir' && docker start nora-redis
```

Redis takes `appendonly.aof` over as its file. Read back that it did, and that nothing was refused:

```bash
docker logs nora-redis 2>&1 | grep -E "migrated an old-style AOF|keys loaded|NOPERM|Ready to accept"
```

Expect the first two and the last, and no `NOPERM`. Then send Nora a message, and once she has answered delete the old
file, which holds people's messages. Never put it back:

```bash
docker exec nora-redis rm -r /data/before-loading-rights
```

## What a bridge keeps, and its first clearing

A bridge lets go of a journal line and its files [seven days after they came in, once Nora has finished with
them](../design/platform/README.md#what-a-bridge-keeps). It looks a minute after its start and then once a day, and says in
its log what it cleared. An installation that has its bridges from before this release is asked first, because the
bridge may hold the only copy of a file that Nora could not store:

1. Fetch the release's `docker-compose.yml` into the runtime root. Set the release that runs, or a later one:

   ```bash
   cd "$HOME/workspace/nora"
   RELEASE=vX.Y.Z
   curl -fsSL "https://raw.githubusercontent.com/mikeng-io/nora/$RELEASE/docker-compose.yml" -o docker-compose.yml.new
   diff docker-compose.yml docker-compose.yml.new
   ```

   Carry what you changed in yours over into the new one. Then put it in place, which it does only for a file with all that
   Redis needs: the rights to load its file, passwords that do not stand in its command, and what a bridge asks of its queue.

   ```bash
   grep -qF "user default off resetpass" docker-compose.yml.new &&
     grep -qF 'case "$$NORA_REDIS_PRODUCER_PASSWORD"' docker-compose.yml.new &&
     grep "user nq-producer" docker-compose.yml.new | grep -qF "+xinfo|groups" &&
     cp -p docker-compose.yml docker-compose.yml.before && mv docker-compose.yml.new docker-compose.yml && echo "IN PLACE"
   ```

2. Make Redis anew, **once**. No release does it, and until then each bridge that uses the queue says `nothing is cleared for
   now` and no more. Ask which of two ways is yours:

   ```bash
   docker inspect nora-redis | grep -c "default off resetpass" || true
   ```

   - **`0`:** follow [the steps for the loading rights](#before-redis-first-starts-with-its-loading-rights) to their end, and come
     back to step 3. Their `docker compose up` gives everything at once. The commands below alone would bring back days-old messages.
   - **Anything else:** in the shell that those steps open, only this:

     ```bash
     set -euo pipefail
     cd "$HOME/workspace/nora"
     exec 9>>/tmp/nora-deploy.lock
     flock -w 900 9
     docker compose config -q
     docker compose up -d --no-deps redis
     exit
     ```

   Bridges keep what arrives in those seconds and hand it over afterwards. The logins of [added agents](instances.md) lie in
   Redis' volume and are written anew when their agent takes the release: nothing is to be done for them by hand.
3. Within ten minutes the bridge's log says `the first clearing waits to be allowed`, with how much it would take. It says so once after each
   start. Until then nothing goes from any bridge, neither a file nor a line of a journal.
4. Count by platform and age what only a bridge's folder holds. This reads only, and shows neither names nor words:

   ```bash
   docker exec nora uv run --no-sync python -m nora bridges only-copies
   ```

   It looks at every file in the folders, whoever sent it and whenever it came. One that Nora's store has in the same bytes,
   or with a picture's metadata taken off, is hers. Of the others it tells apart:

   - `arrived, and Nora could not store them`: an arrival names the file. This is the only copy.
   - `can't be placed`: nothing in the database tells of it. It may be what Nora sent herself, or what came before she kept
     arrivals. Take it for an only copy.
   - `in other bytes`: the message says that she stored it, and her store has that file.
   - `nowhere`: it arrived, and neither she nor the bridge has it. No clearing changes that.

   A message counts where her database has no record that it arrived. What is older than seven days is what a clearing can
   take for good. It fails where a place is missing or cannot be read, and then the count is not whole.
5. Take a copy and try it. Files are never written twice and a journal only grows, so the bridges run on:

   ```bash
   (
     set -euo pipefail; umask 077
     cd "$HOME/workspace/nora/state"
     KEEP="$HOME/backups/bridges-$(date -u +%Y%m%dT%H%M%SZ)"; mkdir -p "$KEEP/tried"
     places=(bridge); if [ -d signal-cli/attachments ]; then places+=(signal-cli/attachments); fi
     find "${places[@]}" -path '*/attachments/*' -type f -mmin +60 -print0 | sort -z | xargs -0r sha256sum > "$KEEP/files.sha256"
     tar -cf "$KEEP/bridges.tar" "${places[@]}" || [ $? = 1 ]   # 1: a journal grew meanwhile
     tar -C "$KEEP/tried" -xf "$KEEP/bridges.tar"
     if [ -s "$KEEP/files.sha256" ]; then (cd "$KEEP/tried" && sha256sum --quiet --strict -c "$KEEP/files.sha256")
     else echo "no file is older than an hour: only the journals are compared"; fi
     for journal in bridge/*/journal/*.jsonl; do cmp -n "$(stat -c %s "$KEEP/tried/$journal")" "$KEEP/tried/$journal" "$journal"; done
     echo "RESTORED AND THE SAME: $(wc -l < "$KEEP/files.sha256") files, in $KEEP"
   )
   ```

   Go on only after `RESTORED AND THE SAME`. Remove `tried` afterwards and keep `bridges.tar` like any
   [backup](backup-and-upgrade.md#what-belongs-to-the-set): it holds what people sent.
6. Allow it, for each bridge by itself. It begins within ten minutes and needs no restart:

   ```bash
   touch "$HOME/workspace/nora/state/bridge/signal/journal/clearing-allowed"
   ```

   To stop it, take the file away: no clearing begins any more, also not after a restart. One that has begun ends first, within moments; `docker stop` of
   that bridge ends it at once. What is gone comes back only out of the copy.

`arrivals older than seven days stay` in the log means that Nora is not known to have finished with some: look at the
pending entries of the queue. `nothing is cleared for now` names a fault, and it is tried again every ten minutes.
`NoRoom` in it, from Instagram's bridge `no_room=true`, is a disk without room for a second journal: the files went, the journal stays as it is.

## Aggregates with actual callsites

Proposed metric vocabulary is derived from closed code constants and declared alongside callsites in `nora/obs/metrics.py` (bridge equivalents use the same bounded vocabulary). No event/conversation/account/stream/attempt IDs or text in labels. Platform is one of the four platforms; stage/outcome are closed, not exception strings.

| Measurement | Actual proposed increment/read location |
|---|---|
| receive/enqueue/dedupe/storage failures and receipt result | Bridge capture journal and Redis Lua result boundary, action receipt confirmation |
| attempts/reclaims/retries/duplicate consumes/completion/silence/failed-retained/ACK | Reader claim, DB transition, retry scheduling and XACK result; failed-retained is never completion |
| send confirmed/rejected/uncertain/unsupported | Durable bridge_action result boundary, not HTTP request acceptance |
| waiting depth/oldest wait and pending count/oldest pending age | Inspector reads group last-delivered ID, XRANGE strictly after it for never-delivered count/oldest, plus XPENDING entries/times; waiting = never-delivered + pending entries not currently executing; report pending/in-flight separately to avoid summing overlap |
| queue wait/processing/send duration | Source-independent receive/enqueue timestamps, attempt start/end and action start/end; histogram labels only platform/stage/outcome |
| DB deferred depth/oldest due/failure retention | Actual bridge_work states, including ACKed transfers; Redis empty does not mean all work finished |
| connectivity/liveness/storage health | Redis authenticated PING + stream/group inspection + persistence INFO status, bridge upstream/capture heartbeat, reader heartbeat and last successful claim/completion |

Use a bounded paged snapshot inspector for the initial low volume; if cap/timeout/race prevents a coherent reading, mark partial/unavailable, never an exact zero. For a coherent sample, recheck stream/group progress after scanning and retry once; do not block the reader for a long scan. XLEN is retained entries, not backlog. Healthy empty produces nothing_found/zero; storage or inspection errors publish unavailable and freshness, with invalid backlog gauges omitted rather than reset to zero. Prime applicable counters at boot; absent disabled platforms stay absent. Alerts cover old waiting/pending work, retained failure, missed reader heartbeat while backlog exists, Redis persistence/disk errors and inspection unavailable. Thresholds belong in current runbook, not incident essays in Compose.

## Per-event structured lifecycle logs

Required by the operator, in addition to metrics. Reuse the stdlib/structlog pipeline, numeric severity and configured secret redaction in `nora/obs/logging.py`; bridge runtimes emit the same JSON field contract. Every transition logs a closed `event` name: captured, enqueued, replayed, duplicate_suppressed, claimed, reclaimed, attempt_started, deferred, attempt_failed, delivery_started, delivery_confirmed, delivery_uncertain, completed, intentional_silence, failed_retained, acked, ack_failed, set_aside. A duplicate record says which prior event/action was reused; it must not imply a second send occurred.

Safe fields: opaque event_id, Redis entry ID (no private stream key), random attempt_id, action_id, stable tag_id when available, owner generation, platform, phase, bounded reason/outcome, source/receive/enqueue/attempt times, queue_wait_ms, duration_ms, trace_id/span_id. A bridge that starts hands its whole journal over again; what the queue already has is one `replayed` count and one summary line, not a line and a span for each entry. Source identity is hashed/canonicalized privately before telemetry; random account/conversation correlation tokens may be persisted privately if needed, never raw platform IDs. Do not log envelope/raw/body, filenames/URLs, peer names, credentials, request/response dumps or unsanitized SDK exception messages. Safe error type/reason is sufficient; private durable receipts hold bounded reconciliation evidence under existing storage access rules.

Persist attempt identity/state and original/previous attempt traceparent in the private work receipt before the work; telemetry failure never prevents enqueue, completion, recovery or ACK. Logs are searchable JSON via existing container/host log access, with bounded rotation. DB event/work/action records reconstruct truth if logs rotated or spans were dropped; neither trace export nor a log line is an execution fence.

## One trace for each message

The kinds a root declares are in [how a span reaches a collector](observability.md#how-a-span-reaches-a-collector). A bridge's kind is `queue`, set when the span starts.

The bridge opens the root when a message arrives: `queue.capture`, or `bridge.capture` in the two bridges that are not Python. Its W3C context goes with the envelope and into the journal, and everything after it is a child: the handing over to the queue, the claim, each attempt, the reading, the engagement, the reply through the bridge and the acknowledgement. A child may start long after its parent ended, so no span is held open across the wait or a deployment. A second attempt is a child of the capture as well and links to the attempt before it. An envelope without a valid context gets a root of its own. Contexts are reset in `finally`, so one message never runs in another's trace.

Python producer/consumer uses OTel SDK through the existing provider setup; Go/Node producers need minimal OTLP SDK initialization/export and the same resource/kind/field contract. Export queue OTLP/HTTP to the existing collector, with bridge service.name reflecting service names. No hand-written GenAI attributes and no Strands wrapper around bridge operations. The queue span helper records only allowlisted error type/reason/status, not the existing generic helper’s automatic exception message/stack capture; exceptions still propagate unchanged to the work seam. Test this with a synthetic secret-bearing SDK error. Export setup/timeout/failure remains best effort.

**Collector contract:** the
[SigNoz design](observability.md#accepted-direction-self-hosted-signoz)
owns backend selection and whole-trace retention. Queue operations and complete
model traces go to it. The queue
root kind is a semantic classification, not a destination. Installed collector
configuration/readback remains a separately owned prerequisite.

Synthetic readback must inspect exported span documents in the selected backend
and lifecycle JSON, not merely local exporter counts. Verify that one message is one trace, actual attempt
IDs, queue timing, terminal failed-retained versus silence and absence of sensitive
fields. Verify a message's trace from its capture to the reply in SigNoz. Collector outage must leave delivery behavior identical;
inspection during outage is unavailable, never “zero traces proves none ran.”
Use the observability design's durable log path once installed; container log
capture alone does not prove retention after recreation.

## Replacing the bridges together with Nora

A release that changes what Nora and the processes beside her say to each other is applied in this
order, and the release before it is put back in the same order:

1. **Look whether music plays or somebody is in a voice room with her.** If so, stop the music
   first, with `/stop` in that server: a song that goes on while the controller and the bridge
   are replaced could be played once more. Then **stop** the audio controller, then Nora and the
   wake gate. The Discord bridge goes on until its new one replaces it. What people write waits in
   the bridges' journals and in the queue. Only on Discord, what people write between the end of the
   old bridge and the login of the new one is a gap, as at every release that replaces it.
2. **Change `config.toml`** while nobody reads it, where the two releases take different settings.
3. **Start the audio controller**, then **the bridges**, and wait until each answers `/ready` with
   200. Signal and Telegram hold what arrives meanwhile.
4. **Replace `bridge-projection`** and wait for its `/ready`. Until it has read the servers that
   are allowed as a whole, the confirmed list stays.
5. **Start Nora.** She answers what waited. **The wake gate** comes last; what it hears before Nora
   answers waits a minute or two.

A Nora who runs beside bridges of another release loses what she says to them. The bridge turns
her away, nothing goes out, and an answer that is in doubt is never sent again. Between a
controller, a Discord bridge and a wake gate of two releases nothing is understood either. Without
a voice (`[speech.tts] sidecars` is empty) leave the controller and the wake gate out.

### What must be set before

Each line of credentials is a pair that `nora auth service` prints, used in one place only:

| for | credentials |
|---|---|
| each platform in use, `<PLATFORM>` one of `SIGNAL`, `TELEGRAM`, `DISCORD`, `WHATSAPP`, `INSTAGRAM` | `<PLATFORM>_BRIDGE_CREDENTIAL` and `<PLATFORM>_BRIDGE_RECOGNISER` |
| the same platforms | `<PLATFORM>_BRIDGE_PROJECTION_CREDENTIAL` and `<PLATFORM>_BRIDGE_PROJECTION_RECOGNISER` |
| a voice | `VOICE_CONTROLLER_CREDENTIAL` and `VOICE_CONTROLLER_RECOGNISER` |
| a voice | `VOICE_OWNER_CREDENTIAL` and `VOICE_OWNER_RECOGNISER` |
| a voice | `VOICE_WAKE_CREDENTIAL`, and its recogniser as `NORA_SERVICE_VOICE_WAKE` |

Empty `[speech.tts] sidecars` where no voice is used: that list alone decides whether the wrapper
asks for the credentials of a voice.

`NORA_BRIDGE_TOKEN` stays: Instagram's social addresses, the sound for the wake gate and Nora's own
`/app/v1/bridge/` still take it.

In `config.toml`, on a copy that is put in place at step 2:

- `[platforms.whatsapp]` and `[platforms.instagram]` each say `mode = "bridge"`. This release refuses
  `"direct"` for both. The lines may be written long before, and both have to stay for the way back:
  the release before takes a missing one for `"direct"`.
- `token_env` goes out of `[bridges]`, if it is there.
- With a voice, these lines come in. A release from before the `voice` contract refuses them:

  ```toml
  [api]
  private_host = "0.0.0.0"

  [api.services.voice-wake]
  contracts = ["intake"]
  kinds = ["intake.woken_utterance"]
  sources = ["discord"]
  recogniser_env = "NORA_SERVICE_VOICE_WAKE"
  ```

Validate the copy **with the new release's image**. From step 2 to the end nothing else that reads
`config.toml` may be started from an old image.

### On a host with the release wrapper

1. Turn `nora-release-poll` off. [Replace the installed wrapper](configuration.md#host-migration-and-installed-files)
   with this release's, and set the credentials. This wrapper names what is missing of them before
   it replaces anything, and the release can be tried again. An older one notices only Nora's own
   credential: a bridge without its recogniser stays unhealthy, Nora is not started, and the same
   release is blocked for a second try.
2. Pull the images of the release, so that nothing waits for them later.
3. With a voice, look first:

   ```sh
   docker exec discord-bridge curl -s http://127.0.0.1:18093/metrics | grep nora_music_expected_playing
   ```

   A line that ends in 1 is a server where a song plays; Discord itself shows whether somebody is in
   a voice room with her. In either case `/stop` in that server ends the music. Then
   `docker stop voice-sidecar`, and after it `docker stop nora voice-wake`. Nora's own time to stop
   applies, so an answer she is sending still goes out. Leave `discord-bridge` running: the wrapper
   replaces it.
4. Put the validated copy of `config.toml` in place.
5. Where Telegram is used, replace its bridge by hand, because the wrapper's releases do not contain
   it. Put the release's `deploy/telegram-bridge/compose.yaml` at `compose.d/telegram-bridge.yaml`
   under the runtime root first: from there the wrapper layers it on, and Nora and the publisher get
   their credentials for it from that file. Then `up -d --no-deps --wait telegram-bridge`.
6. Run `DeployStack` with the release. The wrapper checks everything, then replaces it with one
   `up`. Compose starts Nora only when Signal and every other bridge of the release is healthy,
   which is its `/ready`, or when one of the others stays unhealthy.
7. After the checks of [every deploy](runbook.md#3b-after-every-komodo-deploy), turn the poll on.

Nora is silent from step 3 until she has started, for about a minute. About half of it is
the wrapper's checking, which comes before it replaces anything. What people write meanwhile is
answered afterwards. On Discord, what they write while its bridge is replaced is a gap of 10 to
16 seconds in the rehearsal, until the new one has logged in. In a voice room, the
sentence she is saying at step 3 is cut off, and what somebody says from then until the wake gate
has started is not heard.

If the wrapper refuses the release before it replaces anything, put the old `config.toml` back and
`docker start` the three that were stopped, `voice-sidecar` first. Telegram's bridge goes back the
way it came, with its old file and image, before that.

With `[identity] backend = "managed"`, a server that is allowed as a whole has no rooms on the list
from the start of the new publisher until the Discord bridge has answered it, because managed grants
never rest on an earlier list. With the wrapper's one `up`, a bridge that is logged in already drops what
people write there in that time, and counts it. In the order by hand below the bridge answers
before the publisher starts, so this does not happen.

### By hand

With the Compose files of the release, and only what the host runs:

```sh
# with a voice: the music is stopped, as in step 3 above
docker compose stop voice-sidecar
docker compose stop nora voice-wake
# config.toml: the validated copy, in place
docker compose up -d --no-deps voice-sidecar
docker compose up -d --no-deps --wait signal-bridge discord-bridge whatsapp-bridge instagram-bridge
docker compose up -d --no-deps --wait bridge-projection
docker compose up -d --no-deps --wait nora
docker compose up -d --no-deps voice-wake
```

Where Nora was in a voice room, wait before the bridges until the controller is back in it: in its
container, `curl -s http://127.0.0.1:4600/metrics` tells
`nora_voice_connections{state="connected"}` as 1. Telegram's bridge needs
`-f deploy/telegram-bridge/compose.yaml` beside the first file. Without `--no-deps`, `up nora` also
starts a bridge that somebody stopped on purpose.

### The way back

Only to a release that knows the database. Nora and Telegram's bridge stop at a schema that is newer
than they are (`Can't locate revision`). So before the switch, compare the newest file under
`nora/infra/sql/migrations/versions/` in both releases. If they differ, there is no way back but the
[restore of a backup](backup-and-upgrade.md#restore). A release with only the migrations, before
this one, keeps the way open.

The same order, with the images of the release before. At step 2 the settings go back, for that
release stops at them: take out `private_host`, all of `[api.services.voice-wake]`, any
`credential_env` under `[platforms.<name>]` and any `controller_credential_env` under
`[speech.tts]`, put back the `token_env` that was taken out of
`[bridges]`, and validate the copy with the old release's image. The new variables in the environment
may stay.

A publisher from before the `platform` contract empties the list of a server that is allowed as a
whole until it has asked the Discord bridge. With the wrapper's one `up`, that bridge drops what
people write there for a second or two after its login. By hand this does not happen.

## Rename and lifecycle cutover

One implementation covers service/DNS/container/build-image/manifest/publisher/wrapper/verifier references, config schema/examples, docs, tests, dependency edges and touched Compose comments. Preserve truthful upstream `signal-cli` executable/artifact/version references and historical evidence. Proposed build directory `deploy/signal-bridge/` may reuse verified upstream fetch inputs; `deploy/signal-cli/` history is not rewritten. Inventory strings before changing them, classify service reference versus upstream/history, then verify no live old-service route remains. Add `deploy/discord-bridge/` and pinned bridge images with independent build fingerprints so an app-only change cannot alter bridge images/config.

The existing release wrapper already reconciles service configuration without force-recreating everything. Extend its explicit service cohort and verifier expectations; keep Redis/bridge data separate from app image volumes and no dependency restart cascade. Never run broad compose down/up as a release step. Installed wrappers live outside the fetched clone: update and verify compatibility **before** applying a manifest using new service keys; old/new manifest support must be explicit during cutover. No MASTER_DEPLOY_ENABLED flag change is part of this work.

Proposed authorized cutover order: backup canonical private config and account state without exposing contents; record bind source/destination, inode/device and uid/gid/mode privately; stop app listeners; stop the old signal-cli service; start exactly one signal-bridge with the exact same mount and account arguments; verify account identity without printing it and real daemon/capture/Redis health. Never run two CLI processes on the registration store. WA/IG reconnect under their existing state mounts; Discord app client stops before bridge token session starts. Start new app consumer at stream origin; prove synthetic backlog and send checks. All of this is future procedure, not an authorized production experiment now.

Backout preserves queue/journal/media/DB ownership data. Stop app claims; settle or retain active/uncertain actions; leave independent receivers and Redis running. Prefer rollback to a compatible prior consumer/schema; additive tables stay. If old code cannot consume v1, pause the consumer and retain backlog rather than reconnecting the old app listeners and double-processing. Signal service-name backout stops wrapper/CLI first and reuses the identical registration mount, never resets it. Restore installed wrapper/config compatibility under deploy lock; never discard streams to make a verifier green. App rollback that cannot process backlog is degraded, not success.
