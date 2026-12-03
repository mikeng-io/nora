---
class: adr
subject: The OpenTelemetry standard, unchanged, is Nora's observability contract
owns: []
---

# 0041 The OpenTelemetry standard is the observability contract

- **Status**: accepted (operator, 2026-12-03)
- **Date**: 2026-12-03
- **Amends**: [ADR 0034](0034-self-hosted-signoz-unifies-application-and-llm-observability.md):
  SigNoz stays the backend; Langfuse, Jaeger, the legacy collector, journald
  collection and scrape-based metrics leave Nora

## Context

A read-back of the live SigNoz store on 2026-12-03 (7 days) found the following.

- **No trace crossed a service.** One tagged message produced about 15 to 20
  separate traces: the bridge capture, claim, each attempt, each
  acknowledgement, the turn and each delivery were each a root. They were
  joined only by span links. The platform bridge design required this ("links,
  not parents") to keep queue traces out of Langfuse; that reason ended with
  ADR 0034.
- **Each runtime had its own dialect.** The same capture was named
  `queue.enqueue`, `bridge.capture` and `bridge.queue.publish`. Attributes used
  `nora.bridge.*`, `bridge.*` and bare names, never the messaging conventions.
  Python, Node and Go each carried a hand-written telemetry layer with its own
  allowlist.
- **Retention policy was split across the app and the collector, and they
  disagreed.** An application-side `nora.trace_kind` hint drove the collector's
  drop. That drop can override its keep-errors policy, so a failed ingest
  could be dropped. Meanwhile 26,723 Dreamer traces a day were kept, of which
  45 contained a model call.
- **Datastores were invisible.** No Postgres or Redis instrumentation was
  installed, so only hand-written `store.*` spans existed.
- **The WhatsApp outage of 2026-12-01 could not be explained.**
  - Baileys' logger was silenced, and the bridge wrote unstructured lines with
    no severity or trace id. The only surviving evidence was a status code,
    repeated 10,912 times.
  - The bridge's heartbeat kept the platform-silence alert from ever firing
    while its socket was down.

The common cause was that Nora instrumented by hand around a backend's needs
instead of adopting the standard and letting the backend consume it.

## Decision

- Nora meets the published standards as they are: OpenTelemetry semantic
  conventions, W3C Trace Context and OTLP
  ([contract](../design/obs/contract.md)).
- Every service uses its runtime's stock SDK and community instrumentation,
  configured only by `OTEL_*` environment variables.
- A message is one trace across every service. The queue envelope's context is
  the parent of the work it causes; a retry is a linked sibling under the same
  root ([obs](../design/obs/README.md)).
- One OpenTelemetry Collector receives traces, logs and metrics over OTLP from
  every service. It alone decides sampling, redaction and enrichment, and it
  derives request, error and duration metrics from spans.
- Logs leave through the SDK's log exporter; library loggers are routed, not
  silenced.
- SigNoz is the only backend. Langfuse, Jaeger, the legacy collector, the
  journald receiver, the scrape endpoints and the app's own sampler, retention
  hints and Langfuse stamps are removed.
- Sentry is removed: SigNoz holds exceptions on the spans and logs that raised
  them.
- The change ships as one cutover, with no period where both stacks run.

## Consequences

- An investigation starts from one trace: bridge, ingest, stores, model calls
  and delivery, under one id, with its logs attached.
- Telemetry code shrinks to domain spans and domain instruments. The
  hand-written registry, sampler, propagation helpers and per-runtime
  dialects are deleted.
- Metric names change to OpenTelemetry form. Saved queries and alert rules are
  rewritten at the cutover; the old names are not kept.

**Worse**:

- One collector and one backend are a single failure domain. An external
  dead-man check remains outside this design.
- A trace can stay open for as long as a message waits in the queue. Tail
  sampling must wait long enough: a span arriving after the decision follows
  it, so a late error on a dropped routine trace is kept only as its log
  record and metric.
- Redaction moves to the collector. An identifier now reaches the collector's
  memory before it is removed; the boundary is the host, which already holds
  the record.
- Logs written while the collector is unreachable are lost after the SDK's
  bounded retry, where the journal would have kept them.

Reopen if one trace per message makes tail-sampling memory or decision
latency exceed the host's capacity, or if a required investigation needs
evidence the standard instrumentation does not record.

## Rejected

- **A Nora telemetry wrapper shared by every service:** it is a fifth
  dialect to maintain in three languages. The OpenTelemetry API is already
  that layer.
- **Links between per-hop traces:** this is what produced the fragments. Links
  remain for retries, where they belong.
- **Keeping journald and Prometheus scrape alongside OTLP:** it means two
  paths per signal and two places to look.
