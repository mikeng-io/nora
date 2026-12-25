---
class: design
subject: observability, the evidence a claim about a turn is re-derived from
owns:
  - trace roots own their stages: "one root span per entry point, its stages and actions its children; spawned work attaches its intended context explicitly"
  - trace content boundary: "a trace carries a model call's full input and output, to a sink the operator owns, and nowhere else"
  - silent failure: "Nora is silent when a turn fails, so broken looks like quiet; failures are made legible by counters and traces, never by error text to the room"
area: obs
links:
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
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

## Parts

| part | answers |
|---|---|
| **traces** | what happened in one pass, in order, and what each model call saw and said |
| **metrics** | how often, how long and how many, across passes |
| **logs** | what the process said where no span applies |

## Roots and stages

Every entry point has exactly one **root span**: a pass of either loop
([execution](../cognition/execution.md)), an ingest job, a reading, a deferred
delivery. Its stages and actions are its children, so a trace has one shape
whatever started it.

Spawned work does not inherit its caller's context. A task that outlives its
caller, or whose duration would hold the caller's trace open, **attaches the
context it intends**: to the root it belongs under, or to its own root. A
detached job that makes model calls opens its own root and declares it holds
one; it is not dropped for being detached.

A root declares what it holds. A root with a model call under it is kept as a
trace; a root with none is counted, not kept. A job mislabelled as the second
disappears from the evidence while its counters say it ran.

A call out is never a root. One that no work made, such as an idle poll, leaves no
span, so a poll that must be seen is counted or belongs to a root of its own.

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
