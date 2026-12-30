---
class: adr
subject: Nora removes Redis and hands bridge events over through intake and dispatches computer work from PostgreSQL
owns: []
---

# 0056 · Remove Redis and use PostgreSQL and intake

- **Status:** accepted (operator, 2026-12-30)
- **Date:** 2026-12-30
- **Index:** none (infrastructure removal; architectural boundaries remain in [system](../design/system/README.md) and [platform](../design/platform/README.md))

## Context

Nora ran a dedicated `redis` service (`redis:7.4-alpine` with AOF persistence, three ACL roles,
and a per-instance ACL generator in `scripts/instance/`) alongside PostgreSQL. Auditing every
runtime caller showed that Nora used Redis for neither caching, sessions, rate-limiting, nor
pub/sub (live changes already use PostgreSQL `LISTEN`/`NOTIFY`). Redis served only two handoff
roles whose durable source of truth already lived in PostgreSQL:

1. **Bridge inbound handoff (`nq:in:<platform>:<account_key>`).** Every platform bridge already
   persisted its own durable local journal before hand-over, and Nora's durable event log,
   leasing, fencing, retry, and per-room lane execution already lived in PostgreSQL
   (`bridge_event` and `bridge_work`). Signal, Discord, and Telegram already implemented direct
   HTTP hand-over to Nora's private door (`POST /v1/intake/operations`), which
   [ADR 0046](0046-nora-runs-in-two-deployment-lanes-local-and-serverless-aws.md) chose for the
   AWS lane. Running Redis Streams on local Compose maintained a second hand-over path, a
   `StreamReader` + `XACK`/`XAUTOCLAIM` state machine, three ACL passwords, and a separate
   AOF persistence surface solely for the hop between bridge journal and `bridge_event`.
2. **Scoped computer task pointers (`nq:computer:<scope>`).** `computer_tasks` in PostgreSQL
   already owned every segment record, status, and atomic claim. The Redis stream carried only
   a wakeup pointer, reconciled back to PostgreSQL whenever lost.

Removing Redis eliminates an operational store, its AOF and ACL failure modes, and a dual-path
handoff across Python, Node, and Go bridges, while keeping the optional `firecrawl-redis`
sidecar untouched inside the upstream Firecrawl profile.

## Decision

1. **Every platform bridge hands events over through Nora's private door `intake` API.**
   WhatsApp (Node) and Instagram (Go) adopt the same `POST /v1/intake/operations` contract and
   cursor/set-aside behaviour already used by Signal, Discord, and Telegram. Each enabled bridged
   platform receives its own per-platform intake credential and recogniser
   (`<PLATFORM>_BRIDGE_INTAKE_CREDENTIAL` / `<PLATFORM>_BRIDGE_INTAKE_RECOGNISER`), and Nora
   auto-registers those recognisers on her private door when not already declared in
   `[api.services]`.
2. **Scoped computer tasks dispatch directly from PostgreSQL.** `ComputerQueue` polls and claims
   pending rows from `computer_tasks` in FIFO order (`created_at`, `id`), woken immediately on
   enqueue by an in-process nudge and reconciled periodically for rows written by peers.
3. **Nora's `redis` service, ACL roles, and client dependencies are removed.** `docker-compose.yml`,
   `deploy/telegram-bridge/compose.yaml`, `scripts/secret_delivery.py`, `scripts/instance/`,
   `pyproject.toml`, `deploy/whatsapp-bridge/package.json`, `deploy/instagram-bridge/go.mod`,
   and the CI backend service harness drop Nora's Redis dependency completely.
   `firecrawl-redis` stays inside the optional `firecrawl` profile because upstream Firecrawl's
   BullMQ worker hard-depends on it.

## Consequences

### Better

- One fewer stateful service, volume, AOF persistence regime, and set of ACL credentials to
  provision, back up, monitor, and isolate across instances.
- One inbound hand-over path (`intake`) across both deployment lanes and all five bridges,
  removing `StreamReader`, `StreamProducer`, Redis Lua deduplication, and `XACK` drift.
- Invalid envelopes are rejected synchronously at `intake` and set aside on the bridge before
  any receipt is sent.
- Scoped computer tasks have one source of truth (`computer_tasks`) with no lost-pointer drift.

### Worse

- **Bridge hand-over depends on Nora's private door being reachable.** During a Nora restart or
  outage, bridges accumulate captured events in their own local journals rather than handing
  them off to a separate broker. Receipt reactions wait until Nora is back and `intake` commits
  the event, instead of firing while Nora is down.
- **Containerized bridges require Nora's private door to bind `0.0.0.0` inside the private
  Docker network** (`[api] private_host = "0.0.0.0"`), whereas Redis previously mediated
  inbound handoff without bridges calling Nora's HTTP listener. `scripts/secret_delivery.py`
  refuses deployment when container bridges target `http://nora:...` without `0.0.0.0`.
- **PostgreSQL handles both intake writes and computer-task polling.** Under high throughput,
  short polling intervals on `computer_tasks` and synchronous HTTP-to-PG writes at `intake`
  share the database connection pool instead of buffering bursts in Redis memory.
- **Existing hosts require a one-time cutover** to provision `<PLATFORM>_BRIDGE_INTAKE_*`
  credentials, set `api.private_host = "0.0.0.0"`, drain any pending Redis stream entries, and
  stop the legacy `nora-redis` container.

## Rejected

- **Keep Redis as an optional local queue beside `intake`.** Rejected because maintaining two
  handoff paths across three bridge languages, dual inspection/telemetry surfaces, and per-agent
  Redis ACL provisioning carried the full complexity cost for no architectural gain once
  bridges already have durable local journals and PostgreSQL already owns durable work.
- **Replace Redis with direct bridge writes into PostgreSQL `bridge_event`.** Rejected because
  bridges hold narrow DB credentials scoped to `bridge_action` and must not write directly into
  Nora's ingestion tables or bypass the `intake` validation and service-account trust boundary.
