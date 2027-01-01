---
class: design
subject: "the query engine every graph read goes through, and what every read may cost"
owns:
  - query engine: "the one component every graph read goes through; it applies authority, scope, forget requests, revisions, time and work bounds in one place"
  - finding rows: "the one way every read takes the rows it selects: what its readers may open, in an order, until its places are full"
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
| **operations** | open rows by id; follow edges by endpoint, type and time; search text and vectors; look up keys and ranges, test existence and count or aggregate over an indexed range of a kind's, item source's or aggregate family's table; trace a row's revisions and merges; open history as of a system time or over a system-time range; page a declared job's range by cursor |
| **answer** | rows, a count or aggregate, an existence result or a page, with a status: ok (possibly empty, which a tool reports as nothing found), unavailable, or the operation and bound that stopped it ([what that means](#more-is-not-unread)) |

Each operation runs on its own indexed path ([storage](storage.md#access)).

## Finding rows

Every read that selects rows, for a pass, a tool, a page or a list, finds them in one way. It says three
things and no more: **what** it selects, in which **order**, and **how many**.

| part | does | never does |
|---|---|---|
| **a reader** | names what it selects, its order and its places; says what it leaves out by design | write who may read, loop, or cut before a row is admitted |
| **readable** (`query_engine_readable`) | writes [Clearance](../system/read-path.md#parts) for SQL, in the two ways below | leave it to a reader which of them holds |
| **find** (`query_engine_find`) | takes the candidates in the reader's order, admits each, gives the place of a refused one to the next, and says why it ended | know who reads, or what an order means |

- **Several orders, one way.** Words, meaning, time, links and shares each order candidates. None of them admits one.
- **SQL cannot say all of Clearance, so it says it in two ways.** *Perhaps readable* keeps back nothing that Clearance
  permits, and is for candidates, each of which is asked about again. *Surely readable* lets through nothing that
  Clearance refuses, and is for what is computed from rows that nobody opens, such as how rare a word is.
- **A place belongs to a row that is shown.** What is refused, was taken back or cannot be read takes none, so it
  pushes no other out. Where an answer has several groups, each is a list of its own, with its own places and its own end.
- **What is refused leaves no trace:** not in a count, an order, a turn, a cause, or whether there is more. A row that
  nobody could decide about is told as unread, unless it is closed whatever they would have seen.
- **A row is open only with what it was reached by.** One found over a link, or by what stands in another row, names each
  of them, and is there when all are open. A link that only leads there is asked of Clearance alone: what a page leaves
  out is what it shows. The line that code writes together with an item or a talk tells no more than that does, so where
  the item may be told its line leads to it, unless it was taken back.
- **What could not be read is told.** What *find* gives has no way to its rows that does not say what becomes of a part
  that was not read. What lies past the last place is the next page's to tell.
- **Where a read can go on without a search, that search ends by itself** when it is slow or fails, and what the read
  found before it stands.
- **An index looks at so many rows before anybody is asked,** and says so where there are more. A closed row that SQL
  cannot tell is closed may be among those, so near such a bound, and only there, it can take the place of another.
- Whether a row was taken back is asked when it is admitted, of every key it has, and by no reader.
- **Apart stay**: the walk along links, which reads a link and both its ends at once and has a bound for each row; what
  was said next in a talk, which tells that a line is gone; and what opens a row by its id, which selects nothing. Who
  may read is the same for all of them.

## Authority

Code mints the read context from where the read comes from; a consumer never
chooses or widens its authority.

| authority | reads | for |
|---|---|---|
| **audience** | what one room may see | engagement passes and their read tools |
| **unit** | every room of one unit, except what is sealed in a direct room | the reflection loop: the wake, the review and their read tools |
| **subject** | what is held about one person, for that person, under the whole rule of [who may see a claim about them](claims.md#disputes-deletion-and-decay), its sources and counts included | a signed-in person, through [Nora's API](../api/README.md) |
| **member** | for one signed-in person, what [Clearance](../system/read-path.md#four-clearances) gives them for oneself, which is what their private chat with Nora may show them. A page is stricter in a few things, below, and none of them says who may know something | the same |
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
- **The member authority asks Clearance, and has no rule of its own.** The rows are searched for within
  the viewer's clearance, and each row and each line found is asked about again: a page and the private chat
  give one answer about everything Nora holds, whether it was said, seen, posted, played or
  is where somebody was. What was held of somebody before they joined is closed to them here as there.
- **Closed reads like absent, and unread is said.** Where nobody could look who is in a room or what the viewer
  may use, the whole read is unavailable, and so is the notice of a change. Where only who shares where
  they are, or who an acquaintance is, could not be looked at, it is unavailable for what might be
  the viewer's to see, and says nothing of what is closed to them anyway
  ([access](../identity/access.md#outcomes)).
- Clearance goes by a list of who is in a room that is read without waiting on a writer
  ([cost](../api/conventions.md#what-a-request-may-cost)).
- **A change is told to whoever may be shown the row**, as it was or as it is: the notice carries what
  Clearance asks of a row and no words, and the same clearance decides it. A viewer whose clearance has
  become narrower is told so, and lets go of what they hold.
- **What a page leaves out, whoever may know it.** A fact, trait or guess about a person other than the viewer never
  passes for a member, even when it is also about them: its subject reads it under You. One about no
  person, any situation and a learned skill are judged by their evidence alone. A
  [sighting](../media/recognition.md#in-the-graph) is told beside its picture and is no row. A lesson is
  the operator's ([contracts](../api/contracts.md#reading)).
- Member passes only external and location rows. A [deed](observation.md#deeds)
  stays internal: its account, its sentence, outcome and time, is read apart under
  the same room limits, and the deed row never leaves the read. So does a learned
  skill, which keeps the exposure of the deeds it was learned from: its
  [account](../agent/skills.md#what-people-read-of-her) needs each of them, and any
  message that taught it, to be within those limits too.
- A member's **range** is one operation: the items, aggregates, claims and
  intentions of the rooms in their clearance and the roomless rows, newest first,
  within a window of time. It walks one ordered path per id of a room and per source
  table, merged, and never sorts a room's history. Clearance is asked about each candidate
  before it is admitted, so a row they may not see never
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
  current revision, however often it was revised. What lies behind a revision that
  may not be told is not there for it. A read may instead open an exact revision or trace a
  row's lineage.

## Cost

A read's work is bounded by its anchors and its budget (anchors, candidates
examined, frontier edges, evidence rows, returned rows and
time), never by the size of the unit, the depth of its history, the number of
revisions or sources unrelated to the request.

- **A set of everything visible is never built first.** Candidates come through an index, and only as many are looked at as
  the places need, within a bound. A search score orders them; it is not admission.
  One snapshot of policy and authority may be reused within a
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
  examine and says so. An exact-term scan is the lexical search over
  the whole scope that decides a read's [coverage](retrieval.md#rules).

  Vector search orders a scope exactly by the indexed vector prefix when it
  can examine the scope within the read's budget. The engine answers the
  scope count from index keys. A larger scope uses an
  approximate index with the scope applied inside the search. The engine
  re-orders its shortlist by exact full-vector distance and confirms full scope
  on each candidate. Approximate search does not claim the nearest match in
  the unit, and never decides coverage.

- Every operation runs under its own work bound. Candidates left unexamined when it is reached
  are said, never a silent omission and never a scan of the unit. A count stopped by its bound is a lower
  bound, never an exact-looking number.
- A read's content is serialised only for the rows it selects.

### More is not unread

Why a read ended is one of two things, and one list in code says which. A single operation and a whole read answer alike:
the two have a place each, neither hides the other, and only the second makes an answer partial.

- **There is more than fits.** A bound was reached; what is given is right. The read is ok and names its limit.
- **Something was not read** that should have been: a failed statement, time that ran out, a source that is away, a row nobody could
  look up or follow to its current version. The read is partial and names the cause, or unavailable where nothing can be trusted.
  A reason that is not on the list counts here.
- Where a bound makes an answer wrong and not only short, it is no mere limit: a count says *at least*, and *nothing found* is said
  only where all was looked through.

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

- The engine is read-only. Writes go through the [write engine and its store part](write-engine.md);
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
for every consumer. Each way of finding rows once worked out for itself what a readable row is and when its places were
full: each was right when it was written, and a repair reached one of them. A pass has a fixed time bound; a read that grows with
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
maintained aggregate answers; or a reader that *find* serves only with a rule of its own inside it, for that is a copy
again.
