---
class: operations
subject: how the cutover catch-up puts the backfill's graph onto production's current data and proves it
owns:
  - "graph import: copying everything the backfill's passes made from the finished copy into a freshly registered copy of production"
  - "gap arrival: an item that production holds and the finished copy never registered, so no pass has read it"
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
2. Register every stored row with the release's `register_stored` code.
3. Import the graph from the finished copy, which is converted to head beforehand.
4. Settle what production changed under the graph: withdrawals, reminders and gap arrivals.
5. Rebuild what is derived, then prove the result.

The finished copy is only read. The result is the database that the cutover installs.

## Why production is the side that is kept

Production's tables are then right because nothing writes them. Every new row, edit, deletion, id and
history version arrives in the dump, and the import touches only tables that production doesn't have.

The other direction brings production's changes into the finished copy. It was worked out first and is
rejected, because each of these becomes code that must be right once:

- telling a change by production from one by the backfill, which needs the original snapshot;
- numbers that both sides took from one sequence, in the history table above all;
- joining two histories of one row;
- finding every unit's copy of a changed or deleted row, some of which have random ids;
- aggregates whose graph id changes when the row grows, such as a stay that is still open.

That direction registers only what changed, so its window is shorter. This one registers everything
inside the window, and full registration is the longest stage there is. The rehearsal says how long,
and the answer to a window that is too long is faster registration, not the other direction.

The installed database also never runs on the simulated clock, so there is no clock to remove and
nothing to rebuild for that reason.

## What is imported

Each table has one rule. The list is explicit, with a test that every table at head is on it, and a
table on no list stops the import before it writes.

| tables | rule |
|---|---|
| claims, intentions, edges, topics and other entities, verdicts, tallies and supports, pass outputs and acts, stimuli and their claims, receipts, disputes, forget requests, watch results, recorded coverage loss, presence events | copied as they are, with their registry entries and their history; ids and times don't change |
| pointers and `about` edges that registration also makes | both sides derive the same id; the two must agree, and production's stays |
| a wake's own audit rows in a table production writes, such as tool calls | copied when the graph names them; the rest stay behind and are counted |
| everything production writes: records, presence, rollups, identity, queues, documents, jobs, pre-graph memory, revisions, readings, caches | never copied; a row that only the finished copy has is counted |
| search, exchanges, media items, revocation overlays, replay readiness | rebuilt by their own code; an embedding is reused when its text and model are the same |

The history of an imported row takes new numbers from production's sequence, in its old order. The
trigger that records history is off during the import, because it would stamp every version with the
time of the import. The other triggers run as they do in the running Nora.

## References

A claim names its evidence by graph id. Those ids are derived: an item's from its table and key, an
aggregate's from its content key and unit. Registering production again gives the same ids, so a
reference finds its row without translation.

Two cases differ, and both are settled before the import:

- **Copies for a second unit.** A social item about a person in two units has one row per unit, and
  the extra row's id is random. It is found by the item it copies and its unit, and takes the id that
  the finished copy gave it.
- **Evidence that is no longer there.** The reference is kept and its registry entry arrives as a
  tombstone, as it would in the running Nora. The [next section](#withdrawn-and-expired) says what
  happens to the claim.

Every reference in the result ends at a live row or at a tombstone with a stated reason. Any other
stops the import.

## Withdrawn and expired

| since the finished copy was made, production | effect |
|---|---|
| let an item expire | its registry entry is a tombstone and the lost coverage is recorded; what was learned from it stands |
| replaced an aggregate, because a stay grew or a rollup was built again | the old id is a tombstone; the claim's support is counted again |
| hid a message or another item | the item leaves every read; support is counted again, and a claim with no readable evidence left is hidden |
| lost a row younger than its retention | listed for the operator, who says whether it expired or was withdrawn |
| recorded a dispute or a forget request in pre-graph memory | listed for the operator: it names no claim, so only a person can say which ones it reaches |
| changed someone's membership, opt-out or account | registration reads the current policy and identity; an imported row whose unit or room no longer exists is listed |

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
| an open reminder for a person | one open intention with the same unit, room, person, next due minute and repetition | that intention is kept, because it has the evidence; its past occurrences are closed |
| an open reminder for a person | none | one is created, its id derived from the series or the reminder, starting at the next occurrence |
| an open reminder for a person | several | listed for the operator |
| a series or a reminder that ended | a matching open intention | it is ended, with the outcome and the time production recorded |
| a reminder interrupted while being sent, or due at or before the stop and still open | any | listed for the operator: it may or may not have reached the room |
| an idea Nora booked for herself, of the proactive kind | any | not carried over, and counted: nobody was promised it |
| nothing | an open intention that chooses its moment, by time or by condition | it stays open and known, but is revised to come up only when the subject does |

The last row keeps a model's reading of an old conversation from messaging someone after the cutover.
The revision goes through the graph, so the earlier wording stays in its history.

Other open work of the pre-graph loop, such as a wake Nora set for herself, stays in its table and is
counted.

Past occurrences are then closed as history with the instant production stopped, by the same function
that the backfill's finalize calls, directly and without its simulated clock.

## Who works the gap

A gap arrival is an item that the result has registered and the finished copy has not. Registration
raises no stimulus, so this step does, for exactly these items, with the same writers and the same
view of Nora's own accounts that a backfill window uses. That includes media and the presence events
of the gap, which production doesn't record.

The stimulus is the record of ownership. One wake claims it, and raising it again changes nothing. An
item the finished copy had registered gets none: its own stimuli, worked or not, arrive with the graph.
So each input has one owner, also when it reached production late with an old time.

Reflection never sends a message to a person, so working the gap late answers nobody twice.

## Before the window

The whole sequence can be run against a dump while production serves, as often as wanted. Each run
starts again from nothing, so a failed one is thrown away and repeated.

The backfill can then resume on a copy of a proven result, to work the days since the snapshot. That
copy becomes the finished copy for the next run. It is a paid run with its own approval, and needs the
file identity backend. Without it the live reflection loop works the whole gap after the cutover.

Registration reads the candidate policy, an offline Discord channel directory and, for managed
identity, a private Kratos and Keto restored from dumps of the same moment.

## The proof

The proof is a separate pass. It reads the dump's restore, the finished copy and the result, with a
listing of production's storage. It reads nothing that the import wrote about itself. All of these hold:

1. **Production.** Every production table has the same rows and content digest before and after the
   import, apart from the audit rows and the social copies' ids, which are counted.
2. **Graph.** Every imported row and its history equal the finished copy's, or the row is named by one
   rule above, with a count per rule.
3. **References.** No live registry entry lacks its row, and every tombstone has its reason.
4. **Withdrawals.** Nothing hidden in production is readable, searchable or the only evidence of a
   readable claim.
5. **Speech.** Every open intention that chooses its moment matches one promise in production, one to
   one, and no pending job, schedule, bridge work or due stimulus comes from the finished copy.
6. **Gap.** Every gap arrival has its stimulus, unclaimed, and no other item gained one.
7. **Derived.** Search, exchanges, media items and revocation overlays equal a clean rebuild.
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
