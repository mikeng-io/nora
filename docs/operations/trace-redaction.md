---
class: operations
subject: verifying stored trace and log content
owns: []
links:
  - {to: docs/design/obs/README.md, rel: uses}
---

# Trace content and redaction

Runtime producers emit only the evidence owned by their operation. Nora's
runtime guard screens user words and transcript lines before they can reach
the runtime exporter. Span provenance consists of identifiers and revision
hashes. Secrets are scrubbed from logs before the stdout and OTLP handlers.

The collector applies retention to complete traces and removes or transforms
sensitive fields before writing to SigNoz. The collector contract covers
identifiers, coordinates, log bodies and model telemetry.
[Observability contract](../design/obs/contract.md)

## Verify an export

1. Send an authorized synthetic record containing a marker in the field
   being checked. Include a safe marker for a positive control.
2. Read the stored trace and correlated logs by trace ID in the owner-local
   SigNoz instance. Check typed attributes, events and log bodies for the
   sensitive marker. Require the safe marker to survive.
3. If sensitive evidence appears, preserve its access boundary. Record the
   affected service, release, span and field without copying the content.
   Recover using the [operations guide](observability.md#recover).

## Evaluation evidence

Eval capture is scoped to a single private run. When explicitly enabled,
export is limited to the owner-local SigNoz sink validated before the model
can be called. Keep eval artifacts private and treat the grader's verdict and
exported evidence as separate records.
[Evaluation visibility](observability.md#evaluation-visibility)
