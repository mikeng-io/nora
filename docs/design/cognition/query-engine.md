---
class: design
subject: "the query engine every graph read goes through, and what every read may cost"
owns:
  - query engine: "the one component every graph read goes through; it applies authority, scope, forget requests, revisions, time and work bounds in one place"
  - read context: "what a read may see and on whose authority, the time it reads at and its work budget, minted by code and never widened by a consumer"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Query engine

Every read of the Cognitive Graph goes through one **query engine**: Nora's
passes and read tools, code's own operational and evidence reads, and services
outside the loops such as [Nora's API](../api/README.md) and the evals. No other
code reads a graph table. It is the graph's part of the [read path](../system/read-path.md): the
scope of a read context is the clearance its readers were given. [Retrieval](retrieval.md) is the engine's read for
prefetch and the graph read tools; the transcript tools read the message tables
through the engine without retrieval.

## Requests

A request names a **read context** and may compose more than one **read**.
A read is one engine session whose operations share one snapshot.

| part | holds |
|---|---|
| **read context** | the authority, the scope it allows, the time domain and the work budget |
| **operations** | open rows by id; follow edges by endpoint, type and time; search text and vectors; [walk](remembering.md#the-walk) from several points at once and lay side by side what it reached; look up keys and ranges, test existence and count or aggregate over an indexed range of a kind's, item source's or aggregate family's table; trace a row's revisions and merges; open history as of a system time or over a system-time range; page a declared job's range by cursor |
| **answer** | rows, a count or aggregate, an existence result or a page, with a status: ok (possibly empty, which a tool reports as nothing found), partial (naming the operation and bound that stopped it) or unavailable |

Each operation runs on its own indexed path ([storage](storage.md#access)).

## Authority

Code mints the read context from where the read comes from; a consumer never
chooses or widens its authority.

| authority | reads | for |
|---|---|---|
| **audience** | what one room may see | engagement passes and their read tools |
| **unit** | every room of one unit, except what is sealed in a direct room | the reflection loop: the wake, the review and their read tools |
| **subject** | what is held about one person, for that person, under the whole rule of [who may see a claim about them](claims.md#disputes-deletion-and-decay), its sources and counts included | a signed-in person, through [Nora's API](../api/README.md) |
| **member** | for one signed-in person, what [Clearance](../system/read-path.md#four-clearances) gives them for oneself: the rooms they may view, and their own direct rooms while they are allowed `direct`. This page is stricter in one thing: never another person's facts, traits or guesses | the same |
| **mechanical** | across the rooms of one unit | verify, condition matching, admission, delivery arbitration, waking and the clock |
| **operator** | what the operator may inspect | operator tooling and evals |

- Every context is inside one unit, the read boundary
  ([graph](graph.md)). Work that spans units opens one context per unit.
- The unit authority is not a room's view: nobody reads what reflection reads.
  What may reach a room is decided when a row is shown there, from the lineage
  it inherited ([boundaries](boundaries.md#scope)). It admits items and
  exchanges only from rooms known not to be direct; a room it cannot place is
  refused. A wake of a direct room's own changes, or a review of its own rows,
  reads that room as its holder would.
- **The member authority shows only what it can establish.** A limit it cannot
  decide leaves the row out; a verdict it cannot reach makes the read unavailable
  ([access](../identity/access.md#outcomes)). It shows a row only when each room
  the row rests on is recorded in full, platform and id, and known in the unit.
- Member never lets a row out of a direct room: what a direct room contributed
  reaches its holder alone, while they are allowed `direct`
  ([direct messages](../identity/direct-messages.md#ownership)), as it does under the
  audience authority. A row drawn from their direct rooms and from rooms
  they may view is shown to them alone.
- A row drawn from several rooms is shown to a member who may view every one of
  them: each part of its evidence was said to that member already
  ([boundaries](boundaries.md#scope)). That,
  and any other limit that needs a room's roster, is decided from a roster read
  without waiting on a writer ([cost](../api/conventions.md#what-a-request-may-cost)).
  A room with no recorded roster leaves the row out; a roster that is stale, partial
  or could not be read makes the read unavailable
  ([roster synchronisation](../identity/registration.md#roster-synchronisation),
  [answers](../api/conventions.md#answers)).
- A fact, trait or guess about a person other than the viewer never passes for a
  member, even when it is also about them; one about no person, any situation but one of the sort [mood](claims.md#situations) about somebody else, a
  [sighting](../media/recognition.md#in-the-graph) and a learned skill are judged by their
  evidence alone. A lesson is the operator's
  ([contracts](../api/contracts.md#reading)).
- Member passes only external and location rows. A [deed](observation.md#deeds)
  stays internal: its account, its sentence, outcome and time, is read apart under
  the same room limits, and the deed row never leaves the read. So does a learned
  skill, which keeps the exposure of the deeds it was learned from: its
  [account](../agent/skills.md#what-people-read-of-her) needs each of them, and any
  message that taught it, to be within those limits too.
- A member's **range** is one operation: the items, aggregates, claims and
  intentions of the rooms they may view and the roomless rows, newest first,
  within a window of time. It walks one ordered path per room and per source
  table, merged, and never sorts a room's history. Each candidate is confirmed
  under the member rule before it is admitted, so a row they may not see never
  takes a place on their page. The window has a maximum and each request a
  page, so the range never needs an unbounded slice of the unit's history
  ([cost](#cost)).
- The viewer is their identity and each retired id now an
  [alias](../identity/linking.md#after-a-link) of it.
- No authority receives content that a forget request, a hide or retention
  removed. A retention tombstone keeps its identity and its citations for
  every authority, so a citation of it reads as a deleted source
  ([storage](storage.md#retention-and-forgetting)); a presentation decides what it
  shows of one ([threads](../web/threads.md#who-sees-a-thread)).
- A row a forget request or a hide removed is absent for audience, unit, subject
  and member reads. Mechanical and operator reads still see its identity, lifecycle and
  structural edges (closed-by, cites, replaces, merged-into), so a closure, a
  uniqueness check or a lineage proof still holds; where they need more, the
  answer is unavailable, never false.
- A read that seeks the current state resolves each row forward to its
  current revision. A read may instead open an exact revision or trace a
  row's lineage.

## Cost

A read's work is bounded by its anchors and its budget (anchors, candidates
examined, revision hops, frontier edges, evidence rows, returned rows and
time), never by the size of the unit, the depth of its history, the number of
revisions or sources unrelated to the request.

- **Generate, confirm, admit.** An operation generates candidates through its
  path, narrowed by the planes that path carries, and confirms full scope on
  each (lineage, social opt-outs, forget requests and hides)
  before admitting it to a ranked slot, a frontier or a load. A search score
  orders candidates; it is not admission. A set of everything visible is never
  built first. One snapshot of policy and authority may be reused within a
  request. A reused one is asked for after the request's data snapshot has
  begun, so no row is newer than the answer that admits it, and it serves reads
  of that snapshot alone.
  Rows are read under one read's snapshot and are never carried into another
  read.

  A seed's event window narrows the scope before lexical or vector ranking.
  Search reports the time-window limit if a bounded probe finds an admitted
  match outside that window or cannot finish checking for one. The replay
  ceiling also bounds that probe.

  Lexical search ranks a scope exactly when it can examine the scope within
  the read's budget. Otherwise it ranks the newest part of the scope it can
  examine and answers partial. An exact-term scan is the lexical search over
  the whole scope that decides a read's [coverage](retrieval.md#rules).

  Vector search orders a scope exactly by the indexed vector prefix when it
  can examine the scope within the read's budget. The engine answers the
  scope count from index keys. A larger scope uses an
  approximate index with the scope applied inside the search. The engine
  re-orders its shortlist by exact full-vector distance and confirms full scope
  on each candidate. Approximate search does not claim the nearest match in
  the unit. When scope or forget requests reject candidates and
  the search's breadth is reached before the request's slots are filled, the
  answer says how many slots stayed empty; vector ranking never decides
  coverage.

- Every operation runs under its own work bound. Except for vector ranking's
  unfilled slots (above), candidates left unexamined when a bound is reached
  make the answer partial, never a silent omission and
  never a scan of the unit. A count stopped by its bound is partial and a lower
  bound, never an exact-looking number.
- A read's content is serialised only for the rows it selects.

## Past time

- A **restored cut** is materialised beforehand as a declared job, then read
  under its own clock. The forget requests and hides made since travel with it
  as a revocation the engine applies, never as rows of the restored moment.
- A **replay** reads the live store behind an event-time ceiling that hides
  later rows as not yet existing, without marking the answer partial, and
  never revives a row hidden or forgotten since; missing required evidence
  makes it unavailable.
- A read **as of a system time** opens the versions held then through recorded
  history, and is unavailable where a version or its index is missing.
- **The audience is recorded state.** What disclosure is decided through, a
  room's settings, its roster as seen and the location-sharing circles, is
  recorded with system time like any other row. A past-time read, which replays a pass and
  is shown to nobody, decides disclosure through the audience in effect at τ; where no audience is
  recorded at or before τ that input is unavailable, never approximated by the
  current one.

Every past-time read applies the forget requests and hides in force today;
they only narrow what the audience at τ admits.

## Boundaries

- The engine is read-only. Writes go through the [write engine](write-engine.md);
  their in-transaction row locks and base checks are write-side concurrency
  control, never a read surface. A mechanical worker may run engine operations
  inside its own write transaction.
- A read of a graph table is a graph read, operational metadata included,
  with two exceptions: intake reading its own inputs before they are
  registered (raw location fixes, unplaced messages), and a write path's lock
  and base check on the row it is about to write. Anything such a path reads
  beyond that row goes through the engine.
- The engine is not a view that unions every table and not a query language.

## Why

Authority, scope, forget requests and cost bounds held right in one place hold
for every consumer. A pass has a fixed time bound; a read that grows with
history misses it as the graph grows, and Nora then answers without her
memory. Rejected: SQL per consumer, which re-implements those rules or skips
them; a generic view over every table, which made every read cost the unit's
history; a visible set cached per pass, which still costs the whole history
once and goes stale across audiences and forget requests; a second maintained
graph table, which is a second truth to keep in step; and a query language,
which no consumer needs.

**The reading that would reopen this**: a consumer whose read cannot be
composed from these operations within its budget, or an interactive read whose
correctness needs an unbounded slice of unit history that no indexed path or
maintained aggregate answers.
