---
class: design
subject: "the agenda: schedules, delivery triggers, watches, due deliveries and the kinds a due delivery becomes, and the event an intention is about"
owns:
  - agenda
  - delivery kind
  - due delivery
  - reminder: "the scheduled delivery of an intention to its person or room, put to Nora as a request when it comes due and never a stored message replayed"
  - heartbeat: "the driver that takes each due delivery on a tick and hands it to the fire path; it knows time passed and nothing about why it matters"
  - delivery claim: "the exclusive move of a due delivery from scheduled to claimed, a compare-and-set inside the statement, so two processes never fire one delivery"
  - at-most-once: "a delivery fires once ever: one left claimed by a dead process resolves to failed and is never re-queued, so a lost delivery is visible and a doubled one never happens"
  - delivery trigger: "what makes a chosen-moment delivery due: a time, or a typed condition that code finds holding, with no model deciding that it fired"
  - watch: "an outside source polled on behalf of a maintain intention while it holds, its results recorded as items"
  - event: "when and where what an intention is about takes place, as Nora was told it: part of the intention's own revision, and never a schedule or a condition"
area: agenda
links:
  - {to: docs/design/cognition/loop.md, rel: uses}
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
  - {to: docs/design/location/README.md, rel: uses}
---

# Agenda

The agenda is the part of Nora that knows **when**. It holds the schedules, the
delivery triggers that make an intention due and the watches that feed them, and
it hands each due delivery to the fire path. What the pass then does is the
[engagement loop's](../cognition/loop.md): a proactive pass digests the intention
and may deliver, act elsewhere, move its trigger or stay silent.

## What the agenda holds

| part | is |
|---|---|
| **schedule** | the times at which an intention is due: a moment, a recurrence, a review time |
| **delivery trigger** | a time, or a typed condition holding, that makes a chosen-moment delivery due ([delivery triggers](#delivery-triggers)) |
| **watch** | an outside source polled on behalf of a maintain intention while it holds ([watches](#watches)) |

A reminder is the scheduled delivery of an intention ([graph](../cognition/graph.md)),
not a second store of things to remember. The agenda owns nothing the graph holds:
the intention, its condition and its outcome live in the graph, and an intention has
at most one scheduled delivery at a time.

Due, claimed, started and completed are separate facts, recurrence is computed in its
requested zone, and a restart reads overdue work under ordinary admission, as
[execution](../cognition/execution.md#time) states. The agenda adds two rules:

- A claim is exclusive and at-most-once, so two processes never fire one delivery.
- A recurrence by the month or the year says its day, which in a shorter month is that
  month's last. A change keeps what it does not name, and the next date is the one
  already planned unless the person names another.

## Delivery triggers

A delivery trigger is **source → match → fire**, and only code takes part in it.
The model sets it when it opens or revises the intention; code decides when it
holds; the proactive pass it starts decides only what to say, or to stay silent.
"Tell me when Ana gets home" and "tell me when this game is discounted" are one
machine with different sources.

| part | is |
|---|---|
| **source** | how a change reaches Nora, always as items through [intake](../cognition/observation.md#sources): what is already observed (messages, presence events, a member's recorded posts, activity), what a [watch](#watches) reads, or what an outside system pushes, such as a webhook, to [Nora's API](../api/contracts.md#telling-nora-something) through a [service](../api/callers.md) registered for that source |
| **match** | a typed [condition](../cognition/graph.md#intentions), most often an item match: an item family, the entity it is about and field comparisons, evaluated by the condition matcher on every observe tick |
| **fire** | the matching item makes the intention due; the agenda claims it once and hands it to the fire path |

- **A trigger never reads a source itself.** It matches what is recorded: items for
  an item match, an aggregate for a state reached, the clock for a time. A new
  source is a new intake adapter or watch kind, never a new trigger form.
- **An item match fires on changes, not on states.** Only items recorded after
  the intention opened match; a state already true is answered when asked.
- **Each matching item fires once per intention**, recorded as that delivery's
  occurrence. A one-shot intention is done when delivered; a repeating one fires
  on every match until its drop-when.
- **An unhealthy source fires nothing:** the trigger is unknown, never false.
- **A trigger matches only what its delivery room may show, at the time it
  matches,** read through the graph's one audience read, as every pass reads.
  The writer of a trigger whose items could not be shown where
  it would deliver, such as a presence event in a room without location, is told so, and the
  matcher passes over an item that room may not show now, such as one recorded
  in a direct room or a location row after location was turned off.
- **A trigger only waits; it never fetches.** A source not yet recorded is
  intake's to add, as an adapter or a webhook, not the trigger's to read, and
  admission refuses a trigger on what nothing records any more: it could never fire.
- **An alert about a person is theirs to stop,** whoever asked for it. When the
  person whose acts it waits for asks Nora to stop, she drops the intention, citing
  them, and says so where they asked; it is never moved to a private message, and
  opens again only when they agree. This ends the alert, not what a member may ask.
- **Judgement is not a trigger.** When noticing the moment needs meaning, not a
  field, the intention gets a time trigger and its proactive pass looks and judges.

## Watches

A watch reads one **source reference**, such as a page address, on behalf of a
maintain intention while it holds, and stops when it ends. Its results are items
like any other, so a delivery trigger can match a watched page having changed.

- **A watch reads through an intake adapter** that can read one source reference
  on demand, under its spend controls and the
  [outside-query rule](../cognition/boundaries.md#egress), so a watch never opens
  a path the intake lacks. A failed read is an unhealthy source.

## Delivery kinds

A schedule answers *when*; a **delivery kind** answers *what happens*. A due
delivery is a row of the schedule with a kind and a small flat payload, and the kind
selects how the proactive pass is framed and how its words are rendered.

| kind | the due delivery is |
|---|---|
| reminder | an intention's own delivery to its person or room |
| gathering | an intention Nora holds for a planned event, such as telling the group it starts |
| job result | a finished delegated job's result to the room that asked |
| relay | a message another room asked her to pass on |

- **The schedule stays one machine.** Recurrence, claiming and at-most-once do not
  change when a kind is added; a kind is data on a due delivery, not a branch of the
  scheduler.
- **One path to speak.** Every kind reaches a room through the fire path and its
  guards. A new way for her to speak is a new kind through that path, never a new
  send path beside it. A group room says in its settings whether she may write first
  there; a [direct room](../identity/direct-messages.md#when-nora-writes-first) takes only what was asked for in it.
- **Kinds are dispatched by lookup.** An unregistered kind on a due delivery, or a
  payload missing what its kind requires, is a wiring fault. The delivery resolves
  to failed, is never left claimed, delivers nothing and counts as failed. It is never
  rendered as a malformed sentence.
- **Deliveries batch by kind.** Due deliveries for one person in one room on one tick
  fire as one turn only when they share a kind, so one kind's payload is never
  rendered through another's framing. Two kinds due together are two turns.
- **The payload is flat and closed.** A kind that needs structure is its own
  decision, not an automatic widening.

## An event

What an intention is about may take place somewhere, at some time: a dinner, a match, a
repair. Before it, the plan is a claim and Nora's own part is an intention
([graph](../cognition/graph.md)), which carries the **event**; once it happens it is an
item. An event says when it begins and perhaps when it ends, or only the day and perhaps
the part of it; and where: one place, or several while the choice is open.

- **What she was not told stays unknown.** A day gets no hour, a beginning no end and a
  dinner no place until someone says so. Code never reads any of it out of a sentence.
- **Before Nora has a part in it**, only the plan is there: [its own span](../cognition/claims.md#situations)
  says the day and [its label](../cognition/claims.md#the-label) the place. Once an intention that rests
  on the plan holds the event, the event is what is told, and the plan says what the event leaves open.
- **Nora writes it with the intention**, when she opens or revises it, and cites who told
  her. A revision that says nothing of the event keeps it. The earlier revision keeps what
  it said.
- **It belongs to the intention that stays open until its own ending**, never to a step that
  [serves](../cognition/graph.md#intentions) it: a reminder of the event is such a step, so that
  having sent it takes nothing out of what is coming. Code refuses an event on a step.
- **An intention holds one time.** One that recurs is coming once, and two intentions about one
  event move separately.
- **Who asked for it** is a person whose own message she cites. Code checks that they wrote
  it, and moving the event does not change who asked.
- **A place is what it was called.** When one saved place that the intention's room may be
  told of has that name ([place resolution](../location/README.md#place-resolution)), code
  keeps which it is beside the name. With none, or two alike, it keeps the name alone. So it
  does with a place of the location provider's that somebody
  [lives at](../location/README.md#place-resolution), and with every one of the provider's
  while it is not known who lives where. A place a person saved for the unit is linked by its
  name, whatever the name is, because they chose to show it to the unit.
- **It decides nothing.** An event makes nothing due and ends nothing: the trigger, the
  deadline and the conditions do. One that has passed is no longer coming, and its
  intention stays open until its own ending.
- **It is coming** until it ends, or until it begins when no end is known; a day, until
  that day is over where Nora lives.

## A gathering

A gathering is the notification of an event: the scheduled delivery of its intention, of
kind gathering.

- The delivery names the room's real platform, so it resolves a real adapter. There is
  no placeholder platform.
- The title is copied onto the delivery when it is scheduled, because the title does
  not change after creation. A kind whose payload can change would read it live
  instead, at the cost of a new dependency.
- Her wording is her own voice, with the requester's text kept as they wrote it and
  group text escaped; a bare timestamp is never dumped.

## Invariants

- A delivery is scheduled, then claimed, then settled, and each is recorded; a
  scheduled delivery is not a sent one.
- An agenda that cannot read its schedule is unavailable, never empty.
- A delivery trigger fires only on what is recorded, and only code decides that it fired.
- A watch reads only through an intake adapter, and stops when its intention ends.
