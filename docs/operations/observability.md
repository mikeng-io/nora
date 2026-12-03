---
class: operations
subject: deploying, reading and recovering OpenTelemetry
owns: []
links:
  - {to: docs/design/obs/README.md, rel: uses}
---

# Observability

Nora sends OpenTelemetry traces, logs and metrics to one collector. The
collector owns whole-trace retention and redaction, and exports to SigNoz.
[Observability contract](../design/obs/contract.md)

## Deploy

Bring up the [SigNoz stack](../../deploy/signoz/deployment/compose.yaml) before
deploying the application release. The stack creates `signoz-network` and
publishes the `signoz-ingester` alias. The application manifest sends all
three signals over that network. The host's session-probe unit uses the
ingester's loopback OTLP/HTTP listener on port 14318.

Image builds set the namespace and release version. The collector inserts
`deployment.environment.name`. The application manifest supplies
`OTEL_SERVICE_NAME` and the Python services' GenAI and database opt-ins.

Every Python process starts one SDK at its composition root. The SDK flushes
traces, logs and metrics when the process shuts down. Log verbosity lives in
`[logging] level`, and the health listener uses `[http] port`. Set
`OTEL_SDK_DISABLED=true` to stop the SDK during an export incident. Health and
message processing continue.

After deploying a release, check each enabled service's health and read its
`service.name`, `service.version`, and `deployment.environment.name` in
SigNoz. Read a fresh stock runtime measurement and a matching log record.
A running process and a connected upstream session are distinct measurements.

## Read back a message

1. Find a fresh tagged message by time, service and its trace or tag ID.
2. Open the full trace and inspect parent span IDs. The bridge's `send {stream}`
   is the producer. App `process {stream}` spans continue that trace through
   ingest and the durable follow-on obligations. The turn carries its model
   calls and the outbound HTTP action. The bridge delivery is a child of the
   action server span.
3. Read `settle {stream}` for acknowledgement. A retry uses the same parent
   as its previous attempt, with a Link to the persisted prior process span.
4. Check linked logs by trace ID and span ID. Inspect the typed outcomes and
   error types, plus Redis or PostgreSQL spans for expensive or failed calls.
   Use the relevant time range, resource and operation in the comparison.

Use the [read-back procedure](../../.agents/skills/nora-readback/SKILL.md) for
the ClickHouse queries and SigNoz MCP steps. For a queue incident see
[Bridge operations](bridge-operations.md).

## Read back metrics

| Question | Evidence |
|---|---|
| Is the process producing telemetry? | Stock runtime measurements under its resource identity |
| Is the platform session live? | `nora.bridge.session.state` by `nora.platform` and `state`. The active state is 1, the other states are 0 |
| Did a session close? | `nora.bridge.session.disconnects` by platform and bounded reason |
| Why were turns silent? | `nora.silent.failures` by audience, reason and platform. Compare to admitted tags, and confirm the specific turn's outcome in its trace |
| Is the computer reachable? | `nora.computer.up` for the configured instance. A disabled computer has no series |
| How much time did a request spend? | Operation spans and the collector's span metrics |

A missing measurement means the answer is unavailable until the export path
and an applicable positive control are observed.

## Recover

- **Application unhealthy.** Check its health response and latest error log.
  Read the session state, queue depth and durable outcome before restarting a
  bridge. Separate disconnected sessions from failed checks.
- **App healthy, telemetry missing.** Check collector reachability, protocol
  and the service's configured endpoint. Read the SDK and collector error
  records. Compare a fresh positive control from a second service to isolate
  the fault. Buffered exports can be dropped when the collector is down.
- **Trace incomplete.** Match the deployed resource versions. Check producer
  carrier, consumer parent, HTTP client and server instrumentations and the
  collector's whole-trace decision. Replay a fresh, authorized test message
  and verify the stored result by trace ID.
- **Sensitive fields visible.** Limit access to the affected evidence and use
  the owner-local incident procedure in [Trace content and redaction](trace-redaction.md).
  Verify a synthetic positive control and the absence of the sensitive field
  before resuming external exports.

## Evaluation visibility

Evaluation uses a private recorder scoped to one subject run. Optional export
requires the explicit trace endpoint to match the owner-local SigNoz
allowlist. The runtime SDK stays off in the eval CLI. Report evidence with
the case, revision and actual outcome. Follow the
[evaluation procedure](eval-sop.md) for custody and authorization.
