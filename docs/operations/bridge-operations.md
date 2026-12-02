---
class: operations
subject: how the platform bridges' queue, telemetry, rename and cutover are run
owns:
  - bridge operations: the queue's persistence and retention settings, the bridge metrics and lifecycle logs, and the cutover and backout order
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

Required by the operator, in addition to metrics. Reuse the stdlib/structlog pipeline, numeric severity and configured secret redaction in `nora/obs/logging.py`; bridge runtimes emit the same JSON field contract. Every transition logs a closed `event` name: captured, enqueued, duplicate_suppressed, claimed, reclaimed, attempt_started, deferred, attempt_failed, delivery_started, delivery_confirmed, delivery_uncertain, completed, intentional_silence, failed_retained, acked, ack_failed. A duplicate record says which prior event/action was reused; it must not imply a second send occurred.

Safe fields: opaque event_id, Redis entry ID (no private stream key), random attempt_id, action_id, stable tag_id when available, owner generation, platform, phase, bounded reason/outcome, source/receive/enqueue/attempt times, queue_wait_ms, duration_ms, trace_id/span_id and linked producer/previous-attempt span IDs. Source identity is hashed/canonicalized privately before telemetry; random account/conversation correlation tokens may be persisted privately if needed, never raw platform IDs. Do not log envelope/raw/body, filenames/URLs, peer names, credentials, request/response dumps or unsanitized SDK exception messages. Safe error type/reason is sufficient; private durable receipts hold bounded reconciliation evidence under existing storage access rules.

Persist attempt identity/state and original/previous attempt traceparent in the private work receipt before the work; telemetry failure never prevents enqueue, completion, recovery or ACK. Logs are searchable JSON via existing container/host log access, with bounded rotation. DB event/work/action records reconstruct truth if logs rotated or spans were dropped; neither trace export nor a log line is an execution fence.

## Short linked OTel operations and routing amendment

Current `nora/obs/tracing.py` only admits generation and plumbing; plumbing roots DROP before export. Adding queue spans with that kind would create phantom instrumentation. Propose a third **queue** root kind, an explicit operator-requested exception to deterministic-root suppression. Sample queue roots at 100% initially at this installation's volume; retain ordinary plumbing DROP and existing generation behavior. Start queue roots with this kind at creation, not annotate later. No broad “export all plumbing” switch.

Producer creates one short `queue.enqueue` span for capture/publication; its validated W3C context rides the envelope and durable receipt. If the producer retries later, new bounded span links to the original context. Consumer creates a fresh root per attempt with **SpanKind.CONSUMER**, explicit empty parent and links to producer plus previous attempt when known. The span covers one active phase only, never the queue wait or an entire deferred lifetime. Claim/reclaim/ACK and bridge send attempts are bounded queue operations linking the same event/action; no span stays open over a deployment. Use existing capture/attach helpers extended to expose safe link/parent support, and reset contextvars in finally. A linked remote parent is not installed as an unrelated active context.

When model work starts, its existing engagement/fire generation root stays a **separate trace**, linked to the relevant consumer attempt and carrying safe event/attempt identity and queue timing. Do not make it a child of a queue trace: a queue attempt and a model turn have distinct lifetimes. Model stages remain children of their existing turn root with current doctrine/tag provenance; queue attempt and turn trace cross-reference IDs. The queue attempt need not span the whole model turn: close handoff and open a linked completion operation when the turn ends.

Python producer/consumer uses OTel SDK through the existing provider setup; Go/Node producers need minimal OTLP SDK initialization/export and the same resource/kind/field contract. Export queue OTLP/HTTP to the existing collector, with bridge service.name reflecting service names. No hand-written GenAI attributes and no Strands wrapper around bridge operations. The queue span helper records only allowlisted error type/reason/status, not the existing generic helper’s automatic exception message/stack capture; exceptions still propagate unchanged to the work seam. Test this with a synthetic secret-bearing SDK error. Export setup/timeout/failure remains best effort.

## Evidence boundaries and readback

The [platform design](../design/platform/README.md) owns lifecycle behavior.
Telemetry records evidence at the boundary where it occurs: a synced journal
commit proves capture, not enqueue; the queue's atomic result distinguishes a
new insertion from a deduplicated existing entry. Claim and reclaim identify
the owner and attempt, while a successful ACK proves removal from pending,
not delivery. Terminal delivery reports confirmed, rejected, unsupported or
uncertain from the durable action result; request acceptance alone proves none
of these. Failed or missing measurement is unavailable, not a zero or success.

The common contract applies to traces, logs and metrics; it does not assert
that all bridge languages currently correlate or export logs. Structured logs
carry the active trace and span IDs when available and safe durable IDs. Metrics
use bounded platform, stage and outcome labels, never IDs or content. Separate
short roots use W3C context and SpanLinks across asynchronous handoffs, retries
and model work, not a parent held open through waiting. Export and Collector
failures are best effort and never fence journal, queue, delivery or ACK.
The existing OTLP Collector routes telemetry to SigNoz as described in
[observability](observability.md#accepted-direction-self-hosted-signoz).

For each of Signal, Discord, WhatsApp and Instagram, later runtime readback
must exercise a positive capture, inserted and duplicate enqueue, claim,
reclaim, terminal outcome and ACK, and inspect the corresponding durable records,
logs, metrics and exported linked spans. Negative controls disconnect upstream
while process scrape remains healthy, stop capture while the process remains
alive, and make the Collector unavailable while durable work and ACK continue.
Observe each affected measurement and restore it; verify a quiet connected
receiver remains healthy without fabricating events. Missing observations are
unavailable, not evidence that an event or failure did not occur. Disposable
fixtures do not prove installed routing or live account behavior.

Compatibility for subsequent additive implementation preserves durable IDs and
`nora.bridge.event_id` on durable attempt spans, `nora.tag_id`, `wake.pass_id`,
`nora.wake.pass_id`, `nora.model.request`, `nora.model.request.body`,
`nora.model.role`, `EVAL_EVIDENCE_KEY`, `TraceIdentityProcessor`,
`evaluation_export(tracing_cfg)`, `obs.tracing.enabled`, `DurableActionService`,
`action_http_status` and `action_response`. The wake names and model role
are integration requirements at 6d6d2f2ca, not claims of callsites on the
frozen master base. These compatibility names never authorize payloads or model
bodies in shared bridge log fields or labels. Queue and engagement changes wait
for CG6 cutover; future tracing fingerprint changes land before the final CG6
rebase or after E6.

## Rename and lifecycle cutover

One implementation covers service/DNS/container/build-image/manifest/publisher/wrapper/verifier references, config schema/examples, docs, tests, dependency edges and touched Compose comments. Preserve truthful upstream `signal-cli` executable/artifact/version references and historical evidence. Proposed build directory `deploy/signal-bridge/` may reuse verified upstream fetch inputs; `deploy/signal-cli/` history is not rewritten. Inventory strings before changing them, classify service reference versus upstream/history, then verify no live old-service route remains. Add `deploy/discord-bridge/` and pinned bridge images with independent build fingerprints so an app-only change cannot alter bridge images/config.

The existing release wrapper already reconciles service configuration without force-recreating everything. Extend its explicit service cohort and verifier expectations; keep Redis/bridge data separate from app image volumes and no dependency restart cascade. Never run broad compose down/up as a release step. Installed wrappers live outside the fetched clone: update and verify compatibility **before** applying a manifest using new service keys; old/new manifest support must be explicit during cutover. No MASTER_DEPLOY_ENABLED flag change is part of this work.

Proposed authorized cutover order: backup canonical private config and account state without exposing contents; record bind source/destination, inode/device and uid/gid/mode privately; stop app listeners; stop the old signal-cli service; start exactly one signal-bridge with the exact same mount and account arguments; verify account identity without printing it and real daemon/capture/Redis health. Never run two CLI processes on the registration store. WA/IG reconnect under their existing state mounts; Discord app client stops before bridge token session starts. Start new app consumer at stream origin; prove synthetic backlog and send checks. All of this is future procedure, not an authorized production experiment now.

Backout preserves queue/journal/media/DB ownership data. Stop app claims; settle or retain active/uncertain actions; leave independent receivers and Redis running. Prefer rollback to a compatible prior consumer/schema; additive tables stay. If old code cannot consume v1, pause the consumer and retain backlog rather than reconnecting the old app listeners and double-processing. Signal service-name backout stops wrapper/CLI first and reuses the identical registration mount, never resets it. Restore installed wrapper/config compatibility under deploy lock; never discard streams to make a verifier green. App rollback that cannot process backlog is degraded, not success.
