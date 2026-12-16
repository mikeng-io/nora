---
class: operations
subject: how observability is deployed, instrumented, queried and recovered
owns: []
links:
  - {to: docs/design/obs/README.md, rel: uses}
---

# Observability

**The accepted observability design, the deployed instrumentation baseline, and
how to tell them apart when something is missing.**

`AGENTS.md` carries the terse rules and `docs/engineering/conventions-rationale.md` the war-stories
behind them; neither says how the pieces fit together, which is the gap this
file exists to close. It is the map — what the three signals are for, how a
span physically reaches a collector, what makes a span a *generation*, and how
to read any of it back. Rules are stated here only where the how-to needs them;
their reasoning stays in `docs/engineering/conventions-rationale.md` and is linked, never copied, because
two copies drift and the one that drifts is the one you did not read
(`docs/adr/0010-agents-md-is-the-entry-point.md`).

- [Accepted direction: self-hosted SigNoz](#accepted-direction-self-hosted-signoz)
- [The three signals, and the boundary between them](#the-three-signals)
- [How a span reaches a collector](#how-a-span-reaches-a-collector)
- [Instrumenting a model call](#instrumenting-a-model-call)
- [What counts as a generation](#what-counts-as-a-generation)
- [Reading it back](#reading-it-back)
- [When a span is missing: the five places it can die](#when-a-span-is-missing)
- [Logs](#logs)
- [Known gaps](#known-gaps)

---

Eval CLI runs also keep private durable evidence on the eval host using the same
OTel provider. Private reproducibility and operator visibility are separate requirements. See
[Durable run evidence](eval-sop.md#durable-run-evidence) for the lock, contents,
permissions and incomplete-run semantics.

## Accepted direction: self-hosted SigNoz

**Where it lives.** The backend (its Compose, the ingester
image, the alert rules, the dashboards and the scripts that apply them) is the
private repository `mikeng-io/nora-observability`, so Nora and its observability
stack release and break independently. This repository keeps only what changes
Nora's own services: the instrumentation (`nora/obs/`, `nora/agent/telemetry.py`),
the `/metrics` endpoints, the OTLP endpoint URLs in config, and one generic hook,
`compose.d/*.yaml` under the runtime root, which `scripts/secret_delivery.py`
layers onto every Compose operation without knowing what the files are for. The
SigNoz overlay (journald log tags, the shared network, bridge endpoints) is
installed there from `nora-observability`. A path written `nora-observability:<path>` below is in that repository;
its tests read this repository's metric names and overlay from a checkout.

[ADR 0034](../adr/0034-self-hosted-signoz-unifies-application-and-llm-observability.md)
records why. [Issue #440](https://github.com/mikeng-io/nora/issues/440) tracks
implementation and its evidence. This section owns the backend selection and
acceptance; the running endpoint, installed overlay and backend evidence decide
which store to query. The Langfuse/Jaeger sections below are readback references
for data still held in those stores, not the current route. Moving the endpoint does not prove readable AI contents.

**Properties a backend change keeps.** Verified on a synthetic local stack; the
run evidence is in its PR. The collector image is built from
`nora-observability:deploy/signoz/collector/Dockerfile`, not the stock image,
because the journald receiver shells out to `journalctl`.

- a Strands agent with a tool, and the vision client's raw span path, reach the
  backend through the repo's OTLP pipeline;
- the journald receiver selects on `CONTAINER_TAG` (the compose `tag:` option)
  and the probe's `SyslogIdentifier`; a stanza `filter` drops on TRUE;
- delivery is durable: entries written while the ingester is down arrive
  exactly once after restart, container recreation keeps the cursor, and a
  bounded ClickHouse outage replays through the file-storage queue with no loss;
- metric rules quote dotted labels (`sum by ("service.name")`,
  `up{"service.name"="..."}`): unquoted dots are a promql parse error and the
  rule silently never fires; annotations use `{{ index $labels "service.name" }}`;
- the log-based `SessionProbeAlert` fires on a probe alert line and notifies;
- notifications use Slack-format `slack_configs` pointed at a Discord `/slack`
  webhook (`discord_configs` does not exist in the pinned API), and the receiver
  acknowledges with Slack's plaintext `ok`.

What local proof does not cover: the host's own journald group/permissions
(`SIGNOZ_JOURNAL_GID`), delivery to the real Discord endpoint, and host capacity.

### Scope and ownership

Use **SigNoz Community** for application APM, LLM/agent traces and centralized
logs. Retain Sentry for grouped error reporting, linked to the same OTel trace.
The standalone Prometheus, Alertmanager and alert-bridge services are RETIRED in
this change — `nora-observability:deploy/signoz/alerts/rules.yaml` ports the 19 metric rules 1:1
(verified against `nora-observability:deploy/signoz/alerts/rules.yaml` in git history) plus the
probe's `SessionProbeAlert`, and the SigNoz channel delivers to Discord in the
Slack message format Discord natively accepts (see Alerting below);
`prometheus-client` and each service's
`/metrics` endpoint stay (the ingester's prometheus receiver scrapes them).
Sentry errors alone do not replace detection of a stopped collector, stale work
or an absent target.

The dedicated AI Observability experience shipped in
[SigNoz v0.143.0](https://github.com/SigNoz/signoz/releases/tag/v0.143.0).
The [Community server](https://github.com/SigNoz/signoz/blob/v0.143.0/cmd/community/server.go)
uses the shared core, whose
[modules](https://github.com/SigNoz/signoz/blob/v0.143.0/pkg/signoz/module.go)
include pricing and span mapping. Pin a supported Community release and matching
collector; verify that exact build without a paid license. Do not reuse the
historical Trustless chart merely because it already runs SigNoz.

Use the supported [Foundry Docker deployment](https://signoz.io/docs/install/docker/)
to render inspectable Compose configuration; retain the repository's existing
GitOps/deployment ownership. Version the non-secret declaration, rendered pipeline
and version pins with their deployment inputs; keep actual host settings and
credentials private. The generated backend is not a second owner of Nora's
application releases. Its local data volumes need persistent storage and backup.
Do not share Langfuse's existing ClickHouse data directory or schemas with SigNoz.

No additional Loki, Grafana or Quickwit stack is part of this decision. No prompt
management/evaluation platform or replacement for the eval runner is introduced.

Related bundles keep their own responsibilities: [platform bridge operations](../design/platform/README.md)
carry queue lifetimes/links and the transitional route; [evaluation SDK compatibility](../engineering/evaluation-measurement.md)
requires populated Sessions after any span-format change. Neither duplicates the
backend/cutover contract here.

### One instrumentation path

Keep one `TracerProvider` per process. Application/domain spans use OTel; Strands
owns agent/model/tool spans. Raw model clients use the shared SDK span boundary,
without moving a raw request onto an agent loop to obtain telemetry. Preserve
import-layer boundaries: composition roots wire collaborators, and an infra
module does not import a higher layer for a tracer. An Agent call gets no second
model wrapper and no overlapping OpenAI auto-instrumentor.

Reuse the existing bootstrap functions at every actual process entry point.
Main Nora's startup cannot initialize presence, analytics or a bridge process.
Cover application HTTP routes and measured DB/client gaps with standard OTel
instrumentation where appropriate; retain domain spans for outcomes a successful
HTTP/SQL call cannot describe. Routine health/metrics polling remains noise.

Every entry point has one execution root with child stages. Preserve W3C context
propagation and the captured context for queued work; independent background work
starts its own root. A conversation/session identifier joins related executions,
not one indefinitely open trace. Stamp service name, deployed source/version and
environment consistently; use the actual installed release, never a guessed SHA.
Cognition uses its session identity rather than borrowing a room's identity.

### LLM contents, usage and cost

The [AI Explorer](https://signoz.io/docs/ai-observability-explorer/) must show one
complete application trace, its individual model/tool calls, input/output tokens
and trace totals. Captured input/output must be readable, not merely present on
the ingestion wire. Capture policy and field format are separate decisions.

Keep Strands as the model instrumentation library. An isolated synthetic probe of
installed Strands 1.50.2 verified that
`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_span_attributes_only`
emits input/output message attributes while preserving input/output token counts.
The SigNoz application overlay now selects that SDK-native format, including
tool input/results; legacy event-only spans are stored but leave AI Thread
empty. New source must still be installed and read back in the pinned UI.
Check system messages, tool arguments/results, cache fields,
errors and multi-call agents against the pinned collector/backend before enabling
it. Existing content authorization and secret redaction remain; changing the
backend does not change [trace content redaction](#trace-content-redaction).
No cloud export or additional content capture is implied.

For retained event-only traces, open the model/tool span in Overview and read
its Events: legacy `gen_ai.*.message` records carry inputs and `gen_ai.choice`
carries outputs. Changing the SDK mode does not rewrite historical traces.
System instructions remain in `gen_ai.system_instructions`; keep their existing
redaction policy distinct from message formatting.

Use the [documented GenAI attributes](https://signoz.io/docs/ai-observability-telemetry-requirements/)
and one shared SDK/collector normalization boundary. The stock contrib collector
is not assumed to contain SigNoz's `signozspanmapper` or `signozllmpricing`:
configure the matching SigNoz collector pipeline explicitly where required.
Keep requested gateway alias, served model and provider distinguishable. Configure
[model prices](https://signoz.io/docs/ai-observability-model-pricing/) explicitly,
including provider-specific cached-token accounting. Report estimated cost,
not an authoritative invoice; an unpriced model is unknown, not free.

**Only actual model invocations contribute to call/token/cost totals.** Strands
can attach a model and aggregate usage to an agent parent as well as its child
model spans. Read back classification and totals to prevent double counting;
retain the parent as an agent span. Unknown usage stays unknown, not fabricated
zero. Raw vision calls need their own model span and per-call usage, including
individual video windows; an outer comprehension span is not that measurement.

### Evaluation visibility

Evaluation content is explicitly authorized to the configured owner-controlled
SigNoz collector. The eval CLI reads `[obs.tracing]` from its deployment config
before executing cases. It requires enabled `otlp_http` and the existing collector
address: host loopback port 14318 or the `signoz-ingester:4318` Compose alias,
with `/v1/traces`. Other endpoints (including cloud, legacy Langfuse, file and
console exporters) are refused before model execution. No ambient exporter is
re-enabled. Credentials use the existing resolver and never become trace content.
No configuration switch, host installation or historical import is implied.

`RunEvidence.capture` retains the SDK's in-memory evaluation processors and
private durable recorder, adds trace identity plus this single checked OTLP
processor, and restores the original processors afterwards. Content logs remain
private. During the isolated run the installed Strands tracer emits native GenAI
message/system/tool events for the evaluation SDK mapper. The exporter promotes
the SDK payloads onto attributes on exported copies so AI Thread can render them;
it preserves the in-memory mapper's event input. Each span carries
run/case binding under one run root and case children; SDK agent/model/tool spans
retain their actual parentage. The exact formatted dispatch body and private
lifecycle records also appear as `nora.eval.*` events on their current spans.
Case start/finish/failure rows belong to the case span; run finish/failure rows
are recorded and validated while the run root is still live.
These include context assembly evidence (empty/unavailable/cuts when supplied),
admitted/deferred tools with schema availability, raw responses and served
identity headers, retries, errors and transport latency. Missing readings remain
unavailable, never zero. Deferred tools with no schema expose `unavailable`.
Tool error records identify a pre-callback argument rejection only when the
pinned SDK's validation-origin traceback proves that stage. The serialized
`argument_validation` marker carries no traceback text or arguments beyond the
existing private capture. Handler failures and unavailable stage evidence keep
their error outcome; model recovery does not erase the earlier error record.
The existing collector strips agent aggregate usage from model totals and
normalizes cache usage; evaluation introduces no second model span or charge.

A synthetic preflight span must export successfully before cases start. Export
failure and OTel dropped event/attribute counters invalidate visibility and stop
new model work; missing formatted-request capture invalidates evidence. The
private terminal record remains distinct from semantic scores. An OTLP success
means collector acknowledgement only: backend retention and UI readability still
require readback. During isolated capture, the shared SDK event limit is
unlimited (`SpanLimits.UNSET` / `max_events=None`, supported by the installed
OTel `BoundedList`). The previous limit is restored on every exit, along with
processors and native content settings. Complete canonical private chunks and
per-call raw chunk events remain intact, including streams over 128 chunks;
there is no extra span per chunk. A 129-case generated SDK experiment verifies
case-local lifecycle rows and complete long-stream request/response content with
zero dropped counters. Explicitly dropped or truncated content remains ERROR.
Synchronous per-span export deliberately trades evaluation latency for immediate
failure detection; runtime tracing is unchanged.

The live root validates the evidence prefix before emitting its terminal; only
its own not-yet-due terminal is deferred. Final model errors or an invalid receipt
produce `capture.status=failed`, an error root and a `run_failed` event. Successful
capture is `complete`, with the execution exit code recorded separately from
semantic scores. The root's own export status is still `pending_root`: it cannot
acknowledge its own delivery. After it ends, the private recorder records the
export acknowledgement or failure. A final root network failure cannot be written
to an unreachable backend; the private failure/CLI ERROR is authoritative, not a
claimed completed backend trace. The Cognition-loop evaluator still completes its
report on late capture/export failure: the evidence receipt is marked ERROR, the
run verdict follows it, and the process exits nonzero. Each run writes its report
once into its own private output directory.

Acceptance before another paid evaluation: use generated inputs through the real
SDK and deterministic local provider, including a multi-turn tool trajectory and
judge invocation. Verify authorized export and unauthorized-sink exclusion, full
system/messages/tool schemas/results, run/case/model/tool navigation, model-only
usage, and negative missing-capture/export controls. Then read the generated trace
back from the existing collector/backend and rendered AI Thread, checking exact
content and totals. Source tests or HTTP 200 alone do not satisfy this acceptance.
No production messages are imported. Until the installed source and operator UI
are verified together, operator-visible acceptance remains unavailable.

### Recording, content and retention are separate

Replace the Langfuse-oriented assumption that non-LLM roots can be discarded
before the backend sees their eventual failure. This amends the target of R-76
and DEC-143; their current sampler/tests remain active until the implementation
changes them together. Preserve their no-noise intent, one-root context model,
and counters for routine outcomes.

The SigNoz path branches from incoming OTLP **before** the old Jaeger `chat`
filter and Langfuse has-model selector. Retain complete selected traces, including
user-visible failures before any model call. Dropping a span at SDK head sampling
cannot be undone by a collector after an error occurs.

Select whole traces using actual entry-point outcomes, not one global latency
threshold for HTTP requests and long agent turns. Tail-sampling decisions need a
window/capacity appropriate to Nora's measured durations and late spans; do not
copy Trustless's window or threshold. If there are multiple sampling collectors,
route all spans of a trace to the same sampler. Compute rate metrics from the
unsampled stream when deriving them from spans.

Selecting a trace and retaining its content are independent. Outcome-dependent
content capture needs buffering or another proven mechanism; a stock tail sampler
does not automatically retain skeletons of all traces and full contents of some.
At the observed LLM volume there is no demonstrated need to drop healthy AI traces
just to imitate high-volume API sampling. Start with complete AI traces; set
broader application retention from measured ingestion, queries and disk growth.

### Durable logs and correlated errors

Keep structured stdout as the single application log source. Include active
trace/span IDs when available, alongside existing severity, exception fields and
turn provenance; a line outside a span has no invented correlation ID. Sentry
continues error capture, with the same active OTel trace and deployed release,
without creating a second tracing owner.

Persist logs outside the lifetime of a container. Use persistent host journald
with Docker's journald driver and a compatible reader, then forward to SigNoz.
The currently deployed collector image does not include `journalctl`; a journald
receiver declaration alone cannot read the journal. Verify a compatible reader
image/runtime and host mounts before switching the driver. Keep journal size/time
retention explicit. A durable source survives container recreation; it does not
reconstruct logs already deleted with an old container.

Persist reader cursors and exporter queues where supported, and measure replay,
rotation and downstream-outage recovery. Cursor persistence alone is not a durable
export queue. Bound batches/queues and configure `memory_limiter`/backpressure;
state what happens after buffers fill. Delivery is not claimed exactly once:
verify one canonical ingestion path and quantify any retry/replay duplicates.
Do not also send the same records through an application OTLP logging bridge.

### Capacity and failure boundaries

Trustless's historical incidents establish reachable costs, not Nora's required
resource sizes: ClickHouse ran out of merge/TTL scratch space; write stalls grew
collector memory; percentile queries hit query memory limits; duplicate log
paths inflated storage. Its Longhorn expansion incident was a storage-layer
failure that this Compose deployment does not inherit.

Measure ingest bytes, retained storage growth, query load and peak memory under
Nora's intended retention. Leave disk headroom for ClickHouse merges/cleanup;
TTL is not a storage quota. Verify the chosen release's reserve/backpressure
settings rather than blindly copying old ClickHouse configuration. A 4 GB Docker
prerequisite is not a measured steady-state footprint. Missing ingestion must
be distinguishable from a genuine zero-error/zero-usage interval.

### Cutover and acceptance

The backend's cutover sequence, acceptance evidence and rollback belong to the
observability repository (`mikeng-io/nora-observability`), not here. What Nora
guarantees to it: spans on the OTLP endpoint in `[obs.tracing]`, `/metrics` on its
services, structured logs on stdout, and the generic `compose.d/*.yaml` hook.
SDK proof, backend proof, merged code and deployed acceptance remain separate
states, and the operator is told before any live deploy.

---

## The three signals

The boundary is not a style preference: a trace store dominated by ingest
plumbing cannot be read for the turns that matter.

| signal | store | answers | the shape of its question |
|---|---|---|---|
| **metrics** | each service's `/metrics` (`:9100` for Nora) | how many, how often, with what outcome | *aggregate*, over the deployment |
| **traces** | the OTLP backend ([above](#accepted-direction-self-hosted-signoz)) | what happened in THIS turn, in what order, at what cost | *one instance*, re-derivable |
| **logs** | stdout, JSON lines (`docker logs nora`) | what a specific line of code saw | *forensic*, after the fact |
| **errors** | Sentry | which stack trace, how often, and is it new | *grouped*, per exception |

**The rule that keeps them apart:** a trace is worth keeping when the work under
it *can contain a model call*. Everything else Nora does — sequencing ingest
stages, writing a row, resolving an identity, counting a refusal — is plumbing,
and plumbing's questions are the metrics'.
That is R-76; `docs/engineering/conventions-rationale.md` has the argument and the numbers.

Metric names are append-only. The six retired `nora_message_reading_*` counters
stay declared at zero so saved queries remain valid; the later `nora_extraction_*`
family left with the per-message extraction worker it measured
(docs/design/cognition/graph.md). Reading statements now persist through Cognition
step one; its own trace and budget instruments measure that path.

**Three states on every instrument, never two** — `ok` / `nothing_found` /
`unavailable`. A wiring gap is `unavailable` ("I could not check"), never
`nothing_found` ("there is nothing"). This is R-27, and it applies to a span
attribute exactly as it does to a counter label: `nora.outcome` on a
`comprehend` span carries the same word its counter does, so an operator holding
one media handle does not have to reason about a deployment-wide rate.

---

## How a span reaches a collector

Two stages, and only the first is in this repo.

**① The SDK sampler (`nora/obs/tracing.py`)** records and exports every root;
children inherit under `ParentBased`, so a child never re-decides. A root
declares `nora.trace_kind` (`generation`, `plumbing` or `queue`) as a retention
hint; an undeclared or unknown kind is still exported, with a warning for an
unknown one.

* **`nora.trace_kind` on a non-root does nothing.** It is not an error, it is
  inert, and it reads to the next person as though it were working.
* **Set it at span start.** `span()` takes its attributes as arguments for that
  reason; an attribute added by `annotate()` later is not part of the root's
  start attributes.

**② The backend's collector** decides retention from that hint and the trace's
content. It is configured in `nora-observability`, not here; read its installed
configuration before concluding a span was dropped.

The endpoint is `[obs.tracing] endpoint`, and its `/v1/traces` path is
**required**: `OTLPSpanExporter` appends it only when the
endpoint comes from an environment variable, and a literal `endpoint=` is used
verbatim — without the path it POSTs to the collector root and 404s.

### Session and observation type (`TraceIdentityProcessor`)

Langfuse is a trace store; what makes it more than a list of traces is that a
trace belongs to a **session** and each span has a **type**. Read back
2026-10-01: `/api/public/sessions` held 0 items and 100 of 100 recent traces had
a null `sessionId`; 55-70% of an engagement trace's observations were untyped
`SPAN`s (`store.*` reads, stage spans, one `execute_event_loop_cycle` per model
call) against 4-16 generations.

`nora.agent.telemetry.TraceIdentityProcessor` is registered on the provider in
`setup_agent_tracing`, so it sees Strands spans and Nora's own alike:

* **Session.** A span started with `nora.conversation_id` (the roots and the
  stages that pass it to `span()`) gets `session.id`, which Langfuse reads, and
  `gen_ai.conversation.id`, which OTel GenAI defines as "session, thread". A
  span without it inherits its parent's `session.id`, because Langfuse asks for
  it on each span. Strands spans always take this path: Strands opens a span
  and sets `trace_attributes` after it started, past what the processor sees,
  so the bare `conversation_id` in `trace_attributes` stamps nothing. Inheritance
  follows trace parentage, so a detached span cannot take another room's
  session. The session is the room, so a
  group room is one long session: the docs are silent on session length, and
  OTel's own definition of a conversation is the thread, not a day.
  An id Langfuse would drop (over 200 characters, or non-ASCII) is left
  unstamped, never truncated.
  A Dreamer unit has no room. `dream_loop` opens each (adaptor, key) unit as
  its own `dream:<adaptor>` root carrying adaptor, key and `nora.outcome`, and
  its `nora.dreamer.pass_id` is the session, so one tick's units group as one
  session. Before 2026-10-09 a tick was one `dream.pass` trace that named no
  adaptor.
* **User is not stamped.** A Langfuse trace has one `user.id` and a group
  room has many senders, and it would name a person on a trace whose
  attributes are provenance only (`trace_attributes`). Whether a person's id
  belongs there is the operator's call, not a gap this processor fills.
* **Type.** `langfuse.observation.type` is set from the span name, first match
  wins: `engagement.admission` is a `guardrail`, `store.*` a `retriever`, other
  `engagement.*`, `agent.prefill` and `execute_event_loop_cycle` a `chain`.
  Anything else is left to Langfuse, which types model calls, agents and tools
  from their GenAI attributes (read back as GENERATION, AGENT, TOOL). A span
  that already declares a type keeps it.

The processor is never load-bearing: a failure costs the stamp, not the span.
Enforced by `tests/unit/test_trace_identity.py`, including a test that reads the
stamp through the provider `setup_agent_tracing` registers, because a class
that exists and passes alone says nothing about the provider the deployment
runs.

---

## Instrumenting a model call

**As of 2026-09-19, Nora no longer hand-spells the GenAI/Langfuse dialect.**
There are two paths, and which one a call site uses depends on whether it goes
through the Strands Agent SDK at all:

**Agent-backed calls** (the tag turn, the debrief fold, the standing fold —
all three via `nora.agent.structured.ask_text`/`ask_structured`, since
`4448c737`) need **no instrumentation code at all**. Strands' own `Agent`
instruments itself: an `invoke_agent {name}` span plus a `chat` model-invoke
span underneath it, both carrying the OTel GenAI semantic conventions and
Strands' own redaction lever (see "Trace content redaction" below). A
caller that wants extra structured fields on those spans (`nora.tag_id`,
`nora.conversation_id`, a call label) passes them as `Agent(trace_attributes=
{...})` — `ask_text`'s own `trace_attributes` parameter threads this through:

```python
got = await ask_text(
    model=provider, prompt=prompt, timeout_seconds=timeout, system_prompt=system,
    agent_name="debrief",
    trace_attributes={"nora.tag_id": tag_id, "nora.conversation_id": conversation_id},
)
```

Do **not** additionally wrap an `ask_text`/`ask_structured` call in a span of
your own — the Agent already opens one, and a second span around it produces
two overlapping traces for one model call (exactly the defect this replaced
in the retired legacy debrief stage).

**Raw `chat.completions.create` calls** (the lesson check, the vision
describer — the two that must stay off the Agent SDK; see "What counts as a
generation" below for why) instrument through
`nora.agent.telemetry.start_raw_model_span`/`end_raw_model_span`, thin
wrappers around Strands' own `Tracer.start_model_invoke_span`/
`end_model_invoke_span` — the same span shape and vocabulary a real Agent
invocation produces, without needing one:

```python
from nora.agent.telemetry import end_raw_model_span, start_raw_model_span

span = start_raw_model_span(
    messages=[{"role": "user", "content": [{"text": prompt}]}],
    model_id=model, system_prompt=system,
)
response = await client.chat.completions.create(...)
end_raw_model_span(
    span=span, content=content, finish_reason=finish_reason,
    input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens,
    total_tokens=usage.total_tokens,
)
```

`nora.infra.vision.client`'s raw call is the one exception that instruments
neither way — see "Known gaps" below.

**Enforced, in the narrower sense that survives the migration**:
`tests/architecture/test_raw_model_calls_use_strands_telemetry.py` still scans
for a hand-typed `gen_ai.*`/`langfuse.observation.*` string literal outside
`nora/agent/telemetry.py`, so a call site cannot reinvent a THIRD dialect
alongside Strands' own. It does **not** — and, given `nora.obs` may not import
`nora.agent`, cannot — bind `trace_safe` (or any redaction) to a call site the
way the old `generation()` docstring implied; see the redaction section below.

**Why this replaced the old helper.** `nora.obs.tracing.generation`/
`annotate_generation` were a hand-rolled `langfuse.observation.*` + `gen_ai.*`
dialect that two call sites had already spelled two different ways before the
helper existed (read back 2026-09-09: 1041 live traces, four dialects, one
modality invisible) — and Strands' own `Tracer` already implements the same
convention, upstream-maintained, for the SDK path. Keeping a second,
hand-rolled copy of that convention for the four raw/hand-instrumented call
sites meant maintaining two things that had to agree with each other and with
Strands' own spelling; adopting Strands' vocabulary for the raw path too
removes the second copy. It also fixed a live bug the old design carried
silently: the debrief/standing fold moved onto a real Strands `Agent` in
`4448c737`, but nothing removed the OLD hand-rolled `generation()` wrapper
still sitting around that call — so every fold, consolidate, and verdict call
produced two nested, overlapping traces (the hand-rolled span AND Strands' own
agent/model-invoke spans underneath it) for one model call, which is the
concrete shape behind "10+ separate traces per message" in Langfuse.

### Trace content redaction

Trace content goes only to the owner-controlled collector on Nora's own host, and
Strands' native redaction lever stays off, so every Agent-backed model call,
including the tag turn's own, sends its real content to that collector
([ADR 0043](../adr/0043-trace-content-stays-owner-local-and-the-sdk-redaction-lever-stays-off.md)).
Never point a trace exporter off the host: nothing in the code notices, and the
decision does not hold there. Field-level redaction, if it is wanted, is the
collector's job.

The lever is `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_unredacted_attributes=<list>`,
an allowlist of the keys that stay readable:

- token absent: nothing is redacted (the current setting);
- token present with an empty list: `gen_ai.input.messages`,
  `gen_ai.output.messages` and `gen_ai.system_instructions` become `[REDACTED]`;
- entries are separated by `;`, and only a single trailing `*` is honoured
  (`gen_ai.output.*` matches, `gen_ai.*.messages` matches nothing);
- `gen_ai.input.messages` covers the group transcript, tool arguments and tool
  results together, so the transcript cannot be redacted without the trajectory;
- the agent span carries the doctrine as a plain `system_prompt` attribute that
  the lever never reaches.

The lever is a config surface, not a per-call-site obligation: there is no
`trace_safe`-style call a debrief/standing-fold caller makes, because there is
no seam to intercept Strands' own event recording (`Tracer._add_event_messages`
writes the real messages directly). `nora.agent.security.trace_safe` still
guards the exits it owns (dream-screened replies, place lookups), but no call
site uses it to pre-screen content bound for a trace: the two raw call sites
below never send real content (see "What a raw call owes", above).

---

## What counts as a generation

**A call to a language model.** Not everything that runs a model:

| call | generation? | why |
|---|---|---|
| the tag turn, the debrief fold, the standing fold (Strands) | yes | instrumented by the SDK itself — a real `Agent` invocation since `4448c737` |
| the lesson check | yes | raw `chat.completions.create`, instrumented through `nora.agent.telemetry.start_raw_model_span`/`end_raw_model_span` |
| the media comprehension (`comprehend`) | yes | a describer or a summarizer under every branch, though the describer's own raw call has no model-invoke span of its own (Known gaps, below) |
| the STT service (`deploy/stt`) | **no** | local ASR on Nora's own private network, not an LLM |

The STT line is the one that needs saying out loud, because its absence looks
like an oversight. Its outcome ships on `nora_speech_transcriptions_total` with
R-27's three states — the Prometheus question it actually is — and the words it
produces *do* reach a trace, through the summary pass over the transcript, which
runs under `comprehend`. Putting local ASR in an LLM-observability tool is a
small version of the 97%-plumbing mistake.

**A raw model call owes more than a span.** Two paths bypass the agent SDK
deliberately (the lesson check and the vision describer — down from four
before `4448c737` moved the debrief and standing fold onto the SDK
transport), and what such a client must carry itself — a bound, a
`finish_reason` read, a usage annotation where the layering allows it — is
enforced separately by `tests/architecture/
test_raw_model_calls_carry_their_own_machinery.py`. That gate and the dialect
gate above (`test_raw_model_calls_use_strands_telemetry.py`) are
complementary: one is about what the *client* does, the other about how the
*span* is spelled.

---

## Reading it back

No claim about tracing is finished until the trace has been read back. The
Langfuse and Jaeger UIs answer from a dev machine on the LAN, but authenticated
reads run ON the deploy host (`ssh nora-host`), so the key never leaves it.

**Langfuse.** Credentials are the base64 blob inside `LANGFUSE_OTLP_HEADERS` in
the deploy host's `~/workspace/nora/.env`, URL-encoded (`%20` after `Basic`,
`%3D` for each `=` of padding): decode the `%3D` or every call is 401. Use it as
HTTP Basic auth. Other `workspace/*/.env` files hold keys for *different*
Langfuse projects and will 401 against Nora's. Run authenticated reads on the
deploy host, so the key never leaves it (the `nora-readback` agent skill has
the full command):

```bash
# on the deploy host; B64 is the header value after `Basic%20`, with %3D decoded to =
curl -s -H "Authorization: Basic $B64" "127.0.0.1:3100/api/public/traces?limit=50&page=1" -o traces.json
curl -s -H "Authorization: Basic $B64" "127.0.0.1:3100/api/public/traces/<full-32-char-id>" -o one.json
```

Write to a file and parse the file: with `rtk` on the path, piping `curl` into a
parser gets you a *schema summary* instead of JSON.

**Jaeger.** `127.0.0.1:16686/api/services` on the deploy host, then
`/api/services/nora/operations` — the fastest way to answer "does this span name
reach a collector at all", remembering that Jaeger holds only the spans that are
*not* generations.

**Prometheus.** `ssh nora-host 'curl -s localhost:9100/metrics | grep ^nora_'`.
Read the counter first: it tells you whether the work is happening, which
separates "not instrumented" from "not running" before you go looking for a
span.

---

## When a span is missing

In the order it is worth checking, because each step is cheaper than the next:

1. **Is the work running at all?** The Prometheus counter for that path. A
   missing span and an idle path look identical in a collector.
2. **Did the backend's retention drop it?** The SDK exports every root; a
   `plumbing` root is kept or dropped by the collector's policy (②).
3. **Is it a root when you think it is a child, or the reverse?** Trace ids
   answer this and nothing else does — a rootless span *is* a trace, so "one
   trace with gaps" and "N traces" are the same picture until you compare ids.
   `create_task` inheritance is the usual cause.
4. **Which store should have it?** Query the store the running endpoint feeds;
   absence from another store is not absence.
5. **Did the export itself fail?** Export happens on `BatchSpanProcessor`'s
   background thread and never surfaces in the app. A wrong endpoint path 404s
   silently (see above).

Tests assert against the collector the deployment actually has: the
`exported_spans` fixture in `tests/conftest.py` is built with production's own
`build_sampler()`, so an assertion about "what reaches the collector" is not
measuring a provider no deployment runs.

---

## Logs

`nora/obs/logging.py` — structlog in front of the root logger, rendering **JSON
lines** to **stdout** (a `StreamHandler`; read them with `docker logs
nora`, and `| jq` because they are JSON), with secret
redaction (R-16) and `tag_id` bound through
`structlog.contextvars` so every line emitted during a turn carries it without
being threaded through call signatures.

Every call site uses plain stdlib `logging.getLogger`; there is no
`structlog.get_logger()` anywhere. Third-party libraries' records ride the same
`foreign_pre_chain` into the same JSON stream.

Logs go to stdout; there is no `data/nora.log`.

### The fields

| field | on | what it is |
|---|---|---|
| `ts` | every line | RFC 3339, UTC, `…Z`. Never naive — a store windows and sorts on it |
| `level` | every line | `INFO`/`WARNING`/… — what a HUMAN greps, and what `docs/operations/runbook.md`'s saved queries were written against |
| `severity_number` | every mapped level | OTel SeverityNumber — what a MACHINE compares |
| `logger` | every line | dotted module name |
| `message` | every line | the event |
| `tag_id` | inside a turn | bound by the engagement pipeline and the fire path |
| `exception`, `exception.type`, `exception.message`, `exception.stacktrace` | on an exception | the blob, plus OTel's three parts |

### Severity is a number, not just a word

`level` sorts alphabetically — ERROR before INFO before WARNING — so "at least
a warning" cannot be expressed as a comparison over it. The [OTel Logs Data
Model](https://opentelemetry.io/docs/specs/otel/logs/data-model/) exists for
that, and defines the answer as a number in **bands**: TRACE 1-4, DEBUG 5-8,
INFO 9-12, WARN 13-16, ERROR 17-20, FATAL 21-24. `severity_number` carries it,
and `SEVERITY_NUMBERS` in `nora/obs/logging.py` is the mapping.

We emit the BASE of each band, because nothing here distinguishes "a slightly
worse ERROR". **An unmapped level gets no field rather than a guessed one** —
the same three-state discipline R-27 imposes on every other instrument: absent
means "not stated", never "zero".

The ingester applies the same rule on the collector side: its `severity_parser`
promotes a declared `level` attribute to the record's NATIVE severity fields,
at the same band bases, so SigNoz/MCP severity filters see these lines. A body
with no `level` (unstructured bridge lines, level-less JSON) is skipped, an
unmapped level passes through UNSPECIFIED, and nothing is dropped. Reading
back, native `severity_number`/`severity_text` are the promoted fields;
`attributes.level` and `attributes_number.severity_number` are the app's own
copies and both remain.

### An exception is three fields, not one blob

`format_exc_info` renders the whole traceback into one `exception` string with
the type and message buried in its last line, which makes "how many
`TimeoutError`s since the deploy" a substring search over multi-line blobs. The
[OTel exception semantic
conventions](https://opentelemetry.io/docs/specs/semconv/exceptions/exceptions-logs/)
name the three parts and `_exception_fields` writes them; the blob stays, so
saved greps keep working. Those conventions also say an unhandled exception
SHOULD be recorded at ERROR (severity 17), which is what `log.exception` does.

**A traceback we cannot parse sets neither derived field** rather than half of
one — the last line of a Python traceback is `Type: message`, or a bare `Type`,
and anything else is left alone.

### A log line is not a metric

This is R-76's judgement, one signal over. It was learned the same way and cost
the same thing: measured over 37 days on the deployment, **78% of 205,099 log
lines said that nothing had happened**.

- `aiohttp.access` — 108,441 lines (53%), one INFO per poll of a server that
  routes `/health` and `/metrics`. Silenced at the source (`access_log=None` in
  `nora/obs/health.py`). How often something scraped is a question for the
  scraper; whether the endpoint is healthy is the healthcheck's own verdict.
- `nora.heartbeat` — 51,964 lines (25%), two counters restated every minute
  whether or not they moved. Now **INFO when they moved, DEBUG when they did
  not**, with the first beat always INFO because it records where the counters
  started.

The rule that generalises: **if the answer is "how many, how often, with what
outcome", it is a counter, and a log line that restates it every interval is a
third copy of a number two other systems already hold.** Log an EVENT — a
decision, a refusal, a failure, a state change — not a reading.

**The known cost, stated rather than discovered later:** an idle-but-alive
deployment now emits nothing at the default level, so the log alone no longer
distinguishes idle from dead. That was always better served by `/health` and by
the `nora_*` gauges, and it comes back the moment anything scrapes them — see
the gap below.

### Not settled

What to log at WARNING versus ERROR, and which fields a given event must carry,
is still per-author. The transport, the field set and the two rules above are
conventioned; the editorial judgement is not.

## Alerting

The alert rules, their catalogue, the notification channel and how they are put
live belong to the observability repository (`mikeng-io/nora-observability`).
Nora's side of that contract is below: the metric series and log lines the rules
read, and what counts as an error.

### The admission-projection surfaces

The four platform bridges expose bearer-protected `/metrics` on their existing
private API ports (Signal 18090, Discord 18093, WhatsApp 18081, Instagram
18082). The ingester scrapes those counters alongside the application's queue
inspector metrics. Its `NORA_BRIDGE_API_TOKEN` projection uses the same non-empty
API-token override, then legacy `NORA_BRIDGE_TOKEN` fallback as the bridges;
`nora-observability:scripts/signoz_compose.py` obtains both through the existing private `source()`.
No additional credential is introduced. Missing scrape credentials produce a
failed target, never an authenticated zero. The publisher's existing 8091 metrics
endpoint is also scraped over `signoz-network`.

`bridge-projection` answers three endpoints on `8091` (private `nora`
network, no published port): `/live` is process liveness — the Compose
healthcheck uses it, so a stale projection never causes a restart loop.
`/health` is authorization truth: 200 only when every publisher's file is
fresh, 503 with a per-platform body (`stale`, `files`, `self_stale`,
`write_stale`, `key_mismatch`, `directory`) naming the cause. `/metrics`
renders the shared registry — the same one the `ReloadFiles` watchers
write to, so policy/identity reload outcomes are visible in one place.

The alert-relevant signals are the same two absences as everywhere else in
this section: `up` for the 8091 scrape (publisher dead — bridges are
enforcing stale or deny state) and a `stale`/`ok:false` `/health` body
persisting past a tick (sources fixed but not landing, a failed write, a
mismatched account leg, or a bridge directory that stopped answering).
Both are absence conditions, not error rates — a publisher that keeps
serving while its sources rot is exactly the silent case this alerting
exists for. The artifacts themselves carry `generated_ms` (write time)
and `revision` (content hash), so "file says X, is it current?" reads off
the JSON, never off the process's word.

**What this pipeline cannot say, stated rather than discovered.** There is **no
dead-man switch**: `IngestionSilent` is evaluated BY the SigNoz backend, so a
backend that is down cannot report its own death — a structural ceiling. A dead-man switch needs a receiver OUTSIDE this deployment that
alerts on the absence of a regular ping (an external heartbeat service); the
repo carries none. **Not alerted on, on purpose** (a guard needs a consequence,
[code standards](../engineering/code-standards.md#what-a-change-contains)): a
restart loop, a rising error count, a stalled cognition wake loop, a stimulus
backlog, failing cognition sessions and a lost delete. None had a consequence an
alert would act on. A cognition problem is read from the rows (`cognition_wake_outcome`, `cognition_session`) when someone notices.

`UnavailableOutcomes` is written generically over every `*_total` carrying the
label, so a counter added next month is covered the day it ships — the same
derive-don't-hand-copy rule AGENTS.md holds for label vocabularies. Its summary
names the counter through the query, not `{{ $labels.__name__ }}`, which renders
empty because Prometheus drops the metric name in `increase` and `sum`. `nora_computer_calls_total` is the one
series left to its own thresholded rule.

**The computer is a labelled gauge on purpose (DEC-261).** `nora_computer_up` is
`{target="computerd"}`, set by a 30s authenticated probe and by every computer
call. An unlabelled gauge is exported at 0 from the moment it is declared, so a
deployment with `[computer] enabled = false` would read as a computer that is
down; a labelled one has no sample until it is set, so "not applicable" is the
absence of the series and `ComputerDown` (`== 0`) stays silent. The cost of an
absence-free rule is that a dead Nora exports nothing either, and `TargetDown` is
the rule for that. The two computer counters are created at zero at start
(`nora.app.computer_metrics.ComputerMetrics.prime`), because `increase()` over a
series whose first sample is already 1 reads 0 and a rare failure after one of
nora's frequent restarts would be invisible to the rule written for it.
Read back: `ssh nora-host 'curl -s localhost:9100/metrics | grep ^nora_computer_'` shows
`nora_computer_up` (1 when healthy) and the zero-valued counters; with the computer
off it shows neither.

**Thresholds are deliberately slack** (900s for platform silence, not the old
script's 300s; a 12h repeat interval). A rule that cries wolf is a rule
somebody mutes, and a muted channel is the state we started from.

### What counts as an error

Sentry (`nora/obs/errors.py`, `[obs.errors]`) holds the other half, and the
split is not about tooling preference:

|  | Sentry | Prometheus |
|---|---|---|
| answers | "what threw?" | "what stopped?" |
| detects | a bad event **appearing** | a good event **disappearing** |
| sees | the 223 `log.exception` sites, plus anything escaping to the top | a counter label, a gauge that stopped moving, a target that went away |

**Neither substitutes for the other here, and the asymmetry is architectural.**
This codebase is built not to raise — 210 docstrings promise it, 45 metric specs
declare an `unavailable` state — so its characteristic failure is a counter
label rather than a traceback. Nothing threw when the media read exported zero
traces for two weeks; nothing threw when `nora-egress.service` was dead for
sixteen days. Sentry would have shown green through both.

Sentry is errors **only** — `traces_sample_rate` is 0. A second tracing
pipeline would write a second, incompatible trace id for the same turn, and a
trace that exists twice differently cannot be re-derived from either copy.
`instrumenter="otel"` alone does not make the link either — measured on
sentry-sdk 2.44.0, an event raised inside a live span still invents its own
trace id — so `otel_span_processor()` attaches the SDK's `SentrySpanProcessor`
to the SAME `TracerProvider` at every entry point, and the event then carries
the span's own trace/span id. Proven in-memory in
`tests/unit/test_sentry_otel_correlation.py`; tracing stays with
`nora.obs.tracing` and lands in the OTLP backend.

## Known gaps

Recorded here so they are findings rather than surprises.

- **WARNING-versus-ERROR is still per-author**, as is which fields an event
  must carry. The transport and the field set are conventioned now; the
  editorial judgement is not.
- **A video comprehension is one span covering several sequential model calls.**
  The per-chunk calls are not individually visible; the caveat about what the
  read did not see rides in `provenance` instead.
- **Debrief and standing-fold content is not pre-screened.** Those calls run
  through a Strands `Agent`, so their content reaches the collector however
  Strands' own event recording writes it, with no seam to substitute
  pre-screened text: it is as unredacted as the tag turn's Agent-backed content
  ([trace content redaction](#trace-content-redaction)).
