---
class: design
subject: "executors, tool calls and their wait window, waking, replay, time and settlement"
owns:
  - Dreamer: "the reflection loop's runtime for wake passes: admission, single-flight per unit, global concurrency, cancellation, budgets and the model call; never a data layer"
  - fire turn: "a proactive pass run by the fire path with the same stages and guards as a called pass"
  - conversation slot: "the one in-flight engagement pass per room, a live pass apart, durable and shared by every path and process, so a reminder, a tag and a reflection write never collide in one room; held under an expiring hold its holder renews"
  - tick: "a logical position on a stable UTC grid, never a count of passes"
  - nudge: "the word, sent once recorded work has committed, that makes the executor owning it look before its own interval ends"
  - work door: "the way to ask Nora for one piece of recorded work when she runs without intervals of her own"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/cognition/wake-policy.md, rel: uses}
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
| **condition matcher** | observe's compute for open intentions: closing them on their witnesses and making one due when its delivery trigger holds, with no model call |
| **wake evaluator** | claiming stimuli and admitting a wake pass, with no model call |
| **Dreamer runtime** | the reflection loop's wake pass (the reflection session): admission, single-flight per unit, global concurrency, cancellation, the model call, budgets |
| **tag pipeline** | the engagement loop's called pass for one room, and its [quiet look](loop.md#passes) |
| **fire path** | the proactive pass for a due intention and delivery of compute results, lost job notices and relays |
| **live call** | the live pass, for as long as its [call](../voice/live-call.md#parts) is open; it takes no conversation slot, and its call requests are called passes, which do |
| **bridge work runner** | durable intake from transport bridges: owns each event before acknowledging it, and launches the pass. A quiet look is its own kind of work with one worker: it is tried once, a call in its room ends it, and whether somebody spoke, edited or called since is asked before a line is written and again just before the platform is |
| **job executors** | delegated work of each kind: service jobs, sub-agent jobs and computer tasks, including tool calls handed over to them ([acts](acts.md#delegated-work)) |
| **verifier** | study's verify and report |
| **judge** | study's grade, on a model independent of the writer |

No other launcher starts a pass. Collectors, reconnects and maintenance are
plumbing, not executors of the loops.

## Nudges

An executor finds recorded work by looking for it, at an interval of its own.
A **nudge** makes it look sooner: whoever records work, or puts it back for
later, says that work of this kind waits under this key, due at this time
(`nora.domain.work_nudges`). It is not a [wake](#waking), which is a pass.

- A nudge leaves only after the transaction that recorded the work commits.
  One that rolls back sends none.
- It carries no content and decides nothing. An extra nudge finds nothing; a
  lost one costs the executor's own interval, which stays the safety net.
- A nudge that fails changes neither the recorded work nor the answer to
  whoever recorded it.
- Failed work is never retried sooner because of a nudge.
- It reaches the executors of the process that sent it. Work another process
  recorded waits for the interval. Where no executor has an interval, a queue
  outside Nora takes the nudge and asks her [work door](#asked-instead-of-waiting).

## Asked instead of waiting

Nora can also run without intervals, where something outside holds the clock.
Her **work door** (`nora.app.work_door`) then does one piece of recorded work
for each request, which names a kind and a key as a nudge does.

- It is no new launcher: each kind runs its own executor's single look, under
  the same leases and holds, so a repeated request finds nothing to do.
- It answers only when everything it started has ended, and it says what is
  left: nothing, something at a named time, or that this is not known.
- It never says that nothing is left when it could not look.
- Its process may be one of many copies of a single started Nora that was held for days. So nothing
  made at the start counts as unique or as recent. A claim of work is settled by the work's own
  state or generation and not by who took it, each hold of a room has an identity of its own, and an
  age is told by a clock that went on meanwhile.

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
- In a live pass a call still running when its window ends is stopped and is unavailable:
  nothing is handed over, because that pass commits nothing.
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

The wake evaluator considers a unit when a wake-capable source group's input has
settled, an [urgent](observation.md#stimuli) stimulus needs a quicker look,
enough work has accumulated, the oldest input has waited too long, a deadline
has passed, or a [due look](wake-policy.md#accounting-attribution-and-anti-starvation-invariants) has waited its limit. Per-source settling windows, batching, ride-along handling,
source cooldowns and daily caps are governed by one canonical
[wake policy](wake-policy.md) shared identically by live evaluation and replay.
These are reasons to consider a pass, never reasons to speak.

**Brakes**: single-flight per unit, global concurrency, unit cooldown, failure
backoff, spend limits, per-source cooldown and daily cap, and an empty
wake-capable agenda — decided without a model. Single-flight holds across
processes: a pass runs under an expiring hold on its unit, as a room's slot
does, and a pass whose hold is lost stops.

A wake claims the qualifying primary trigger group's stimuli first (oldest
first), then fills any remaining capacity up to the batch bound oldest-first
across other pending and ride-along stimuli; what is over the bound waits for
the next wake. A stimulus's room never decides which wake takes it, except a
[direct room](../identity/direct-messages.md), whose stimuli and source-rule
accounting are claimed and tracked apart. Only a closed outcome consumes its
claims, except a deed still owed an [answer](loop.md#what-a-pass-leaves), and charges the primary triggering rule's source cooldown and daily cap;
a failed, cancelled, expired or bounded pass leaves pending what it did not finish. Durable
rows bounded by the replay clock — never process memory — reconstruct pending
work, in-flight state and per-source trigger history after a restart or in
replay.

**A later look at a matter is an intention's review time**; [looking around](reflection.md#looking-around) is not
about one matter and needs no intention. When a pass wants to return to
a matter, it commits or revises an intention with a review time; once due, the
next pass reads the subjects as they are then. There is no separate self-wake.

## Replaying history

Evals and backfill run the normal reflection loop on a copy that may already
hold later rows. Reflection reads at or before the replay clock and applies
current visibility rules ([query engine](query-engine.md#past-time)). Its graph
writes are admitted to the copy as usual. [Tool classes](surface.md#tool-classes)
says what it is offered outside the graph.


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
  [deed](observation.md#deeds) and leftovers stimulus, together. A write that
  fails stays pending and is recovered from the pass's recorded items, never by
  replaying the reply.
- An inbound event is acknowledged only once its owner and work are durable.
  A started act whose outcome is uncertain is read back by identity, never
  replayed.
- **While a room's slot is held, the engagement loop wins**: a reflection write
  to an intention of that room is refused as room-busy and retried after the
  slot is released, against the then-current revision. The slot is durable and
  checked across processes, so separate executors never race on the same room;
  a slot that cannot be read counts as held.
- Each acquisition of a slot is its own **hold**, which expires unless its
  holder renews it. A holder that dies frees the room when its hold expires, a
  clean stop frees it at once, and a holder that loses its hold stops its pass.
  A message leaves only under a confirmed hold, speech in a [live call](../voice/live-call.md#whose-call-it-is)
  apart: the outbound path renews the
  hold before each message and sends nothing once it is gone.
- Starting one executor process never cancels or fails live work owned by
  another process; only work whose lease has expired enters recovery.
- A wake that closes with a deed unanswered consumes everything else it claimed
  and releases that deed, in one step. A failed or bounded wake releases what belongs to the
  gatherings it did not finish, and the answers it gave still stand. A deed that a set number of
  wakes left unanswered is parked for the operator alone, never with its batch.
- A proactive pass that ends in recorded silence settles its occurrence, not its
  intention: the intention closes only on the act its condition names.
- A late pass cannot close over work a later one has claimed.
- Reaching a round, token or time bound is a failed pass, not a normal end. A wake settles
  [each gathering by itself](reflection.md#what-holds-the-steps-together): those it finished are closed
  and only the others' claims are released, to come first in the next wake.
  What was admitted stays durable and is safe to meet again on retry.
- A claimed stimulus that the wake's scope may not read is closed alone with that
  reason, but only when the refusal is certain, judged at the row's current
  revision. While members, a roster or a room the row rests on are unknown, it is
  given back, as is any other that cannot be shown: alone and counted. The wake goes
  on with the rest.
- A wake that ends because rights or membership cannot be read has tried nothing: it
  gives its input back uncounted and tries again, for as long as the outage lasts.
  The growing pause belongs to each input that waits: it holds back no other input, in
  the same room or elsewhere in the unit.
- A stimulus that names several records is shown with those the scope may read, and
  says how many are withheld.
- Input that repeatedly cannot be processed is parked for the operator, never
  silently consumed. An outage never deletes human input.
- A failed proactive pass rests longer after each failure, so an outage
  of a night parks no reminder.

## Tracing

- How a pass is traced, its root, its stages and spawned work, is owned by
  [obs](../obs/README.md).
- Every instrument keeps three outcomes apart: found, nothing found,
  unavailable.
