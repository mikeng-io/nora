---
class: design
subject: "per-kind tables with shared planes and one edge table, as the truth"
owns: []
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Storage

## The graph is the truth

The tables are the graph. Nothing is projected from another store, and no
store outside the graph holds cognition state. A search index is derived and
rebuildable; it is never the truth.

## Tables

| holds | tables | lifecycle code enforces |
|---|---|---|
| items | one table per source shape (messages, media, presence events, fetched pages, watch results, acts, tool outcomes); raw fixes and [coverage evidence](observation.md#source-coverage) stay with their sources | append-only |
| aggregates | one table per aggregate family | recomputable: dropping and rebuilding gives the same rows |
| entities | one table | admitted, merged, retired |
| claims | one table | revisions append; a stale base is refused |
| intentions | one table | revisions append; ended with its outcome, and with a closed-by edge to its witness wherever its condition has one (a deadline ending has none: verify records the clock instant) |
| registry | one row per graph row: its id, kind, table and unit | written with the row |
| edges | **one table for every edge between any two rows**, citations included | revisions append |

Every table carries the planes under the same names and meanings: identity,
basis, scope, provenance, time, revision, lifecycle. A column specific to a
kind exists only for that kind's lifecycle, such as an intention's conditions
or its verdict. Basis and scope are columns, never implied by which table a row
is in.

**Integrity.**

- **Database-enforced:** every edge references both endpoints by id and unit
  through the registry, so the database refuses an edge to an id that was never
  registered and an edge across units.
- **Written together:** a registry row and its kind row are created, and later
  tombstoned, in one transaction. No graph row is physically removed while
  anything points at it.
- **Admission-enforced:** edge types, legal endpoint kinds, and that each
  registry row's kind row exists; concurrent revision is refused by base.

## Retention and forgetting

- **What was said is kept**, because every belief rests on it and its story is told from it. An
  instance may set a horizon for an item source. Past it the item's content
  is deleted and its row becomes a **tombstone**: id, kind, unit, time and a
  content hash. Edges keep pointing at the tombstone, so a citation becomes a
  deleted-source citation and a closed-by edge still proves the intention was closed.
- An aggregate rebuilt across expired input records that span as **expired
  coverage**, never as observed absence; a condition over it evaluates
  unknown.
- A forget request from a person hides at once what it names from rendering and
  retrieval, in every later read, a restore or replay of an earlier moment
  included; physical deletion follows the request's own terms, or the source's
  horizon where one is set.
  What a forget names includes every revision of a named claim.
- Aggregates rebuild from what remains, at their watermark.
  A summary built before a forget that could have fed it is unavailable until
  rebuilt and stays unavailable in a restore.
- Working state ends by its own conditions: an intention's drop-when, deadline
  or review time, never by silent expiry.

## Access

- Reads reach rows by five indexed paths:
  - the registry by id, which names the row's kind and table;
  - the edge table by endpoint, type and time;
  - the search index by text and vector, carrying the unit and the scope,
    lifecycle and time planes that narrow its candidates; it holds the rows a
    read answers from ([retrieval](retrieval.md#what-the-index-holds)),
    media embedded from their bytes;
  - keyed lookups and ranges on a kind's or a source's table, such as
    admitted entity pointers, a room's open and newest settled intentions, the
    reviews now due, earlier verdicts of the same class, a revision's successor, a subject's
    or room's items over a time range, or the inputs no replay receipt covers
    yet;
  - recorded history by unit, row identity and the system time each version
    was held, for a read as of a past moment or over a system-time range.
- A table's planes are read as its own columns; a row's content is read only
  once it is selected. The search index is derived; the canonical tables stay
  the truth for full scope checks and content.
- Every read of registered graph state goes through the
  [query engine](query-engine.md). Code's
  operational and evidence reads (compute, condition matching, waking and
  schedule admission, verify, grade admission, delivery arbitration) open the
  rows they name and the bounded ranges they need. A source checks
  [coverage](observation.md#source-coverage) under the same scope and time
  bounds. These reads never assemble a subgraph.
- Work over a whole range (backfill, rebuild, restore, retention, export,
  replay coverage) is a declared job outside any pass, paged and measured as
  one; no pass invokes it.
- Only code writes, through [one store part](write-engine.md#the-store-part). Model proposals reach it only through admission.

## Why this shape

- **Per-kind tables, not one generic node table**: each kind's lifecycle stays
  a database constraint (append-only items, a verdict from a fixed set, an
  intention that must have a condition) instead of a JSON shape code has to
  check, and the hot message table keeps its own indexes and write path.
- **One edge table**: a walk crosses kinds without joining per pair of kinds,
  and every edge carries its basis and provenance in one place.
- **Not a projection over existing stores**: a projection keeps two truths;
  the graph exists to remove them.

**The reading that would reopen this**: a kind needs a lifecycle its table
cannot express without per-row JSON; that points at the kinds, not the storage.
