---
class: design
subject: observability, the evidence a claim about a turn is re-derived from
owns:
  - telemetry contract: "OpenTelemetry semantic conventions, W3C Trace Context and OTLP are the whole contract; every service speaks it through the stock SDK"
  - one message, one trace: "a message's work in every service is one trace, rooted at its capture; a retry is a sibling linked to the attempt before it"
  - one collector: "every signal from every service reaches one collector, and only the collector decides retention, redaction and enrichment"
  - silent failure: "Nora is silent when a turn fails, so broken looks like quiet; failures are made legible by telemetry, never by error text to the room"
area: obs
links:
  - {to: docs/design/obs/contract.md, rel: uses}
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/operations/observability.md, rel: uses}
---

# Observability

Nora's claims about what she did are only as good as what can be read back. The
trace of a message is the evidence for every statement about it: where it was
captured, what was stored, what the model saw and said, which tools ran and what
was delivered. Observability records what the loops did and decides nothing in
them.

Nora adopts OpenTelemetry as it is. Where a stock SDK, instrumentation library,
semantic convention or collector component does the job, it is used unchanged;
Nora writes only what no standard covers. How the pieces are deployed, queried
and recovered is in [operations](../../operations/observability.md).

## Parts

| part | what it is | owns |
|---|---|---|
| **instrumentation** | the stock OpenTelemetry SDK in every service, with the community instrumentation for its HTTP, database, Redis and logging libraries | describing what happened, in standard names |
| **domain spans** | the few spans no library can open: a message's capture, ingest, a turn, a background pass | naming Nora's own units of work |
| **collector** | one OpenTelemetry Collector on the host | sampling, redaction, enrichment, span-derived metrics, export |
| **backend** | SigNoz, owner-operated on the host | storage, query, dashboards, alerts |

Every service, in every runtime (Python, Node, Go), and every host process Nora
runs exports traces, metrics and logs over OTLP to the one collector. There is no second collector, no second
trace store, no scrape endpoint and no log file reader. The contract every
service meets is [contract](contract.md).

## One message, one trace

A message is one trace across every service that handles it:

1. the bridge that captures it opens the root and writes its context into the
   queue envelope;
2. each attempt to process it continues that context as a child; ingest,
   comprehension, the turn, its model and tool calls, the stores they touch
   and the follow-on work the message causes are children in turn;
3. an outbound action carries the context to the bridge, whose delivery is a
   child;
4. a retry or reclaim is a new child of the same root and links to the attempt
   before it, so a failed attempt and its recovery read as one story.

No span is held open across a wait. A span covers active work and ends with
it; queue time is the gap between a parent's end and a child's start, measured
on the consuming span. A trace can therefore outlive every span in it.

Work no message caused, such as a Dreamer tick, a Cognition wake, a presence
collection or a scheduled delivery, opens its own root. Work it spawns that
outlives the spawner continues the root it belongs to, never whichever span
happened to be current.

## Retention is the collector's

Services export every span they record. Whether a trace is kept is decided once,
in the collector, after the trace is complete: every trace with an error, a
model call or an unusual duration is kept, and the routine rest is sampled. The
decision waits longer than a message normally queues; a span that arrives after
it follows its trace's decision, so a late error on a dropped routine trace
survives as its log record and its metric, not as a trace. Logs are not
sampled; a log from a dropped routine trace names a trace that is not stored. No
application code carries a retention hint, and a head sampler never drops a
root, because a root that later fails would be lost before its failure existed.

## What a trace carries

- A trace carries each model call's full input and output, and the arguments and
  results of tools, in the GenAI semantic conventions. Debugging and evaluation
  read them; a reading that cannot be reproduced from its trace is not evidence.
- The sink is one the operator owns and operates, on the host. Nothing is
  exported off the host; a sink elsewhere is a new disclosure that needs its
  own decision.
- Redaction is one policy in the collector, applied to every service at once:
  identifiers and coordinates are hashed or removed there, not by each
  service's own allowlist. Credentials never leave a process: a secret is
  scrubbed at the source before any exporter sees it.
- Scope is enforced when a pass is assembled ([boundaries](../cognition/boundaries.md)).
  By the time a span exists, the disclosure it records was already authorised.

## Instruments

- Every domain instrument keeps its three outcomes apart, as the anchor requires
  ([execution](../cognition/execution.md)): a wiring gap or a failed read is
  unavailable, never an empty result.
- Request rate, errors and duration come from spans in the collector, not from
  hand-written counters. A hand-written metric exists only for what no span
  describes: a state, a depth, an age.
- A bridge publishes the state of its own upstream connection. A heartbeat
  proves the bridge process, never the platform behind it.
- Every zero is paired with a positive control, so a count of nothing can be
  told from an instrument that is off.

## Limits

- One backend cannot report its own death. An absence alert evaluated by the
  backend says nothing when the backend is down; an external dead-man check is
  outside this design.
- Telemetry is never load-bearing. An unreachable collector costs telemetry,
  bounded by the SDK's retry and queue, and never a message, a turn or a send.
- What a process prints before its SDK starts survives only in the container
  runtime's own log.

## Build identity

What version she is running is answered by [agent](../agent/version.md).
