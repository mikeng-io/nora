---
name: nora-readback
description: Reads Nora's operational evidence from SigNoz using ClickHouse SQL and the SigNoz MCP. Load to check a turn, a background pass, a bridge session or a deployed change against traces, logs and metrics.
---

# Read Nora's telemetry

Use the owner-local SigNoz instance. Obtain the time window, affected service
and full trace or tag ID. Follow the [operations guide](../../../docs/operations/observability.md)
for service and queue checks. Send only the fields necessary to establish the
answer. Keep message bodies and credentials in their owner-local custody.

## SigNoz MCP

1. Search traces by time, resource `service.name`, and the known trace or tag
   ID. Fetch the full trace and preserve its time range and evidence link.
2. Read root and parent span IDs, service identity and status. For a tagged
   message verify capture, processing and settlement, the model's
   `invoke_agent` and `chat` spans, the action HTTP call and bridge delivery.
   For a reclaim verify a shared parent and the Link to the previous attempt.
3. Search logs by trace ID and span ID. Query metrics with the same window and
   resource. For bridge health compare the process's runtime measurements with
   `nora.bridge.session.state` and `nora.bridge.session.disconnects`.
4. Report the observed value or failure with its time, resource, and scope.
   If the request or evidence is unavailable, preserve the specific error.
   Confirm a known positive control before reporting absence.

## ClickHouse audit

Use the approved read-only ClickHouse connection backing SigNoz. Bound the
time range and return identifying fields only for the event being checked.
The [SigNoz trace schema](https://signoz.io/docs/userguide/writing-clickhouse-traces-query/)
lists the typed attribute maps.

For the seven-day lineage audit, measure how many traces cross a service
boundary, the number of roots and spans per trace, and the operation names.
Run a grouped query over the same seven days for each comparison.

```sql
SELECT
    count() AS traces,
    countIf(services > 1) AS cross_service,
    countIf(roots != 1) AS other_root_counts,
    quantiles(0.5, 0.95)(spans) AS spans_per_trace
FROM (
    SELECT trace_id, uniqExact(resources_string['service.name']) AS services,
           countIf(parent_span_id IN ('', '0000000000000000')) AS roots,
           count() AS spans
    FROM signoz_traces.distributed_signoz_index_v3
    WHERE timestamp >= now() - INTERVAL 7 DAY
      AND resources_string['service.namespace'] = 'nora'
    GROUP BY trace_id
)
```

Next, retrieve one representative tagged message by full trace ID. Use the
observed identifier from SigNoz in the query parameter. Keep the same lineage
columns on successful and failed examples.

```sql
SELECT timestamp, resources_string['service.name'] AS service, name, kind_string,
       span_id, parent_span_id, status_code_string, duration_nano,
       attributes_string['messaging.operation.type'] AS operation, links
FROM signoz_traces.distributed_signoz_index_v3
WHERE timestamp >= now() - INTERVAL 7 DAY AND trace_id = {trace_id:String}
ORDER BY timestamp, span_id
```

For the same audit, group by service and operation to check naming and count
`db.system.name` values for PostgreSQL and Redis. Count retained Dreamer
traces by day, separating traces with a `chat` span, traces with errors and
quiet passes. Inspect the stored log records and session-state transition
around a known upstream disconnect. Compare an alert or error to a healthy
control with the same service and time grain. Compare sampled traces only
within equivalent retention policy and window.

Track the seven-day interval, exact queries or MCP filters, counts and
representative trace links alongside the result. Read no model payload unless
the question requires it and the request authorizes that evidence.
