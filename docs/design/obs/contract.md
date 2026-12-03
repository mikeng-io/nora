---
class: design
subject: the telemetry contract every Nora service meets, whatever its runtime
owns:
  - telemetry names: "a fact has one name, the semantic convention's where one exists and `nora.*` only where none does"
  - context propagation: "W3C Trace Context crosses every boundary, the queue envelope included, through the stock propagator"
  - service identity: "every signal names its service, release and environment through the standard resource"
area: obs
links:
  - {to: docs/design/obs/README.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
---

# The telemetry contract

One contract, in three published standards, holds for every service Nora runs:
the app, presence, analytics and the four platform bridges, in Python, Node and
Go alike. A service that meets it needs no Nora-specific telemetry code beyond
its own domain spans.

| standard | governs |
|---|---|
| [OpenTelemetry semantic conventions](https://opentelemetry.io/docs/specs/semconv/) | span names, attribute names, metric names, resource attributes |
| [W3C Trace Context](https://www.w3.org/TR/trace-context/) | how a trace crosses a process boundary |
| [OTLP](https://opentelemetry.io/docs/specs/otlp/) | how every signal reaches the collector |

## Instrumentation

- Each service uses its runtime's stock OpenTelemetry SDK and the community
  instrumentation for the libraries it already uses: HTTP servers and clients,
  Postgres, Redis, the model client and the standard logger.
- Strands instruments agents, model calls and tool calls in the GenAI
  conventions. Nothing wraps or re-spells them; a raw model call outside an
  agent produces the same span shape through Strands' own tracer.
- A service wraps no SDK in a facade of its own. The domain spans it opens use
  the OpenTelemetry API directly, and a helper exists only where the API has no
  call for the job.

## Layers

Telemetry follows the layers code already imports through
([code map](../../engineering/code-map.md)):

| layer | telemetry it holds |
|---|---|
| domain | none: the model is framework-free |
| application | the spans for its own use cases and the instruments for the states it owns, through the OpenTelemetry API only |
| adapters | none written by hand where a community instrumentation traces the library; an adapter opens a span only for work no library sees |
| composition root | the only place the SDK, its exporters and instrumentations are installed, once per process |

An instrument is declared in the area that owns its subject, beside the code
that records it; there is no central registry of metrics. Without an installed
SDK the API is a no-op, so tests and tools run the same code untraced.

## Names

- A fact has exactly one name across every service and runtime. Where a
  semantic convention names it (`messaging.*`, `db.*`, `http.*`, `gen_ai.*`,
  `error.type`), that name is used.
- A fact no convention covers is named `nora.<subject>.<fact>`, once, in the
  service that owns the subject. The same fact never appears under two names,
  with and without a prefix, or in two dialects.
- The queue is a messaging system in the conventions' sense: a capture is a
  `send` (producer), an attempt is a `process` (consumer), an acknowledgement
  is a `settle` (client), each span named `{operation} {destination}`.
- Domain spans form a small closed set named for Nora's units of work: the
  capture, the ingest, the turn, each background pass. A stage inside one is a
  child named for that stage.
- The conversation a span belongs to is `gen_ai.conversation.id`; a background
  pass with no room uses its own pass identity there.
- Provenance on a span is ids and hashes: the message, the room, the doctrine
  revision. No attribute meant to identify carries content.
- Metrics use OpenTelemetry instrument kinds and dotted names. A metric whose
  question a span already answers is not written by hand.

## Context propagation

- Every boundary carries W3C Trace Context through the stock propagator: HTTP by
  instrumentation, the queue envelope by the same propagator injecting into and
  extracting from the envelope's carrier.
- A consumer processing one message continues the envelope's context as its
  parent. A consumer processing several links each.
- Context goes only to Nora's own services. Client instrumentation propagates
  to an allowlist of Nora's hosts; a call to any other host carries no trace
  context, in every runtime.

## Service identity

Every signal carries the standard resource: `service.name`, `service.namespace`,
`service.version` and `deployment.environment.name`. The version is fixed when
the service is built, from the release it belongs to; the environment and the
container and host attributes are added by the collector, which knows where it
runs. A service never guesses a version: one it cannot know is absent, never
invented, and it never reports as `unknown_service`.

## Configuration

A service is configured for telemetry only through the specification's
`OTEL_*` environment variables: endpoint, protocol, service name, resource
attributes, semantic-convention opt-ins and switching the SDK off. Nora's own
configuration holds no telemetry export keys; how verbose a service logs is an
application setting, not a telemetry one. Content capture for model calls
follows Strands' GenAI opt-in.

## Signals

| signal | from each service | in the collector |
|---|---|---|
| traces | SDK spans, batched over OTLP | tail sampling, redaction, span metrics |
| logs | the standard logger, bridged to the SDK's log exporter; each record carries the active trace and span | redaction, severity normalisation |
| metrics | SDK instruments for states, depths and ages | span-derived request, error and duration metrics |

Postgres application queries are traced by the stock asyncpg instrumentation,
and Redis by its client instrumentation. The synchronous psycopg engine used
for migrations and sandbox administration has no query instrumentation. The
collector holds no datastore credentials.

A library's own logger is routed, not silenced: its warnings and errors reach
the same pipeline as Nora's, because the cause of a platform failure is often
only in the library that saw it.
