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
3. Import the graph from the finished copy, which is converted to head and has its
   [exposure corrected](#exposure-is-corrected-first) beforehand.
4. Rebuild the revocation overlays, so that the next step can see what is withdrawn.
5. Settle what production changed under the graph: withdrawals, then reminders, then gap arrivals.
6. Rebuild search and replay readiness, then prove the result.

From the import on, the finished copy never changes: the one later step that writes to it
[rolls back](#how-a-withdrawal-is-traced).
The result is the database that the cutover installs.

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

An audit row the graph names is refused when production's history holds its deletion, because the copy
would stand beside the record of its removal.

A finished copy with a wake in flight, or with a partial wake nobody ruled on, is refused. So is one
with input that no wake worked, counted per unit and month, unless the operator rules on that exact
number. A unit's `done` record doesn't prove it: a run can pass over a stretch while every wake is held
back.

## Exposure is corrected first

A pointer says what a row is about and [supplies no evidence](../design/cognition/graph.md), so it doesn't
restrict the row's exposure. A build that counts it makes nearly every claim `internal`, whatever the claim
cites, and the import would carry that into the result. The finished copy is corrected before the import:
the imported rows and their history then still equal it, and the evidence is there to judge by, before any
withdrawal is settled.

The correction runs when no wake is in flight and the copy is at head, with the build that admits new rows
by the right rule:

- **Computed, never set.** Each row gets the strictest exposure among what it cites, rests on, draws on or
  links to, and the row it replaces, with pointers left out. Evidence comes first, then what was made from
  it, and a replaced row before its revision. No row is made `external` because others are.
- **Kept when in doubt.** A row keeps its exposure when an input is missing, a tombstone or unexplained. An
  `operator` row is never changed, and no row becomes stricter: one that should is listed.
- **Every row that inherits.** Claims, intentions, topics, and the edges that take their row's exposure.
  Supports, tallies and verdicts are `internal` by rule and stay so. Lineage doesn't change.
- **History stays on.** A corrected row gets a new version at the real time, not the simulated one. A read
  as of an earlier moment still finds the stricter value.

It widens what Nora may say, word for word and also from a claim learned in a DM. So it first runs without
writing and reports counts only: per table, by old and new value, with the rows that rest on a DM and the
rows kept in doubt counted apart. The owner approves those counts before it writes, and a run that finds
other counts writes nothing.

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

| since the finished copy was made, production | effect |
|---|---|
| let an item expire, by its retention or, for a fetched page, by its own expiry time | its registry entry is a tombstone and the lost coverage is recorded; what was learned from it stands |
| replaced an aggregate, because a stay grew or a rollup was built again | the old id is a tombstone; the claim's support is counted again, unless a withdrawn item went into the old one |
| let a source reading or a presence fix expire | the lost coverage is recorded, because release 0164 has no table for it and a verdict can depend on it |
| hid a message or another item | it leaves every read, and so do its edits, reactions, media and exchanges; support is counted again, and a claim with no readable evidence left is hidden, as is a claim that rests only on withdrawn claims or intentions |
| hid an item and then pruned it, or recorded that someone deleted a message | the same as hidden: production's history and its record of the deletion still show it |
| recorded that a post was taken down or hidden | the same as hidden, for the post and what was recorded about it: its own row doesn't change, so its state rows and their history decide. Release 0164 keeps no history of them, but it never deletes a state row or a tool call either: they are only ever added |
| lost a row before its retention was over, or without a history of its removal | listed for the operator, who says whether it expired or was withdrawn |
| recorded a dispute or a forget request in pre-graph memory | listed for the operator: it names no claim, so only a person can say which ones it reaches |
| changed someone's membership, opt-out or account, or a room's unit | registration reads the current policy and identity; an imported row whose person or room is no longer in its unit is listed |

### How a withdrawal is traced

A row that is missing from the result doesn't say why. Production builds a rollup again in the normal
course and also after a message in it was hidden, and release 0164 records no difference. So nothing
derived is judged by its absence. The trace starts at what was withdrawn and follows the links forward
through the finished copy, which still has them:

1. **Compare the original items only:** messages with their edits, reactions and deletion records,
   posts with their counts and states, pages and platform observations. Production's row, its history
   and its deletion records say whether each is unchanged, withdrawn or expired. Where they don't say,
   it is unexplained. A forget request counts on any of them, also one naming production's own copy
   of a post. An original the copy itself already pruned is found by its history there and judged the
   same way, because rollups were built from it. An edit or a reaction follows its message there too.
2. **Withdraw them in the finished copy.** In one transaction there, with history on, each unit gets one
   forget request for its withdrawn items and for the unexplained ones nobody ruled expired. The running code's own
   rules then mark what came from them: media by its bytes, an exchange by its members, a rollup by its
   rooms and time.
3. **Read what is left.** That transaction also asks, for each piece of evidence a claim, an intention or
   a topic names, whether a read may still show it. The answers are kept, and the transaction rolls back.
   It leaves nothing in the copy but sequence positions, which a rollback doesn't move back. They
   only move forward, so no id is ever reused.
4. **Settle the result** by those answers.

Original items are judged in production, which may cite its own copy of a post. One that neither side
still holds is judged by its history on both: hidden, deleted or taken down before it went is withdrawn,
and one no history names is listed. Derived evidence that the finished copy no longer holds is judged by
its last image in the copy's history: a media item by its bytes and an exchange by its members, as the
trace left them. The trace can't mark a rollup or another aggregate the copy no longer holds, so such a
one is listed and taken as withdrawn. Production's own marks count too: bytes it withdrew with a message
the finished copy never had, and a mark on an aggregate's key, unless production gave that key to
another row. A hide or a forget request that names the cited row itself, on either side, withdraws it
whatever else was found.

The forget requests and every rollup build carry the real time, also in a backfill on a simulated
clock. So each build is older than the requests, and the rules mark its rows.

Expired and replaced are descriptions. Neither is a reason to keep a claim before the trace has cleared
what the evidence was made from.

A rollup is marked when a withdrawn message lies in its rooms and its time, also when the message changed
nothing in it. That can hide a claim that was still right. A claim with other readable evidence stays.

An exchange counts as withdrawn when any message in it was, also where registration built a new one
under the same id from the messages that are left: the claim was learned from the whole exchange.
Its members are every message it ever held, because retiring or folding it again drops members. An
exchange whose members nobody knows any more is listed.

No rule marks a platform object's state, so a state goes when any observation folded into it was
withdrawn: one with the same platform, account, room, thread, kind and object. A state the copy let
go is matched by its history, so no ruling keeps it.

An edit, a page fetched again or a post's new count or place withdraws nothing. It is a new arrival,
and [the gap](#who-works-the-gap) wakes a reflection that can revise the claim.

A withdrawal reaches every revision of a claim. Three more cases are listed for the operator, who keeps
or withdraws each: an older revision that lost its evidence while the current one stands, an intention
that lost its evidence or all it rests on, and a topic whose name came only from withdrawn evidence or
claims. Withdrawing an intention or a topic clears its words and leaves a tombstone, and what draws only
on a withdrawn intention goes with it.

A case nobody ruled on fails the proof, and until then it is settled to the safe side where it names its
rows. A lost row, an older revision, an intention and a topic are taken as withdrawn. A dispute, a
person and a room change nothing before the ruling, because a dispute names no claim and a person who
left a unit may still be rightly remembered there.

Hiding a claim that lost all its evidence is stricter than counting support again, which is all that
the running Nora does when a message is hidden. Here it is the rule, because nobody is present to
notice what the claim still says.

## Reminders

Production delivers from `reminders`, the release only from `intention`. The result holds exactly one
open intention for each promise production would still keep, and nothing else in it can speak first.

A repeating reminder is one series with a row per occurrence, and one intention holds the whole
series. So the unit of comparison is the series, or the single reminder when it doesn't repeat.

| production holds | the imported graph holds | result |
|---|---|---|
| an open reminder for a person | one open intention with the same unit, room, person, next due minute and repetition | that intention is kept, because it has the evidence; a series is revised to start at its next occurrence, with the number that remain |
| an open reminder for a person | none | one is created, its id derived from the series or the reminder, starting at the next occurrence with the number that remain |
| an open reminder for a person | several | listed for the operator |
| an open reminder, and another open or ended one with the same schedule | one intention both match | listed for the operator, who says whether it stands for the open one or a new one is made from production's words: a schedule can't say whose words it holds. Until then it is silenced, not ended |
| an open reminder for a person | only one whose words were withdrawn from the graph | listed for the operator, who says whether the promise stands; none is created before that |
| a series or a reminder that ended | a matching open intention | it is ended, with the outcome and the time production recorded |
| a reminder interrupted while being sent, or due at or before the stop and still open | any | listed for the operator, who rules that it was sent or that it is still to be sent. Either way a series goes on from its first occurrence after the stop, as production's would; one still to be sent is sent once, on its own |
| an idea Nora booked for herself, of the proactive kind | any | not carried over, and counted: nobody was promised it |
| nothing | an open intention that chooses its moment, by time or by condition | it stays open and known, but is revised to come up only when the subject does |

The last row keeps a model's reading of an old conversation from messaging someone after the cutover.
The revision goes through the graph, so the earlier wording stays in its history. An open intention
that a read may no longer show, hidden by a forget request for example, is ended: hidden, it keeps its
schedule and would speak again if it were ever shown.

It runs once on a fresh restore, like every step here, and refuses a database it has already settled.

The release's clock makes due every occurrence that fell while it was down, as after any restart. So a
series that repeats more often than the cutover window lasts comes due more than once when the release
starts.

Other open work of the pre-graph loop, such as a wake Nora set for herself, stays in its table and is
counted.

After this no open intention has an occurrence at or before the stop, except one the operator ruled is
still to be sent. Nothing is left for the backfill's finalize to close, so it isn't run.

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
   rule above, with a count per rule. No row is less restricted than its evidence, pointers apart, and the
   corrected rows match the counts the owner approved.
3. **References.** No live registry entry lacks its row, every tombstone has its reason, and every
   column in the reference catalogue resolves.
4. **Withdrawals.** Nothing hidden in production is readable or searchable, and no readable claim rests
   only on it. The proof walks from each readable claim, intention and topic down to the original items
   by its own queries. It takes no standing from the settlement and calls none of its code.
5. **Speech.** Every open intention that chooses its moment matches one promise in production, one to
   one. Nothing is due at or before the stop except what the operator ruled is still to be sent. No
   pending job, schedule or bridge work comes from the finished copy.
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
fault for each line that the proof must catch. For withdrawals the faults follow the writers, not the
rules: hide, delete, take down, prune, expire and build again, alone and one after the other. A
rehearsal on production-sized data proves the installation, and gives the time and the disk use of each
stage.
