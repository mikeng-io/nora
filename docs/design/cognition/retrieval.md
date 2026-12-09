---
class: design
subject: "one read semantics for prefetch and read tools"
owns: []
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Retrieval

Retrieval is the [query engine](query-engine.md)'s read behind prefetch and
every read tool: scope first, resolve what is asked once, find seeds, walk
edges, load current rows.
A read starts at its anchors and grows outward; it never starts from
everything it may see.

## Steps

| step | actor | does |
|---|---|---|
| **scope** | code | fixes, once for the read's snapshot, the unit, room, persons, exclusions and exposure the read may see, as conditions every later step applies; it enumerates no rows |
| **resolve** | model | turns "that image", "we", "back then" into a reference with handles, time constraints and what stays ambiguous |
| **seed** | code | resolves the read's anchors and exact references by key, then searches text and vectors through the search index, and scans the scope for the terms the read names as exact; conversation is indexed as [exchanges](observation.md#aggregates), not lone messages; each hit is resolved along its revision chain to its current revision, inside the scope |
| **walk** | code | follows edges from the seeds by endpoint and type, checking each edge and endpoint against the scope, bounded in depth, fan-out, rows and time |
| **load** | code | reads each selected row's content and evidence handles from its table |
| **return** | code | a subgraph, derived rows first, each row reduced to what its judgement turns on (below), with the read's coverage |

Prefetch is retrieval with code-chosen anchors; a read tool is retrieval with
model-chosen anchors. Both return the same shape.

## Prefetch anchors

Each occasion declares its anchors and bounds ([context](context.md)). The
anchors follow from the pass's input ([loop](loop.md#passes)):

- **called, ambient, proactive, wake**: the input, its room, its people, the
  open intentions they touch and the entities the presentations need; a wake
  on a verdict adds the earlier verdicts of the same class.
- **debrief**: the pass's items, its room and the open intentions for the room
  and unit ([loop](loop.md#the-debrief)).
- **review**: the rows due for verification or grading and a bounded window
  of later evidence about each.

Declared bounds are ceilings, never targets: a read may stop short of them.

## Cost

Retrieval runs on the engine's cost and past-time rules
([query engine](query-engine.md#cost)): its anchors, candidates, revision
hops, frontier edges, evidence rows, returned rows and time are its budget,
and a step that stops at a bound before it has seen every matching row makes
the read partial.

## Rules

- A boundary is applied before the search; filtering after a global search is
  not a boundary.
- A search score is not the probability that something is true, and never
  outranks a row's current revision.
- A claim is returned with the newest items about its subject recorded after
  it was asserted, inside the read's time window and bounded in total across
  the read, so a fresh direct statement beats stale understanding before
  reflection has revised it. Newer items left unexamined mark the read
  partial.
- Raw location fixes are never indexed; only computed episodes such as stays
  and trips are a read surface.
- Structural edges support evidence lookup; a person is never a fan-out to
  everything they wrote.
- Current content comes from the row's table, so stale index text cannot
  revive a retired claim.
- A failed read returns unavailable, never nothing found.
- A read marks rows the pass was already shown and states how many were new;
  repeats are metadata, never a status.
- **Derived before raw.** Claims, entities and aggregates come before the
  items they cite. When a read names a query or exact terms, a derived row
  answers only by matching them; being linked to a scoping anchor answers only
  a read that names nothing else, and a vector neighbour alone answers
  nothing. Items stand in only when no derived row answers, and the read says
  so. Rows containing an exact term are never suppressed: they are returned or
  counted after the derived rows. Newer items about a returned claim's subject
  still come with it (above).
- **A row carries what its judgement turns on, and nothing else:** its
  content, who it concerns and how (author, depicted, participant), when it
  happened as a calendar time, and one short handle that every graph read and
  write tool resolves inside the pass. An open intention also carries what
  would close or end it, and a situation claim its staleness. Basis,
  confidence, assertion time, state and edges appear only when they differ
  from an observed, live item's defaults: an inferred claim shows its
  reasoning and confidence, a retired row its state. A full row id or a store
  name is never shown.
- **Coverage is measured, not assumed.** A read that names exact terms scans
  its whole scope for them. It is complete when the scan finished within its
  budget and every row containing a term was returned or counted, so "nothing
  in scope says X" is a result the model can report. It is partial when the
  scan stopped at a bound or a matching row was dropped. Ranked text and
  vector candidates that fill the returned slots decide what is shown, never
  coverage. A read that names no exact terms claims no coverage: finding
  nothing close is not "nothing says X". The read states the window it
  searched.
- **A profile reads the claims about its entity**, never every item about it,
  so an entity with no claims has an empty, complete profile. Reading an
  entity's neighbourhood, such as the exchanges and play sessions about a
  game, walks its `about` edges under the read's bounds.
