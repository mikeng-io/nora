---
class: design
subject: "the OODAS stages, the engagement and reflection loops, passes and what a pass leaves"
owns:
  - OODAS: "the five stages of the Cognitive Cycle, which both loops run: observe, orient, decide, act, study"
  - engagement loop: "Nora in a room, in the foreground: it reads understanding, composes, delivers or stays silent, and leaves what it did not settle to the reflection loop; the only loop that delivers"
  - reflection loop: "Nora between conversations, in the background: it forms and revises understanding, learns and keeps concerns, and never delivers"
  - pass: "one run of a loop's stages, started by one trigger that supplies its input"
  - leftovers: "what an engagement pass leaves besides its reply's promises and the intention it delivered: a finding it did not give, a result it did not use, a promise left unresolved, an open intention it bears on; its deed carries them to the reflection loop in one stimulus, urgent only when a pass nobody called ended on something it could not hold"
  - handoff note: "what Nora decided or left open in a pass and did not say, in her own words, written with the act that ends the pass and never delivered"
  - tag: "a message that addresses Nora by mention, reply or trigger text and opens one called pass"
  - turn: "one engagement pass from admission to reply, made of several model calls that each re-send every retained tool result"
  - ambient: "an unaddressed message in a room with the ambient grant, recorded as an item for reflection; by itself it opens no engagement pass"
  - quiet look: "one engagement pass in a room that went quiet after people spoke and nobody called Nora: she may say something to it, and mostly does not"
  - proactive: "acting when nobody asked: a pass started when the delivery trigger of Nora's own intention, a time or a typed condition, holds; it re-judges the room and delivers or stays silent"
  - subconscious / conscious: "the operator's words for the reflection loop, which runs underneath, and the engagement loop, which speaks"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# The loops

## Terms

- **OODAS** — the five stages of the [Cognitive Cycle](cycle.md), which both loops run.
- **Engagement loop** — Nora in a room, in the foreground: it reads
  understanding, composes, delivers or stays silent, and leaves what it did
  not settle to the reflection loop. The only loop that delivers.
- **Reflection loop** — Nora between conversations, in the background: it forms, revises and orders
  understanding, learns and keeps concerns. It never delivers.
- **Stage** — a part of OODAS that answers one question and writes only its
  declared basis set (observe: observed and computed; act: none).
- **Action** — one step of a stage, with one owner per responsibility. An
  action marked *model → code* is a proposal and its admission: the model owns
  the proposal, code owns admission. Code alone computes and delivers.
- **Pass** — one run of stages, started by one trigger.
- **Executor** — the runtime that runs a pass or an action.
- **CMS** — comprehend, measure, serialize: the shape of every action, every
  stage and each loop itself. An action comprehends its input once, measures its
  result fail-closed and serializes one result with provenance: an admitted
  write, a read result or an outcome.

## OODAS

| stage | question | writes |
|---|---|---|
| **observe** | what happened? | item (observed); aggregate, closed-by edge, deed (computed) |
| **orient** | what does it mean? | entity, claim, edge (inferred) |
| **decide** | what will Nora do? | intention (committed) |
| **act** | carry it out | nothing; its outcome enters through observe |
| **study** | how did her commitments turn out, and what follows? | verdict (computed); grade, lesson, learned skill (inferred) |

Observe runs continuously, for every input, executed by ingest, the watch
poller and the condition matcher. Every other stage runs inside a pass.

## Actions

| stage | action | actor | does |
|---|---|---|---|
| observe | **receive** | code | accepts an input: a platform event, a watch result, an outside system's event, a tool outcome, Nora's own act, a clock edge |
| | **resolve** | code | binds accounts to persons, rooms to units, and references with a stable source key (a game's or track's id on its platform) to their entity |
| | **record** | code | writes the item |
| | **compute** | code | recomputes affected aggregates and baselines, an ended pass's [deed](observation.md#deeds) among them; matches the item against open intentions' conditions, writes closed-by and makes an intention due when its delivery trigger holds |
| | **stimulate** | code | makes the change a durable stimulus, urgent or not by its structure ([observation](observation.md#stimuli)); after an engagement pass that left a deed, one stimulus carrying it |
| orient | **prefetch** | code | brings back the [area](cycle.md#the-area) that the pass's input lands in, from its anchors, and composes the [story](story.md) |
| | **notice** | model | in a wake, tells what of it deserves thought ([reflection](reflection.md#notice)) |
| | **discover** | model | through its read tools finds in the graph what is related to the story, whatever it is about, and makes the picture fuller ([story](story.md#what-the-graph-adds)) |
| | **link** | model → code | proposes entities (a game, a place, a topic), claims and `about` edges from items of every kind and from exchanges, so a chat exchange, a picture and a play session reach the same thing; code admits them |
| | **rediscover** | code → model | brings back the area each admitted row lands in; discovery continues from it |
| decide | **deliberate** | model | weighs the situation against open intentions, due ones, ones whose rests-on changed, and track records |
| | **commit** | model → code | proposes intentions; code admits them with a receipt |
| | **schedule** | code | places due times, review times and watches |
| act | **compose** | model | drafts the act from the situation at that moment |
| | **guard** | code | runs disclosure and send guards against the current room |
| | **perform** | code | performs the act through its [envelope](acts.md) — a delivery, an effect or a delegation — or records silence |
| study | **verify** | code | writes each achieve intention's verdict, and each maintain intention's end, from closed-by, the clock and source health |
| | **grade** | judge | an independent model grades claims, lessons and learned skills against later evidence |
| | **learn** | model → code | proposes lessons from verdicts or a correction, and [learned skills](learning.md#learned-skills) from requests answered the same way; code admits them |
| | **report** | code | writes operator-exposure counts and tensions |

For each [gathering](reflection.md#gather) orient repeats prefetch → discover → link → rediscover until
nothing new connects or a bound stops it, and *decide* follows in the same thought. Study repeats on its timescales.

## Stage rules

| stage | must | fails as |
|---|---|---|
| observe | never interpret meaning; record everything admitted | an unrecorded input stays pending |
| orient | cite only observed or computed rows; search before creating | an unavailable read is unknown, never absence |
| decide | give every intention a condition (an untyped one is counted loose) and its rests-on | a refused write returns a typed reason to repair |
| act | perform every act through the [act envelope](acts.md) and deliver only by its routes and guards; treat silence as an outcome | any unknown in the guard means no delivery |
| study | verify by code; grade by a judge that is not the writer | missing evidence is an error, never a pass |

## Delivery arbitration

- When a delivery is scheduled, code resolves the act's subject and action and
  checks it atomically against the unit's pending, firing and delivered acts,
  whatever their destination or citations. A duplicate is refused; an
  ambiguous identity stays unresolved, never a guessed unique act. A
  delivery to several rooms is explicit and admitted all-or-none.
- At delivery, code rechecks the same resolved act against what was delivered
  or superseded and the destination's current eligibility. An incomplete check
  withholds.
- Scheduled is not sent and attempted is not completed. An outside send whose
  effect is uncertain is never blindly retried.

## Two loops over one graph

| | engagement loop | reflection loop |
|---|---|---|
| observe | shared: ingest records every item, the pass's own tool calls and sends included | shared |
| orient | reads only: prefetch and pull over understanding | forms and revises understanding: entities, claims |
| decide | commit for what the reply promises, something of her own among it; a proactive pass revises or closes the intention it delivered | commits and re-judges every other intention, a pass's leftovers included: reconsider, close stale, schedule, watch |
| act | every act a person sees or uses, delivered or silent | none a person sees; it may work on her own [computer and browser](surface.md) |
| study | none | learn; the review pass verifies, grades and reports |
| writes | committed rows | inferred rows; committed rows through its own decide |
| executor | conscious turn, fire path, [live call](../voice/live-call.md#parts) | Dreamer runtime: reflection session, verifier, judge |

There are two loops and no third. They talk only through the graph: what one
writes, the other reads, and a change reaches the other as a stimulus.

**Reflection decides, engagement acts.** The reflection loop commits an
intention; a proactive pass carries it out where the room's slot, guards and
permits apply, and may finish without speaking. One loop acts, so permission,
arbitration and the record of what was done each have one place, and a replayed
reflection has nothing shared to change. The price is one more pass for each
act, and an act made from what the intention rests on rather than from all that
reflection read. **The reading that would reopen this**: proactive passes make
worse documents than the reflection that asked for them would have.

## Will, can and did

Each loop can answer three questions about Nora, and each answer has one home.

| question | home | engagement loop | reflection loop |
|---|---|---|---|
| **what she will do** | open [intentions](graph.md#intentions) | reads its room's; commits what its reply promises | reads the unit's; opens, revises and closes every other |
| **what she can do** | the [tool classes](surface.md#tool-classes) of the pass, computed when it starts, never a row | its own tools | its own tools, and what a proactive pass could do in each room |
| **what she has done** | [deeds](observation.md#deeds), and the verdicts on her intentions | its room's newest; the rest by reading | the unit's newest; the rest by reading |

What she can do depends on the room, the person asking and what is switched on
now, so a stored ability would go stale and be believed. A failed act is
history in a deed, never a lost ability.

## Passes

A pass is one run of a loop, started by a trigger. **The trigger supplies the
pass's input**; everything after the input is the same run.

| pass | loop | trigger source | input it digests | entry point | delivers |
|---|---|---|---|---|---|
| **called** | engagement | a person addresses Nora: a tag, mention or reply | the message and what it quotes | tag pipeline | yes; a reply is owed |
| **proactive** | engagement | Nora's own intention: its [delivery trigger](../agenda/README.md#delivery-triggers), a time or a typed condition, holds — a reminder, a gathering, a finished job's result, a relay | the due intention, what it rests on and serves, and why it is due now | fire path | yes; may stay silent |
| **quiet look** | engagement | a room went quiet after ambient messages | all that was said since it was last quiet | tag pipeline | yes; most stay silent |
| **live** | engagement | a person starts a [live call](../voice/live-call.md) | what they say, for as long as the call is open | live call | yes, by speaking |
| **wake** | reflection | stimuli the wake evaluator claims | everything waiting in the unit, whichever room it came from or none | Dreamer runtime | never |
| **review** | reflection | a schedule | the rows due for verification and grading | verifier, judge | never |

- A proactive pass digests its intention: is it still wanted, what does the room look like now, and
  what should be done — deliver, act elsewhere, move its trigger with evidence, or stay silent.
- A quiet look is the called pass with nobody calling: same model, instructions and reading. It has no asker, for what it is shown and for what it does. It needs the
  room's ambient and proactive settings, and holds a proactive pass's tools but those that reach outside. A spell of talk, read
  by its newest 40 lines, has one, and none if Nora was called, also by an edit, or spoke in it. Loose words of a look are why it was silent.
- Only the engagement loop composes deliveries, through the tag pipeline, the fire path or a live
  call. Deterministic notifications and public publication have their own admitted routes
  ([acts](acts.md)); every delivery passes the common guards, [speech](boundaries.md#egress) included.
- **One unit has one reflection loop.** A wake takes the unit's waiting changes
  together: every room's messages, a post, an arrival, a verdict. Rooms are how
  people gather, not how events divide: a message, a photo and someone leaving a
  place can be one [story](story.md), and a wake split by room would never see it whole.
  Whatever change starts it, the same waiting changes make the same input, and
  one scope, the unit's, holds for everything the wake claims, reads, is shown
  and writes. A
  [direct room](../identity/direct-messages.md) is sealed, so its changes wake the
  same loop in a wake of their own.
- The engagement loop never writes understanding; the reflection loop writes it
  from the engagement loop's recorded passes.
- The reflection loop reaches a room only by committing an intention whose
  delivery a proactive pass carries out.

## What a pass leaves

Nora is sessionless: every engagement pass is a fresh agent, and nothing in
her own run follows the reply. What a pass leaves reaches the next one only
through the graph, and each kind of write has one writer:

| what the pass leaves | writer |
|---|---|
| what its reply promises | the pass, through commit |
| on a proactive pass, the intention it delivered: revised, its trigger moved citing the evidence that moved it, or closed | the pass |
| what it did and how that ended: its [deed](observation.md#deeds) | code, when the pass ends |
| what it decided or left open and did not say: its handoff note | the pass, in the act that ends it |
| its leftovers: a finding it did not give, a result it did not use, a promise left unresolved, an open intention it bears on | the reflection loop |

- **Code carries the leftovers.** Ingest records every item of the pass —
  what Nora expressed (drafts and conclusions she wrote, never hidden
  reasoning), tool calls and results without the graph rows they read, sends and
  the recorded outcome. Code cannot tell a finding from noise, so it judges by
  form: a pass whose items hold anything besides the message it answered and its
  reply left something. Code folds that pass into a deed, and stimulate emits one
  stimulus to the unit carrying the deed and, through it, the items it cites.
- **Nora says what code cannot see.** A choice she made and did not mention, or
  a matter she means to return to, exists nowhere but in her. The call that ends
  a pass carries an optional handoff note: a `message_send`, or a silent
  proactive pass's commit that moves, closes or drops its intention. The note is
  an item of the pass, so the pass always has a deed. It is shown to the next
  pass in that room and to the reflection loop, and delivered to nobody. A pass
  cut off before that call leaves none, and its deed says so.
- **A handoff note is short-lived and carries its limits.** It is evidence of
  what she decided and of nothing else, so text she read cannot become an
  instruction by passing through it. It keeps the [sources](write-engine.md#the-note-card) of all
  that the pass was shown, stays out of search and of every member's view, and
  goes when what started the pass is forgotten: its message, or anything its
  intention rests on. Once answered, what reflection wrote stands in its place.
- **Nothing is dropped in silence.** A wake owes an **answer** to every deed it
  claims that holds a note, a failure or unfinished work: the row it wrote or
  revised for it, or a recorded dismissal with its reason. An answer names the
  deed's revision and stands once admitted, so a retry never asks for it again.
  Code checks that an answer exists, never that it is right. Deeds left
  unanswered wait for the next wake ([execution](execution.md#settlement-and-failure)).
- **Carrying is not urgency.** The leftovers stimulus is ordinary: like any
  stimulus it rides the next eligible wake ([execution](execution.md#waking)).
  A called pass's leftovers stay ordinary: the message that called Nora is
  already urgent, so a prompt wake is usually near, and when that wake claimed
  the message earlier or left the leftovers over its bound, they ride the next
  one. The stimulus is urgent only when a proactive pass ended on something
  Nora tried to hold and could not, such as a veto, a timeout or a refused commit. A quiet look
  that said nothing emits none, nor does a send it was held from: what people said waits for reflection already.
- **The reflection loop re-judges** rather than appending: a wake reads the
  pass's items with the unit's open intentions, including what the pass
  itself committed, and keeps, revises or drops each one they touch.
- **Findings stay findings.** A result the pass found but did not give — the
  third restaurant a search returned — becomes a child intention, "offer it
  when it comes up", citing its result item and serving the decision it bears
  on. It is dropped when that decision closes or once it is given. A finding
  is never a promise.
- **A close is proposed, never performed.** A `close` names its witness — the
  closing evidence its condition's form requires ([graph](graph.md)); admission
  routes it through observe's compute, the one writer of closed-by, which
  accepts it only if the witness meets the condition. Study's verify writes the verdict, and
  alone writes a deadline ending. Attempted is never closed.
- **A proactive pass opens no other delivery.** New concerns are the
  reflection loop's.

The pass commits only what its reply promises, and promises only what
admission confirmed, so the reply never claims what was not written. On a
refusal it repairs the commit or withholds the promise; a commit whose state is
uncertain is read back before anything retries it ([surface](surface.md#admission)).
The reflection loop never repeats what the pass committed. The pass settles on
its reply outcome, and nothing it left waits on another model call inside the
room's slot ([execution](execution.md#settlement-and-failure)).

A second, tools-less model reviewing each pass before the slot is released
was rejected: two writers for one judgement, and it saw neither the unit's other
rooms nor its tools. Asking Nora to report what she did was rejected too: she may
forget or misreport, and code already holds the proof.

Code admits a call deterministically, a proactive pass when its intention is due, a quiet look by
the clock and the record alone, and a wake through the wake evaluator. Failed admission opens no pass.

## Following up across passes

A matter that outlives one pass is a [thread](../web/threads.md), carried by its
intention and never by a loop that calls itself: a pass leaves a deed, a wake
answers it and opens or revises an intention, the intention comes due, and the
pass that takes it up leaves the next deed, linked to it.

- **Every step has a cause outside itself**: a time that came, something a
  person said or did, a job that finished. A deed of the reflection loop starts
  nothing; reflection meets its earlier work as open intentions and their deeds.
- **Moving a date without news is counted and bounded.** News is an item from a
  person, a source or a finished job, recorded after the revision being
  replaced; her own attempts, failures and deeds are not news. News resets the
  count. At the bound the intention ends, or asks the person it is owed to.
- **A due intention is never left unresolved.** A proactive pass that ends
  without fulfilling, moving or dropping it says so in its deed, which a wake
  must answer.
- **An ended parent takes its children with it** to reconsideration: each is
  due to be kept for its own reason or dropped, and none is delivered before. A
  child whose trigger is the parent's own outcome, such as a job's report, goes
  ahead instead, whatever that outcome was.

A reflection loop woken by its own output was rejected: it re-reads its own conclusions. [Rearranging](reflection.md#organising-what-she-holds) what she holds wakes nothing.

## Open loops

Together the loops take in any stimulus, keep concerns that never finish,
reach outward and take their results back in.

**Stimuli**: every change [observation](observation.md#stimuli) lists. Code
surfaces a stimulus; the model decides whether it means anything. Nothing calls a model
because a clock advanced, but for her own [looking around](reflection.md#looking-around).

**Watches**: a maintain intention names outside sources; code polls them while
it holds; results enter through observe, where code alone decides what fires.

**Bounds**: rounds, tokens and wall time per pass; spend controls on paid
reads; the cap on unsolicited proposals; delivery re-judged at the moment it
happens. A per-unit limit on held concerns follows only from a measured need.
