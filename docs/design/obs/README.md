---
class: design
subject: observability, the evidence a claim about a turn is re-derived from
owns:
  - trace roots own their stages: "one root span per entry point, its stages and actions its children; spawned work attaches its intended context explicitly"
  - trace content boundary: "a trace carries a model call's full input and output, to a sink the operator owns, and nowhere else"
  - usage record: "one row for each model call: when, for which group and job, which model, how many tokens, how long and how it ended, without a word of it"
  - silent failure: "Nora is silent when a turn fails, so broken looks like quiet; failures are made legible by counters and traces, never by error text to the room"
area: obs
links:
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/control-panel.md, rel: uses}
  - {to: docs/operations/observability.md, rel: uses}
---

# Observability

Nora's claims about what she did are only as good as what can be read back. The
trace of a turn is the evidence for every statement about it: what the model
saw, which tools ran, what was delivered, and under which doctrine. Nothing
here is cognition state: observability records what the loops did and decides
nothing in them.

How the pieces are deployed, queried and recovered is in
[operations](../../operations/observability.md).

## Her record and her telemetry

Two stores answer two kinds of question, and only the first is part of Nora.

| | her own record | telemetry |
|---|---|---|
| answers | what did she do, who changed what, what did it cost | why was it slow, what broke inside, what did a model see |
| held in | her database, whole, for as long as the instance [says](../system/settings.md); changes for as long as [the release says](../system/settings.md#a-change) | any backend that takes OpenTelemetry, for as long as that keeps it, perhaps thinned |
| read by | the [control panel](../web/control-panel.md) and the API | whoever operates her, in that backend |
| without it | she does not run | everything she does and every page still works |

- **No page asks a telemetry backend for anything.** So Nora needs none, and no key to a store with every
  prompt stands near the door. Where the operator named a trace viewer, a pass leads to it by a link.
- **There is no audit log beside the record.** Who changed what is the
  [operation](../api/conventions.md#operations), what she did is her [acts](../cognition/acts.md) and passes, and a page reads
  them together. A copy would be a second truth.
- **Each model call leaves a usage record**, made from the measurement its span carries, so the two cannot
  count differently. What a provider did not tell is unknown, never zero.
- **Cost is worked out when it is read**, from the usage and the model's price at that time. A model with no price is
  *not priced*.

## Parts of telemetry

| part | answers |
|---|---|
| **traces** | what happened in one pass, in order, and what each model call saw and said |
| **metrics** | how often, how long and how many, across passes |
| **logs** | what the process said where no span applies |

## Roots and stages

Every entry point has exactly one **root span**: a pass of either loop
([execution](../cognition/execution.md)), a message a bridge captured, a round of a
poll, a deferred delivery. Its stages and actions are its children, so a trace has one
shape whatever started it.

**One message is one trace**, from the bridge that captured it through the queue, the
reading and the engagement to the reply that left. Each part is a child of the one that
handed it over, however much later it runs; only a second attempt also links to the first.
What arrives again after a restart and is already known is counted, not traced.

Spawned work does not inherit its caller's context. A task that outlives its
caller, or whose duration would hold the caller's trace open, **attaches the
context it intends**: to the root it belongs under, or to its own root. A
detached job that makes model calls opens its own root and declares it holds
one; it is not dropped for being detached.

A root declares what it holds: a model call, a message on its way, or a round of a poll.
The declaration says which traces a full store may thin first. None is a reason to leave
a trace out, because a job whose trace is missing is not evidence, whatever its counters say.

A call out is never a root. One that no work made, such as an idle poll, leaves no span,
so each loop that does work opens a root for its round. A loop that looks every few
seconds opens one only when it found something to do.

A failure is an error on its span with a reason, also where the code went on. A reason is
one of a closed list of words and names no one.

Every call to a database, a queue or another service is a child span that the
library's own instrumentation opens. Nora opens a span by hand only for what no
library can tell, such as the outcome of a turn. `nora.obs.bootstrap` starts all of
it, once for each process, from the composition root.

Provenance on a span is ids and hashes only: the pass, the room, the doctrine
revision. No content rides in an attribute that is meant only to identify.

## What a trace carries

A trace carries each model call's full input and output, including the room
text and the injected context, and the arguments and results of tools. Debugging
and evaluation need to read them, and a reading that cannot be reproduced from
its trace is not evidence.

- The sink is one the operator owns and operates, on the host. The disclosure
  boundary is whoever can read the sink: the same people who can read the record
  those messages already sit in.
- No content is exported off the host. A sink somewhere else is a new disclosure
  that needs its own decision; for one that an operator merely names, nothing in
  the code would notice that change on its own.
- Where Nora runs as functions on AWS there is no such host, and her traces go to
  the operator's log group there **without words**: which calls, how long, how many
  tokens, how they ended, and ids. What a call saw and said cannot be read back.
- A process that is stopped between answers sends its spans before each answer. It
  waits a bounded time for that, and a sink that is away costs the spans, never the work.
- Scope is enforced when a pass is assembled, never when a span is exported
  ([boundaries](../cognition/boundaries.md)). By the time a span exists, the
  disclosure it records was already authorised, so the guards that bound what
  reaches a room do not bound what reaches a trace.
- A library's span says which call it was, how long it took and how it ended, never a
  value that was in it: an address is a host and a route, a statement has placeholders,
  a queue command has no key, an error has a type and no text. On Nora's own spans a
  database error keeps its first line, without the row or value it quotes.
- The trace context goes only to Nora's own services. A third party gets none, and
  baggage crosses no process. A process strangers call joins no trace a caller names,
  and no error of its spans keeps its words.
- The requests of one [page visit](../web/README.md#how-long-a-page-takes) go together in a trace that
  Nora chooses, under a key that never leaves the process. A page only says which of its requests belong
  together, and only one of somebody signed in, on the portal's own origin, is heard.
- Withholding content is a decision about fields: transcript, tool results and
  the doctrine are different disclosures, and a switch that cannot tell them
  apart removes the evidence along with the exposure.

## What a log line is

One line of standard output is one JSON object, the same in every process of ours and in
every language. The names are those of the OpenTelemetry log data model where a store or an
alert does not already read another.

| field | the model's name | holds |
|---|---|---|
| `timestamp` | Timestamp | RFC 3339, in UTC, with milliseconds: `2026-12-25T04:05:06.789Z` |
| `level` | SeverityText | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `severity_number` | SeverityNumber | 5, 9, 13, 17 or 21, which can be compared |
| `message` | Body | what happened, in our words |
| `service.name` | Resource | the process, by the name its spans carry |
| `logger` | InstrumentationScope | the part of it that speaks |
| `trace_id`, `span_id` | TraceId, SpanId | inside a span only |
| `exception.type`, `exception.message`, `exception.stacktrace` | the same | on a caught error |
| any other | Attributes | ids, counts and closed words |

A line tells of an event: a decision, a refusal, a failure, a change. How often something
ordinary happened is a counter. A line holds no text of a message, no name of a person or a
room and no number of a phone. A product that is not ours writes its own format, set to JSON
where it can and to warnings where its ordinary lines name a request.

## What an error report carries

An outside service groups errors, if the operator switches that on. An error reaches it as
its kind, its place in the code and the log line's own wording, with the trace id. The text
of the error and the values in the line stay in the log, because either can quote a person:
a database names the row it refused.

## Instruments

- Every instrument keeps its three outcomes apart, as the anchor requires
  ([execution](../cognition/execution.md)): a wiring gap or a failed read is
  unavailable, never an empty result.
- A metric is declared once, has a call site, and takes its labels from the
  code that emits it. A declared series nothing can increment is a lie.
- Every zero is paired with a positive control, so a count of nothing can be
  told from an instrument that is off.
- The cost of a stage is measured as well as its result, and a log line is not
  a metric.

## Build identity

What version she is running is answered by [agent](../agent/version.md).
