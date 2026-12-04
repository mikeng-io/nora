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
| **scope** | code | fixes the unit, room, persons, exclusions and exposure the read may see, as conditions every later step applies; it enumerates no rows |
| **resolve** | model | turns "that image", "we", "back then" into a reference with handles, time constraints and what stays ambiguous |
| **seed** | code | exact references by key first, then keyword and vector search through the search index, each inside the scope |
| **walk** | code | follows edges from the seeds by endpoint and type, checking each edge and endpoint against the scope, bounded in depth, fan-out, rows and time |
| **load** | code | reads each selected row's current revision and content from its table |
| **return** | code | a subgraph: rows with kind, identity, time, lifecycle state, basis and evidence handles |

Prefetch is retrieval with code-chosen anchors; a read tool is retrieval with
model-chosen anchors. Both return the same shape.

## Prefetch anchors

| pass | anchors |
|---|---|
| called | the addressing item, its room, its people |
| ambient | the room's recent window and its people |
| proactive | the due intention, what it rests on and serves, its room and people |
| wake | the claimed stimuli's items, rooms, people and the intentions they touch |
| debrief | the pass's own items, its room, and the open intentions for the room and unit |
| review | the intentions closing or past due, and the claims and lessons due for grading |

## Cost

A read costs what its anchors reach: the candidates its seeds find, the edges
its walk crosses and the rows it loads. Rows it never reaches cost nothing, so
neither a unit's history nor a source unrelated to the anchors slows a pass.

- Scope is checked on each candidate before it ranks, fills a slot, joins the
  frontier or loads; a set of everything visible is never built first.
- A read at a past instant (a replay, a restore) runs the same steps over the
  versions held at that instant, reached by key and time like the present.
- Work that must cover a whole range (a replay census, a backfill, a rebuild,
  an export) is a declared job outside any pass, paged and measured as one.

**Why**: a pass has a fixed time bound. A read that grows with history misses
that bound as the graph grows, and Nora then answers without her memory.
Rejected: a visible set cached per pass, which still costs the whole history
once and goes stale across audiences and forget requests; and a second
maintained read table, which is a second truth to keep in step.

**The reading that would reopen this**: a read whose candidates cannot be
found by key, edge or the search index without visiting its whole scope.

## Rules

- A boundary is applied before the search; filtering after a global search is
  not a boundary.
- A search score orders candidates. It is not the probability that something
  is true, and never outranks a row's current revision.
- A claim is returned with any items about the same subject recorded after it
  was asserted, so a fresh direct statement beats stale understanding before
  reflection has revised it.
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
