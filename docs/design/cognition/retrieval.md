---
class: design
subject: "one read semantics for prefetch and read tools"
owns: []
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Retrieval

Retrieval is the one read semantics behind prefetch and every read tool: scope
first, resolve what is asked once, find seeds, walk edges, load current rows.
A read starts at its anchors and grows outward; it never starts from
everything it may see.

## Steps

| step | actor | does |
|---|---|---|
| **scope** | code | fixes, once for the read's snapshot, the unit, room, persons, exclusions and exposure the read may see, as conditions every later step applies; it enumerates no rows |
| **resolve** | model | turns "that image", "we", "back then" into a reference with handles, time constraints and what stays ambiguous |
| **seed** | code | resolves the read's anchors and exact references by key, then searches text and vectors through the search index; each hit is resolved along its revision chain to its current revision, inside the scope |
| **walk** | code | follows edges from the seeds by endpoint and type, checking each edge and endpoint against the scope, bounded in depth, fan-out, rows and time |
| **load** | code | reads each selected row's content and evidence handles from its table |
| **return** | code | a subgraph: rows with kind, identity, time, lifecycle state, basis and evidence handles |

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

A read's work is bounded by its anchors and its ceilings (anchors, candidates
examined, revision hops, frontier edges, evidence rows, returned rows and
time), never by the size of the unit, the depth of its history, the number of
revisions or sources unrelated to the anchors.

- Every step enters through an indexed path ([storage](storage.md#access)).
- **Generate, confirm, admit.** A step generates candidates through its path,
  narrowed by the planes that path carries; it confirms full scope on each
  candidate (lineage, exclusions, social opt-outs, forget requests and hides)
  before the candidate is admitted to a ranked slot, the frontier or a load.
  A search score orders candidates; it is not admission. A set of everything
  visible is never built first.
- Every step runs under its own work bound. Candidates left unexamined when a
  bound is reached make the read partial, never a silent omission and never a
  scan of the unit.
- **Past time** keeps its domains apart:
  - a restored cut is materialised beforehand as a declared job, then read by
    these same steps under its own clock;
  - a replay reads the live store behind an event-time ceiling that hides
    later rows as not yet existing, without marking the read partial, and
    never revives a row hidden or forgotten since; required evidence that is
    missing makes it unavailable;
  - a read as of a system time opens the versions held then through recorded
    history, and returns unavailable where a version or its index is missing.

  Every past-time read, a restored cut included, applies the forget requests
  and hides in force today.

**Why**: a pass has a fixed time bound. A read that grows with history misses
that bound as the graph grows, and Nora then answers without her memory.
Rejected: a visible set cached per pass, which still costs the whole history
once and goes stale across audiences and forget requests; and a second
maintained graph table, which is a second truth to keep in step. One snapshot
of policy and authority may be reused within a read; rows never are.

**The reading that would reopen this**: an interactive read whose correctness
needs an unbounded slice of unit history that no indexed path or maintained
aggregate can answer within a pass's bound.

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
- Hitting a bound returns partial; a failed read returns unavailable, never
  nothing found.
- A read marks rows the pass was already shown and states how many were new;
  repeats are metadata, never a status.
- A returned row explains itself: when it occurred and was asserted, who it
  concerns and how (author, depicted, participant), its basis, and what would
  close or end it.
