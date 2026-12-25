---
class: operations
subject: how the platform bridges' queue, telemetry, rename and cutover are run
owns:
  - bridge operations: the queue's persistence and retention settings, the bridge metrics and lifecycle logs, the order in which bridges and Nora are replaced, and the cutover and backout order
links:
  - {to: docs/design/platform/README.md, rel: derives}
---

# Persistence, telemetry and cutover — proposed

## Redis lifecycle

Use a pinned supported Redis image with command flags `--appendonly yes --appendfsync everysec --maxmemory-policy noeviction --no-appendfsync-on-rewrite no`, `/data` on a named durable volume, private network and authenticated ACLs. These non-secret flags belong in Compose; named credential references follow `docs/operations/configuration.md`. No host ports, credentials in command-line examples, cache eviction, TTL on live work or `down -v`. Size disk/memory for retained backlog and AOF rewrite headroom; full disk/OOM is enqueue failure, never a successful receipt.

The default targets application interruption. Redis [documents AOF fsync trade-offs](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/): everysec may lose recent acknowledged writes under host failure. Bridge journals improve retry recovery but do not justify a blanket zero-loss promise. App restart with Redis/volumes intact is the required proof; Redis power-loss behavior is a separately documented limit.

Use XREADGROUP, XACK and XAUTOCLAIM directly, with pinned minimum Redis version supporting those commands. Reclaim pending entries before reading new entries after reader takeover. [Streams consumer groups](https://redis.io/docs/latest/develop/data-types/streams/) track pending delivery separately from retained stream length. One group is initially supported; adding another requires retention review.

Default **no automatic stream trimming** for this small installation. This is the first pending-safe retention rule, not an unbounded memory policy disguised as safety: expose usage and stop acceptance on storage failure, retaining the bridge journal. A future/manual compactor may remove only a contiguous prefix proven terminal/transferred in DB, ACKed and not pending, strictly before the group's last-delivered position. It must never remove never-delivered entries. Retain dedupe tombstones through the supported upstream replay horizon, and DB source identities while old input can recur; unknown horizon means no automatic purge. Delete attachment bytes only after their pins and work dispositions permit it. Restart/replay tests must pass before enabling a compactor.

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

A release that changes what Nora and her bridges say to each other is applied in this order, and
the release before it is put back in the same order:

1. **Stop Nora.** What people write waits in the bridges' journals and in the queue.
2. **Replace all bridges** and wait until each answers `/ready` with 200. Signal and Telegram hold
   what arrives meanwhile. Discord does not: what people write between the end of the old bridge
   and the login of the new one is a gap, as at every release that replaces it.
3. **Replace `bridge-projection`** and wait for its `/ready`. Until it has read the servers that
   are allowed as a whole, the confirmed list stays.
4. **Start Nora.** She answers what waited.

A Nora who runs beside bridges of another release loses what she says to them. The bridge turns
her away, nothing goes out, and an answer that is in doubt is never sent again.

**On a host with the release wrapper**, for both directions:

1. Turn `nora-release-poll` off. [Replace the installed wrapper](configuration.md#host-migration-and-installed-files)
   with this release's, and set the two pairs of every platform in use: `<PLATFORM>_BRIDGE_CREDENTIAL`
   and `_RECOGNISER`, `<PLATFORM>_BRIDGE_PROJECTION_CREDENTIAL` and `_RECOGNISER`. With a voice also
   `VOICE_CONTROLLER_CREDENTIAL` and `_RECOGNISER`, `VOICE_OWNER_CREDENTIAL` and `_RECOGNISER`, and
   `VOICE_WAKE_CREDENTIAL` with the recogniser that `[api.services.voice-wake]` names. This wrapper names
   what is missing before it replaces anything, and the release can be tried again. An older one
   notices only Nora's own credential: a bridge without its recogniser stays unhealthy, Nora is not
   started, and the same release is blocked for a second try.
2. `docker stop nora`. Her own time to stop applies, so an answer she is sending still goes out.
3. Run `DeployStack` with the release. The wrapper pulls and checks everything, then replaces it
   with one `up`. Compose starts Nora only when Signal and every other bridge of the release is
   healthy, which is its `/ready`, or when one of the others stays unhealthy.
4. After the checks of [every deploy](runbook.md#3b-after-every-komodo-deploy), turn the poll on.

If the wrapper refuses the release before it replaces anything, `docker start nora` ends the pause.

With `[identity] backend = "managed"`, a server that is allowed as a whole has no rooms on the list
from the start of the new publisher until the Discord bridge has answered it, because managed grants
never rest on an earlier list. With the wrapper's one `up`, a bridge that is logged in already drops what
people write there in that time, and counts it. In the order by hand below the bridge answers
before the publisher starts, so this does not happen.

Back to a release from before the `platform` contract, its publisher empties the list of a server
that is allowed as a whole until it has asked the Discord bridge. For a second or two after the login
that bridge drops what people write there. By hand, in the order below, this does not happen.

**By hand**, with the Compose files of the release, and only the bridges the host runs:

```sh
docker compose stop nora
docker compose up -d --no-deps --wait signal-bridge discord-bridge whatsapp-bridge instagram-bridge
docker compose up -d --no-deps --wait bridge-projection
docker compose up -d --no-deps nora
```

Without `--no-deps`, `up nora` also starts a bridge that somebody stopped on purpose.

### With the audio controller and the wake gate

They speak the API since the same release, and an old one and a new one of the four do not
understand each other. The release also needs settings that the release before it refuses, so
they are changed while neither reads them:

1. Stop `voice-sidecar` first, then `nora`, `voice-wake` and `discord-bridge`. A song that ended
   while `discord-bridge` is away and its controller starts anew would be played once more.
2. In a copy of `config.toml`, take `token_env` out of `[bridges]` if it is there and add the
   lines below. Validate the copy **with the new release's image**, as the old one refuses them,
   and put it in place.

   ```toml
   [api]
   private_host = "0.0.0.0"

   [api.services.voice-wake]
   contracts = ["intake"]
   kinds = ["intake.woken_utterance"]
   sources = ["discord"]
   recogniser_env = "NORA_SERVICE_VOICE_WAKE"
   ```

3. Start `voice-sidecar`. Where she was in a voice room, wait until it is back in it: in its
   container, `curl -s http://127.0.0.1:4600/metrics` tells
   `nora_voice_connections{state="connected"}` as 1.
4. Start `discord-bridge` and the other bridges, then `bridge-projection`, each up to `/ready`.
5. Start `nora`, and `voice-wake` last: what it hears before Nora answers waits a minute or two.

From step 2 to the end nothing else that reads `config.toml` may be started from an old image.

**The way back** begins with the settings, for the release before stops at them. Stop the same
four, `voice-sidecar` first here too. Take out `private_host`, all of `[api.services.voice-wake]`
and any `controller_credential_env` under `[speech.tts]`, put back the `token_env` that step 2
took out of `[bridges]`, validate the copy with the old release's image, and start the old images
in the same order. The new variables in the environment may stay.

## Rename and lifecycle cutover

One implementation covers service/DNS/container/build-image/manifest/publisher/wrapper/verifier references, config schema/examples, docs, tests, dependency edges and touched Compose comments. Preserve truthful upstream `signal-cli` executable/artifact/version references and historical evidence. Proposed build directory `deploy/signal-bridge/` may reuse verified upstream fetch inputs; `deploy/signal-cli/` history is not rewritten. Inventory strings before changing them, classify service reference versus upstream/history, then verify no live old-service route remains. Add `deploy/discord-bridge/` and pinned bridge images with independent build fingerprints so an app-only change cannot alter bridge images/config.

The existing release wrapper already reconciles service configuration without force-recreating everything. Extend its explicit service cohort and verifier expectations; keep Redis/bridge data separate from app image volumes and no dependency restart cascade. Never run broad compose down/up as a release step. Installed wrappers live outside the fetched clone: update and verify compatibility **before** applying a manifest using new service keys; old/new manifest support must be explicit during cutover. No MASTER_DEPLOY_ENABLED flag change is part of this work.

Proposed authorized cutover order: backup canonical private config and account state without exposing contents; record bind source/destination, inode/device and uid/gid/mode privately; stop app listeners; stop the old signal-cli service; start exactly one signal-bridge with the exact same mount and account arguments; verify account identity without printing it and real daemon/capture/Redis health. Never run two CLI processes on the registration store. WA/IG reconnect under their existing state mounts; Discord app client stops before bridge token session starts. Start new app consumer at stream origin; prove synthetic backlog and send checks. All of this is future procedure, not an authorized production experiment now.

Backout preserves queue/journal/media/DB ownership data. Stop app claims; settle or retain active/uncertain actions; leave independent receivers and Redis running. Prefer rollback to a compatible prior consumer/schema; additive tables stay. If old code cannot consume v1, pause the consumer and retain backlog rather than reconnecting the old app listeners and double-processing. Signal service-name backout stops wrapper/CLI first and reuses the identical registration mount, never resets it. Restore installed wrapper/config compatibility under deploy lock; never discard streams to make a verifier green. App rollback that cannot process backlog is degraded, not success.
