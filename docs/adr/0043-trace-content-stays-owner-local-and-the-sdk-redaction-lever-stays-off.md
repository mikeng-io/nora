---
class: adr
subject: Trace content stays on the owner's host and the SDK redaction lever stays off; field-level redaction is a collector's job
owns: []
---

# 0043 · Trace content stays on the owner's host; the SDK redaction lever stays off

- **Status:** accepted
- **Date:** 2026-12-14
- **Index:** none; no test enforces the lever's setting or the endpoint's host

## Context

Every tag turn emits an agent span and one `chat` span per model call. Together they carry the
group transcript with real names, the peer card and roster, Nora's replies and tool arguments,
the rows a tool returns, the system prompt and, on the agent span, the whole doctrine. The
egress guard protects what reaches the group; nothing protects what reaches the trace. By the
time a span exists, the disclosure is already authorised: scope is enforced at assembly, never at
egress.

An investigation in 2026-08 (strands-agents 1.50.2, run against the installed `Tracer`, not read
from documentation) found two premises of the original concern were wrong. The exporter wrote to
a self-hosted backend on the same host, which already stored the same messages, not to a third
party. And the backend's auto-detection was inactive, so content travelled as span events, not
attributes, carrying the same bytes.

The SDK has one native lever, `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_unredacted_attributes=<list>`.
It is an allowlist, and it is too blunt for the concern:

- `gen_ai.input.messages` is one policy key covering the group transcript, the arguments Nora
  passes to a tool and the results a tool returns; redacting the transcript removes the
  trajectory with it.
- The agent span carries the doctrine as a plain `system_prompt` attribute that never passes
  through the SDK's redaction, so "redaction on" never means "no prompt on the span".

ADR 0034 then chose self-hosted SigNoz and accepted readable content in it, and evaluation
content was explicitly authorised to the same owner-local collector. The investigation's page
stayed open as a pending decision that nothing chose.

## Decision

- Trace content goes only to the owner-controlled collector on Nora's own host. No content
  export leaves the host.
- The SDK's native redaction lever stays off, so Agent-backed spans carry their real content to
  that collector.
- Field-level redaction, if it is wanted, belongs to the collector, which can strip identifiers
  per field, drop the `system_prompt` attribute and keep tool results. The SDK lever is not used
  for it.

## Consequences

- Traces stay readable for debugging ("why did she answer that") and for the canonical eval
  judge, which reads the trace projection and would otherwise fail closed as `cannot_tell` or
  ERROR on redacted text.
- The disclosure boundary is whoever can read the collector's store, on a host that already
  holds the messages.

**Worse:**

- The group's words and the doctrine sit in a second store on the host, unredacted.
- Nothing in the code notices an exporter endpoint that points off the host. This decision stops
  holding the moment one does, and only a reader of the configuration would see it.
- Collector-level redaction adds a redaction stage to the existing collector whose misconfiguration
  silently passes everything; choosing it later takes on that failure mode.

## Rejected

- **Redact everything with the lever** (empty allowlist). One line, but every trace becomes
  structure only: tool names, token counts and latency, with no strings. Evals lose the evidence
  their judgements cite, and the doctrine attribute is still not redacted.
- **Redact all but outputs** (`gen_ai.output.messages` allowed). It matches the threat model,
  since what Nora says is already in the room, but tool results go with the transcript, so a trace
  cannot show what she read. The doctrine attribute is still not redacted.
- **The backend client's `mask=` hook.** Nora exports through the raw OpenTelemetry SDK, not the
  backend's client, so this needs a new dependency and a second export path for roughly what a
  collector gives.

Reopen when an exporter endpoint would leave the host, or when a trace reader outside the owner
needs access.
