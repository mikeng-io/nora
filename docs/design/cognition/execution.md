---
class: design
subject: "executors, tool calls and their wait window, waking, replay, time and settlement"
owns:
  - Dreamer: "the reflection loop's runtime for wake passes: admission, single-flight per unit, global concurrency, cancellation, budgets and the model call; never a data layer"
  - fire turn: "an engagement pass nobody addressed to Nora, ambient or proactive, run by the fire path with the same stages and guards as a called pass"
  - conversation slot: "the one in-flight engagement pass per room, shared by every path, so a reminder and a tag never run at once in one room"
  - tick: "a logical position on a stable UTC grid, never a count of passes"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Execution

Execution is how passes and actions run: which executor owns each, how long a
pass waits for a tool call, when work is eligible, and what a pass's outcome
settles.

## Executors

| executor | owns |
|---|---|
| **ingest** | observe for platform events and Nora's own acts |
| **watch poller** | observe's receive for watched sources |
| **wake evaluator** | claiming stimuli and admitting a wake pass, with no model call |
| **Dreamer runtime** | the reflection loop's wake pass (the reflection session): admission, single-flight per unit, global concurrency, cancellation, the model call, budgets |
| **tag pipeline** | the engagement loop's called pass for one room |
| **fire path** | the engagement loop's ambient and proactive passes for one room |
| **bridge work runner** | durable intake from transport bridges: owns each event before acknowledging it, and launches the pass |
| **job executors** | delegated work: sub-agent jobs, computer and browser tasks, handed-over tool calls ([acts](acts.md)) |
| **verifier** | study's verify and report |
| **judge** | study's grade, on a model independent of the writer |

No other launcher starts a pass. Collectors, reconnects and maintenance are
plumbing, not executors of the loops.

## Tool calls

A pass's tool calls run under the pass's own executor; a call is an action,
never a pass.

- The calls of one model step run concurrently, and their results return in
  the order the model asked for them.
- All passes draw on one shared pool of tool slots. Engagement passes keep a
  reserve that reflection passes and delegated work cannot take, so a busy
  background never stalls a room.
- In an engagement pass each call has a **wait window**: a configured bound on
  how long the pass waits for it. A call that settles within its window
  returns its result to the step.
- A call still running when its window ends is **handed over**: it keeps
  running as [delegated work](acts.md#delegated-work), gives up any slot of
  the engagement reserve, and the step receives **started** with the work's
  identity in place of a result. The pass continues and ends as usual,
  holding the room's slot no longer than its own steps.
- A step continues once each of its calls has settled or been handed over.
- Deliveries and writes to the graph are never handed over: they
  mean something only inside their pass.
- The handed-over work and its report are intentions like those of any
  delegated work: the pass commits them when its reply promises the result,
  and the reflection loop commits them from the pass's
  [leftovers](loop.md#what-a-pass-leaves) otherwise. A proactive pass delivers the
  report once the work's outcome is recorded and may stay silent. A proactive
  pass that hands over a call moves its own intention to that outcome rather
  than creating another.
- Reflection passes have no wait window; their calls, like a handed-over
  call's, are bounded by the pass's or the job's own limits.

The window is what keeps a room answered: however long the work runs, the
room hears from Nora within it, and the next messages are not queued behind
work that no longer needs the slot. The clock decides, not a declaration made
in advance per tool, because a tool's duration varies with its input. Waiting
for a background call to rejoin the same pass was rejected: it keeps the
slot held for the whole run and needs a second, interim kind of reply. A
separate timeout result was rejected too: work still running at the window is
started, and work stopped at a bound is unavailable with its reason, or
uncertain when an effect may have happened ([acts](acts.md)).

## Waking

The wake evaluator considers a unit when its input has settled, an
[urgent](observation.md#stimuli) stimulus needs a quicker look, enough work has accumulated, the oldest input has waited
too long, or a clock stimulus is due. These are reasons to consider a pass,
never reasons to speak.

**Brakes**: single-flight per unit, global concurrency, cooldown, failure
backoff, spend limits, and an empty agenda — decided without a model.

A wake claims the unit's waiting stimuli together, oldest first up to a bound;
what is over the bound waits for the next wake. A stimulus's room never decides
which wake takes it, except a [direct room](../identity/direct-messages.md), whose
stimuli are claimed apart. Only a closed outcome consumes its claims; a
failed, cancelled, expired or bounded pass leaves them pending. Durable rows,
never process memory, reconstruct pending and in-flight work after a restart.

**A later look is an intention's review time.** When a pass wants to return to
a matter, it commits or revises an intention with a review time; when due, the
clock stimulus starts a pass that reads the subjects as they are then. There
is no separate self-wake.

## Replaying history

A wake pass over history runs in source-time order with the instant of
its evidence as its clock. It reads only what existed then and may still be
read now ([query engine](query-engine.md#past-time)), proposes
understanding only, and never creates present-day intentions, lessons or
sends. A replay that closes records one receipt naming the exact inputs it
observed; a failed replay records none and never takes a live slot. Replay
starts a wake only from items that would stimulate a live one
([observation](observation.md)); source health is read as context, never as a
replay's reason to wake. Any reflection that runs on a replay clock, as an eval
or a backfill does on a copy that already holds later rows, reads behind that
clock in the same way.

## Time

- A logical tick is a position on a stable UTC grid, not a count of passes.
  Wall time places schedules; monotonic time bounds running work.
- A schedule produces occurrences. **Due**, **claimed**, **started** and
  **completed** are separate facts; only an execution outcome says what
  happened.
- A deadline stores one authoritative instant with its calendar provenance.
  Recurrence is computed in its requested zone before it becomes due.
- A slow pass may miss evaluation opportunities but never loses durable due
  work. A restart reads overdue work under ordinary admission and never
  replays empty ticks.

## Settlement and failure

- A pass is open until its outcome is durable, and closing settles its claims
  atomically. An engagement pass settles on its **reply outcome** — the send or
  the silence, recorded. The room's slot is released at the reply, and nothing
  after it waits on another model call.
- Every engagement pass that ends, closed or failed — a veto, a timeout, a
  bound — records its outcome and, when it left any, its
  [leftovers](loop.md#what-a-pass-leaves) stimulus. A leftovers write that fails stays pending and is recovered from
  the pass's recorded items, never by replaying the reply.
- An inbound event is acknowledged only once its owner and work are durable.
  A started act whose outcome is uncertain is read back by identity, never
  replayed.
- **While a room's slot is held, the engagement loop wins**: a reflection write
  to an intention of that room is refused as room-busy and retried after the
  slot is released, against the then-current revision.
- A late pass cannot close over work a later one has claimed.
- Reaching a round, token or time bound is a failed pass, not a normal end.
  What was admitted stays durable and is safe to meet again on retry.
- Input that repeatedly cannot be processed is parked for the operator, never
  silently consumed. An outage never deletes human input.

## Tracing

- How a pass is traced, its root, its stages and spawned work, is owned by
  [obs](../obs/README.md).
- Every instrument keeps three outcomes apart: found, nothing found,
  unavailable.
