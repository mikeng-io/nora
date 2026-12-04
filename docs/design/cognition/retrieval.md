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
| **seed** | code | exact references by key first, then keyword and vector search through the search index, each hit resolved along its revision chain to its current revision, inside the scope |
| **walk** | code | follows edges from the seeds by endpoint and type, checking each edge and endpoint against the scope, bounded in depth, fan-out, rows and time |
| **load** | code | reads each selected row's content and evidence handles from its table |
| **return** | code | a subgraph: rows with kind, identity, time, lifecycle state, basis and evidence handles |

Prefetch is retrieval with code-chosen anchors; a read tool is retrieval with
model-chosen anchors. Both return the same shape.

## Prefetch anchors

A pass's anchors are the input its trigger supplied ([loop](loop.md#passes)),
plus that input's room, its people and the open intentions they touch. A
pass's bounds (depth, fan-out, rows and time) are ceilings, never targets:
a read may stop short of them, and an occasion may choose a narrower read or
none, falling back to its declared bounds when it does not choose.

## Cost

A read's work is bounded by its anchors and its ceilings, never by the size of
the unit, its history or sources unrelated to the anchors.

- Every step enters through an indexed path ([storage](storage.md#access)).
- Per-candidate rules (lineage, exclusions, social opt-outs, forget requests)
  are checked on each candidate the read touches, before it ranks, fills a
  slot, joins the frontier or loads. A set of everything visible is never
  built first.
- Every step, not only the walk, runs under its own work bound. Hitting any
  bound returns partial, never a silent omission and never a scan of the unit.
- A past-time read keeps two time domains apart. A replay or a restored cut
  runs these same steps over its state, bounded by its event-time ceiling. A
  direct read as of a system time opens the versions held then, by key and
  time, and returns unavailable where a version or its index is missing.
  Present-day forget requests and hides apply to every past-time read.

**Why**: a pass has a fixed time bound. A read that grows with history misses
that bound as the graph grows, and Nora then answers without her memory.
Rejected: a visible set cached per pass, which still costs the whole history
once and goes stale across audiences and forget requests; and a second
maintained graph table, which is a second truth to keep in step.

**The reading that would reopen this**: an interactive read whose correctness
needs an unbounded slice of unit history that no indexed path or maintained
aggregate can answer within a pass's bound.

## Rules

- A boundary is applied before the search; filtering after a global search is
  not a boundary. Text and vector search narrow by unit and the scope and time
  planes the search index carries before ranking; full scope is then confirmed
  on each candidate.
- A search score orders candidates. It is not the probability that something
  is true, and never outranks a row's current revision.
- A claim is returned with a bounded, time-ordered slice of the items about
  its subject recorded after it was asserted, inside the read's time window,
  so a fresh direct statement beats stale understanding before reflection has
  revised it. Newer items left outside that slice mark the read partial.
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
