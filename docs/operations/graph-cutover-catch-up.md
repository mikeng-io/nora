---
class: operations
subject: how the cutover catch-up puts the backfill's graph onto production's current data and proves it
owns:
  - "graph import: copying everything the backfill's passes made from the finished copy into a freshly registered copy of production"
  - "gap arrival: an item that should wake a reflection and has no stimulus in the finished copy"
links:
  - {to: docs/operations/graph-cutover.md, rel: uses}
  - {to: docs/design/cognition/storage.md, rel: uses}
tracked_by: "GitHub issue #518"
---

# Graph cutover catch-up

[Graph cutover](graph-cutover.md#the-catch-up) states what a cutover catch-up must carry and when it
is proved. This page states how it does that.

The result starts from production, not from the finished copy. A copy of production is migrated and
registered the ordinary way, and then receives the graph:

1. Restore a dump of production into a new database and migrate it to head.
2. Register every stored row with the release's registration code, media items and exchanges included.
   Only its search rebuild is left out.
3. Import the graph from the finished copy, which is converted to head beforehand.
4. Rebuild the revocation overlays, so that the next step can see what is withdrawn.
5. Settle what production changed under the graph, with the release's own rules: withdrawals, then
   open promises, then gap arrivals.
6. Rebuild search and replay readiness, then prove the result.

The finished copy is only read. The result is the database that the cutover installs.

Every step after the import does what the running Nora does when the same change reaches it a minute
after the cutover. The catch-up adds no rule of its own about what a change means: a change in the gap
and the same change on the next day end the same way.

## Why production is the side that is kept

Production's tables are then right because nothing writes them. Every new row, edit, deletion, id and
history version arrives in the dump, and the import touches only tables that production doesn't have.

The other direction brings production's changes into the finished copy. It was worked out first and is
rejected, because each of these becomes code that must be right once:

- telling a change by production from one by the backfill, which needs the original snapshot;
- numbers that both sides took from one sequence, in the history table above all;
- joining two histories of one row;
- finding and changing every unit's copy of a changed or deleted row;
- aggregates whose graph id changes when the row grows, such as a stay that is still open.

That direction registers only what changed, so its window is shorter. This one restores, migrates,
registers everything, imports, rebuilds and proves inside the window, and full registration is the
longest stage there is. The rehearsal says how long it all takes, and the answer to a window that is
too long is faster registration, not the other direction.

The installed database also never runs on the simulated clock, so there is no clock to remove and
nothing to rebuild for that reason.

## What is imported

Each table has one rule. The list is explicit, with a test that every table at head is on it, and a
table on no list stops the import before it writes.

| tables | rule |
|---|---|
| claims, intentions, edges, topics and other entities, verdicts, tallies and supports, pass outputs and acts, stimuli and their claims, receipts, disputes, forget requests, watch results, recorded coverage loss, presence events | copied as they are, with their registry entries and their history; ids and times don't change |
| pointers and `about` edges that registration also makes | both sides derive the same id; what they point at must agree, times may differ, and production's stays. A pointer only the finished copy has is imported |
| a wake's own audit rows in a table production writes, such as tool calls | copied when the graph names them; the rest stay behind and are counted |
| everything production writes: records, presence, rollups, identity, queues, documents, jobs, pre-graph memory, revisions, readings, caches | never copied; a row that only the finished copy has is counted |
| exchanges, media items, the edges those two write | never copied: registration makes them from production's messages before the import, with the same derived ids, so a reference finds them |
| search, revocation overlays, replay readiness | rebuilt after the import by their own code; an embedding is reused when its model and its input are the same, which is the text or, for an image, the file's digest |
| rosters, presence collection state and digital activity, which the release starts to record; a stimulus still waiting for its pass | never copied |

The history of an imported row takes new numbers from production's sequence, in its old order. The
setting that stops history being recorded is on during the import, because the trigger would stamp
every version with the time of the import. The same setting silences the revocation triggers, which is
why step 4 rebuilds the overlays before anything reads them.

A finished copy with a wake in flight, or with a partial wake nobody ruled on, is refused. So is one
with input that no wake worked, counted per unit and month, unless the operator rules on that exact
number. A unit's `done` record doesn't prove it: a run can pass over a stretch while every wake is held
back.

## References

A claim names its evidence by graph id. Those ids are derived: an item's from its table and key, an
aggregate's from its content key and unit. Registering production again gives the same ids, so a
reference finds its row without translation.

Two cases differ, and both are settled before the import:

- **Copies for a second unit.** A social item, count, state or poll about a person in two units has one
  row per unit, and the extra row's id is random. Which unit holds production's own row can also change
  with a person's units. Each such row is paired by its native content and its unit, and the imported
  references are translated to the id production's registration gave it. No row of production changes
  its id, and a pair that isn't unique is listed for the operator.
- **Evidence that is no longer there.** The reference is kept and its registry entry arrives as a
  tombstone, as it would in the running Nora. The [next section](#withdrawn-and-expired) says what
  happens to the claim.

References sit in more places than edges: in arrays, in structured content, in receipts and in the
targets of a forget request. One catalogue lists every such column, as
`0169_source_coverage` does for its own check. Every reference in it ends at a live row or at a
tombstone with a stated reason. Any other stops the import.

## Withdrawn and expired

After the import the result already holds production's state: its hides, deletion records, takedowns,
forget requests and pruning, and the tombstones of the evidence it no longer has. The release's own
read checks then apply to every imported row, as they do every day. What is left is what the running
Nora does after the change itself:

| since the finished copy was made, production | effect, as in the running Nora |
|---|---|
| hid or deleted a message, took a post down, or a person asked to forget an item | the item leaves every read, and so do the rows the release marks with it: its edits, reactions, media, exchanges and rollups. The support of every claim that cites one of them is counted again. The claims stay: a claim keeps its history with a deleted-source citation, and reflection may revise it |
| recorded a dispute or a forget request on a claim, by that claim's subject | the claim is hidden at once, by the release's read check |
| let an item expire, or lost a row it holds no history of | its registry entry is a tombstone and the lost coverage is recorded; the claim's support is counted again |
| replaced an aggregate, because a stay grew or a rollup was built again | the old id is a tombstone; the claim's support is counted again |
| recorded a dispute or a forget request in pre-graph memory | listed for the operator: it names no claim, so only a person can say which ones it reaches |
| changed someone's membership, opt-out or account, or a room's unit | registration reads the current policy and identity, and reads check access at the time of the read; the imported rows whose person or room left their unit are counted |

Counting support again is the release's own recount over the claims that cite a withdrawn or
tombstoned id. A change production records as an item, such as a deletion record, a dispute or a
forget request, wakes a reflection through the [gap](#who-works-the-gap), as in the running Nora.

A claim learned from a withdrawn message therefore stays readable until reflection revises it, unless
the person it is about disputes it or asks to forget it. That is the running Nora's rule
([claims](../design/cognition/claims.md)): there is no automatic withdrawal cascade. A stricter rule
belongs in the release, where it holds every day, not only for the days of the gap.

## Open promises

Production keeps its promises in pre-graph tables: `reminders`, `events`, `note`, `ledger_commitment`
and `ledger_decision`. The release keeps them only as intentions. Production is the source of truth for
what is still promised, so every open promise becomes one intention made from production's own row:
its words, its room, its person and its schedule. The finished copy's intentions are never matched to
them: a model's reading of a conversation shares no key with a stored reminder, and a schedule can't
say whose words an intention holds.

| production holds | result |
|---|---|
| an open reminder for a person | one intention, its id derived from the series or the reminder, starting at the first occurrence after the stop with the number that remain |
| an open event, note, commitment or decision | one intention, its id derived from the row, as the release's agenda rules make it: an event with a time speaks at that time, the rest come up with their subject or their deadline |
| a reminder interrupted while being sent, or due at or before the stop and still open | listed for the operator, who rules that it was sent or that it is still to be sent. One still to be sent is sent once; a series goes on from its first occurrence after the stop |
| an idea Nora booked for herself, of the proactive kind | not carried over, and counted: nobody was promised it |

Every intention imported from the finished copy that chooses its moment, by time or by condition, is
revised to come up only when its subject does. So only production's promises can speak first, and none
twice. The revision goes through the graph, so the earlier wording stays in its history.

Other open work of the pre-graph loop, such as a wake Nora set for herself, stays in its table and is
counted.

After this no open intention has an occurrence at or before the stop, except one the operator ruled is
still to be sent. Nothing is left for the backfill's finalize to close, so it isn't run.

The release's clock makes due every occurrence that fell while it was down, as after any restart. A
series that repeats more often than the window lasts therefore comes due more than once when the
release starts; the rehearsal counts them.

## Who works the gap

A gap arrival is found by its missing stimulus, not by its time and not by whether the finished copy had
registered it. Both of those miss something: the copy registered items that lie after the point where
the backfill ended, and an item can reach production late with an old time.

Registration raises no stimulus. So the writers that a backfill window uses, with the same view of
Nora's own accounts and the release's configured wake rules, go once over every live item since the
unit's backfill began. They decide whether an item should wake a reflection: Nora's own messages, for
example, don't. An item that already has a
stimulus of its own, of whatever kind, is left alone.

The stimulus is the record of ownership, because one wake claims it. Each input is so worked by the
backfill or left for the live loop, never both and never neither.

Presence events are the exception. Production doesn't record the collection state they are proved by,
so none are made for the gap. The stays and trips of those days are there, and the report says which
days have no events.

Reflection never sends a message to a person, so working the gap late answers nobody twice.

## Before the window

The whole sequence can be run against a dump while production serves, as often as wanted. Each run
starts again from nothing, so a failed one is thrown away and repeated.

Registration and the import are the long stages, so their result is kept as a template. The steps
after them start from a copy of the template, one transaction per unit with progress written as each
ends, and refuse a database they have already settled. A ruling the operator gives inside the window
then costs a copy and the settle steps, not a new registration.

The backfill can then resume, to work the days since the snapshot. It resumes on a copy taken after the
withdrawals and before the reminders and the gap arrivals, with the finished copy's cursor: those two
steps act at the time of the stop, and the backfill would walk through earlier days behind them. That
copy becomes the finished copy for the next run. It is a paid run with its own approval, and needs the
file identity backend. Without it the live reflection loop works the whole gap after the cutover.

Registration reads the candidate policy, an offline Discord channel directory and, for managed
identity, a private Kratos and Keto restored from dumps of the same moment.

## The proof

The proof is a separate pass. It reads the dump's restore, the finished copy and the result, with a
listing of production's storage. It reads nothing that the import wrote about itself. All of these hold:

1. **Production.** Every production table has the same rows and content digest after registration and at
   the end, apart from the audit rows, which are counted. Registration itself changes
   only graph columns and adds the copies for other units.
2. **Graph.** Every imported row and its history equal the finished copy's, or the row is named by one
   rule above, with a count per rule.
3. **References.** No live registry entry lacks its row, every tombstone has its reason, and every
   column in the reference catalogue resolves.
4. **Withdrawals.** Nothing the release's read checks withdraw is readable or searchable, and every
   claim's support equals a clean recount.
5. **Speech.** The open intentions that choose their moment are exactly those made from production's
   open promises, one to one by derived id. Nothing is due at or before the stop except what the
   operator ruled is still to be sent. No pending job, schedule or bridge work comes from the finished
   copy.
6. **Gap.** Every item that should wake a reflection has a stimulus from the finished copy or a new,
   unclaimed one, and none has both.
7. **Derived.** Search, exchanges, media items, revocation overlays and replay readiness equal a clean
   rebuild, and every embedding belongs to its input.
8. **Database.** Every history chain is whole with one open version, every foreign key and every
   constraint registration validates is valid, every sequence is past its highest id, and no object
   names the simulated clock.
9. **Outside.** The identity tables agree with `kratos` and `keto`, and every object key and file path
   the result names (`nora/infra/sql/blob_refs.py`) exists.

Exit code 0 means all nine. The report holds counts, table names and rule names, never content. The
lists for the operator hold ids only and stay on the host. A list that isn't ruled on fails the proof.

Generated data proves the code: two databases with every table filled, every rule used, and one planted
fault for each line that the proof must catch. A rehearsal on production-sized data proves the
installation, and gives the time and the disk use of each stage.
