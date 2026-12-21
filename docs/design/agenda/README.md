---
class: design
subject: "the agenda: schedules, delivery triggers, watches, due deliveries and the kinds a due delivery becomes"
owns:
  - agenda
  - delivery kind
  - due delivery
  - reminder: "the scheduled delivery of an intention to its person or room, put to Nora as a request when it comes due and never a stored message replayed"
  - heartbeat: "the driver that takes each due delivery on a tick and hands it to the fire path; it knows time passed and nothing about why it matters"
  - delivery claim: "the exclusive move of a due delivery from scheduled to claimed, a compare-and-set inside the statement, so two processes never fire one delivery"
  - at-most-once: "a delivery fires once ever: one left claimed by a dead process resolves to failed and is never re-queued, so a lost delivery is visible and a doubled one never happens"
  - delivery trigger: "what makes a chosen-moment delivery due: a time, or a typed condition that code finds holding, with no model deciding that it fired"
  - watch: "an outside source read on a cadence on behalf of an open intention, recording what changed as items a trigger can match"
area: agenda
links:
  - {to: docs/design/cognition/loop.md, rel: uses}
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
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
| **watch** | an outside source read on behalf of an open intention while it is open ([watches](#watches)) |

A reminder is the scheduled delivery of an intention ([graph](../cognition/graph.md)),
not a second store of things to remember. The agenda owns nothing the graph holds:
the intention, its condition and its outcome live in the graph, and an intention has
at most one scheduled delivery at a time.

Due, claimed, started and completed are separate facts, recurrence is computed in its
requested zone, and a restart reads overdue work under ordinary admission, as
[execution](../cognition/execution.md#time) states. The agenda adds one rule: a
claim is exclusive and at-most-once, so two processes never fire one delivery.

## Delivery triggers

A delivery trigger is **source → match → fire**, and only code takes part in it.
The model sets it when it opens or revises the intention; code decides when it
holds; the proactive pass it starts decides only what to say, or to stay silent.
"Tell me when Ana gets home" and "tell me when this game is discounted" are one
machine with different sources.

| part | is |
|---|---|
| **source** | how a change reaches Nora, always as items through [intake](../cognition/observation.md#sources): what is already observed (messages, presence events, a member's recorded posts, activity), what a [watch](#watches) reads, or what an outside system pushes, such as a webhook, to [Nora's API](../api/contracts.md#telling-nora-something) through a [service](../api/callers.md) registered for that source |
| **match** | a typed [condition](../cognition/graph.md#intentions), most often an event match: an item family, the entity it is about and field comparisons, evaluated by the condition matcher on every observe tick |
| **fire** | the matching item makes the intention due; the agenda claims it once and hands it to the fire path |

- **A trigger never reads a source itself.** It matches what is recorded: items for
  an event match, an aggregate for a state reached, the clock for a time. A new
  source is a new intake adapter or watch kind, never a new trigger form.
- **An event match fires on changes, not on states.** Only items recorded after
  the intention opened match; a state already true is answered when asked.
- **Each matching item fires once per intention**, recorded as that delivery's
  occurrence. A one-shot intention is done when delivered; a repeating one fires
  on every match until its drop-when.
- **An unhealthy source fires nothing:** the trigger is unknown, never false.
- **A trigger matches only what its delivery room may show, at the time it
  matches.** Admission refuses a trigger whose items could never be shown where
  it would deliver, such as a presence event in a room without location, and the
  matcher passes over an item that room may not show now, such as one recorded
  in a direct room or a location row after location was turned off.

## Watches

A watch calls one **read-only tool**, Nora's own or an MCP server's, with arguments
fixed when it is set, while its intention is open, achieve or maintain. A source
that can push reaches Nora as a webhook instead; neither needs code for one site.

- **A watch calls its tool as a live call would**, through the same path and
  guards, at the tool's cadence, under its spend controls and the
  [outside-query rule](../cognition/boundaries.md#egress).
- **A watch records what changed, as typed records**: the structured result's
  entries, such as posts with their ids, or its fields, such as a price, new or
  changed since the last call, so a trigger compares fields, never words. The
  first call only sets the baseline. A failed or unavailable call is an
  unhealthy source.
- **Nothing is watched twice:** what Nora already records, such as a member's
  posts, is matched where it is recorded.
- **Judgement is not a trigger.** When noticing the moment needs meaning, not a
  field, the intention gets a time trigger and its proactive pass looks and judges.
- **Setting a watch grants its reads.** The pass that sets a watch grants standing
  authority to read that one reference until the intention ends, only what a live
  read in its delivery room could read, under current access, budgets and egress
  rules. Admission refuses a watch such a live read could not make.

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
  send path beside it.
- **Kinds are dispatched by lookup.** An unregistered kind on a due delivery, or a
  payload missing what its kind requires, is a wiring fault. The delivery resolves
  to failed, is never left claimed, delivers nothing and counts as failed. It is never
  rendered as a malformed sentence.
- **Deliveries batch by kind.** Due deliveries for one person in one room on one tick
  fire as one turn only when they share a kind, so one kind's payload is never
  rendered through another's framing. Two kinds due together are two turns.
- **The payload is flat and closed.** A kind that needs structure is its own
  decision, not an automatic widening.

## A gathering

An event is an item once it happens. Before it, the plan is a claim and Nora's own
part is an intention ([graph](../cognition/graph.md)); its notification is that
intention's scheduled delivery, of kind gathering.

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
- A watch calls only a read-only tool, as a live call would, and stops when its intention ends.
