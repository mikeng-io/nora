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
5. Settle what production changed under the graph, with the release's own rules: withdrawals and a
   recount of every claim's support, then pre-graph disputes and forget requests, then open reminders,
   then gap arrivals.
6. Rebuild search and replay readiness, then prove the result.

The finished copy is only read. The result is the database that the cutover installs.

Every step after the import does what the running Nora does when the same change reaches it a minute
after the cutover, so a change in the gap and the same change on the next day end the same way. The
catch-up's own rules are few and named. Three exist because the release has no pre-graph tables: turning
open reminders into intentions, silencing the finished copy's timed intentions, and listing pre-graph
disputes and forget requests. The fourth is when support is counted: once for every claim, with the
release's own tally, as the [support section](#support) explains.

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

After the import the result holds production's own records of what changed: hides, deletion records,
takedown states and pruning. The release's read checks apply to them as they do every day. Production
at 0164 has no graph dispute or forget request of its own; those in the result came from the finished
copy, which already applied them.

| since the finished copy was made, production | effect, as in the running Nora |
|---|---|
| hid a message | the message leaves every read and search, its edits and reactions follow it on the reads that guard them by their parent, and exchanges are built without it |
| recorded a deletion without hiding | the record is an item and wakes a reflection. The message itself stays readable, but exchanges are built without a message that has a visible deletion record, so an exchange that held it is rebuilt without it, as `append_delete` does |
| recorded that a post was taken down | the state is an observation: reads hold back the post's media and place and keep its caption, as in the running Nora |
| let an item expire, or lost a row it holds no history of | its registry entry is a tombstone and the lost coverage is recorded |
| replaced an aggregate, because a stay grew or a rollup was built again | the old id is a tombstone |
| recorded a dispute or a forget request in pre-graph memory (`profile_dispute`, by its `kind`) | listed for the operator, who names the claims it reaches. Each keeps its kind and goes through the release's own writer for it, as the `graph_dispute` tool calls them: a dispute through `dispute`, a forget request through `forget` without deleting at once, and only when its author is a person the claim is about. A forget by anyone else is listed as refused, as the tool refuses it |
| changed someone's membership, opt-out or account, or a room's unit | registration reads the current policy and identity, and reads check access at the time of the read; the imported rows whose person or room left their unit are counted |

A claim learned from a hidden message therefore stays readable until reflection revises it, unless the
person it is about disputes it. That is the running Nora's rule ([claims](../design/cognition/claims.md)):
there is no automatic withdrawal cascade. A stricter rule belongs in the release, where it holds every
day, not only for the days of the gap.

### Support

After the withdrawals, every live or awaiting claim in every unit has its support counted again by the
release's own tally (`SqlClaimSupport.rebuild`). The tally counts what the claim cites that is still
live and visible, so a hidden message, a tombstoned exchange or media item, and an expired item all
stop counting.

The running Nora counts a claim again only when a hide or a forget reaches it, and finds those claims
through the exchanges and media it refreshes. The catch-up can't find the same set. Registration builds
exchanges from production, and a hide's refold can retire an exchange that never held the hidden
message: of 25 messages grouped as `[1…24]` and `[25]`, hiding the first gives `[2…25]`, and the claims
citing `[25]` are reached too. Tracing that through the finished copy is the comparison of two
databases this design leaves out.

So the catch-up counts every claim once. The rule of evidence is the release's, and only its timing
differs: the release gives the same answer the next time it counts that claim, for any reason. A claim
whose evidence expired loses that support at the cutover, where the running Nora would keep the older
count until then. The report gives the number of claims whose count changed, per unit and per cause.

The pre-graph disputes and forget requests run after the recount, and each writer has its usual
effects: a forget counts its claims' support again, and a dispute changes the claim's state.

## Open promises

Production's clock sends a message on its own only from `reminders`: a person asked to be reminded.
Events, notes, commitments and decisions are pre-graph memory that production doesn't deliver from
(an event owns no reminder since `0102_event_owns_no_reminder`), so they stay in their tables and are
counted, like the rest of that memory. The release delivers only from intentions, so each open
reminder becomes one, made from production's row; the finished copy's intentions are never matched to
it, because a model's reading of a conversation shares no key with a stored reminder.

| production holds | result |
|---|---|
| an open reminder for a person, in a room that the policy gives to exactly one unit | one intention from the series or the reminder, its id derived from it: production's words, owed to the requester, scoped to that room and person alone, starting at the first occurrence after the stop with the number that remain |
| an open reminder whose room no unit holds, or more than one | listed for the operator and carried nowhere until the policy is fixed. Fixing it changes registration's input, so registration runs again ([before the window](#before-the-window)) |
| a reminder due at or before the stop and still open, or interrupted while being sent | listed for the operator, who rules that it was sent or that it is still to be sent. One still to be sent becomes its own one-time intention. Its series goes on from production's next row, which claiming an interrupted one already wrote, or else from its first occurrence after the stop. Nothing cancelled comes back and no missed occurrence is replayed |
| an idea Nora booked for herself, of the proactive kind | not carried over, and counted: nobody was promised it |

Every intention imported from the finished copy that chooses its moment, by time or by condition, is
revised to come up only when its subject does. The revision supersedes the old head, so a due stimulus
already published for it can't be claimed. So only production's reminders can speak first, and none
twice. The earlier wording stays in the intention's history.

Making these intentions and silencing the finished copy's are the two rules of the catch-up's own; the
release has neither, because it has no reminders table.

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
example, don't.

Ownership is per arrival, not per item: an arrival is an item and its occurrence, as the release's
writers key a stimulus. A post the backfill worked can arrive again when its media is first read, and
that reading is a new arrival. An arrival that already has a stimulus, of whatever kind, is left alone.

The stimulus is the record of ownership, because one wake claims it. Each input is so worked by the
backfill or left for the live loop, never both and never neither.

Presence events are the exception. Production doesn't record the collection state they are proved by,
so none are made for the gap. The stays and trips of those days are there, and the report says which
days have no events.

Reflection never sends a message to a person, so working the gap late answers nobody twice.

## Before the window

The whole sequence can be run against a dump while production serves, as often as wanted. Each run
starts again from nothing, so a failed one is thrown away and repeated.

Registration and the import are the long stages, so their result is kept as a template that nothing
writes. The settle steps run on a fresh copy of it, one transaction per unit with progress written as
each ends. A copy they have started is never used again, whether it ended or failed: the next attempt
takes a new copy. A ruling on settlement given inside the window then costs a copy and the settle
steps, not a new registration. A ruling the import needs, such as an ambiguous pair of posts, still
means registering again, and so does any ruling that changes what registration read: the policy, a
room's unit, identity or the channel directory. Such a ruling discards the template. The template is one more database at the peak, which the disk check and the
rehearsal count.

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
4. **Withdrawals.** Nothing production hid is readable or searchable through the release's own read and
   search paths. Every live or awaiting claim's support equals what the release's tally gives on a
   fresh copy of the result. Every listed pre-graph dispute and forget request is ruled, and each is
   recorded with its own kind and author, or listed as refused.
5. **Speech.** The expected obligations are worked out again from production's reminders and the
   operator's rulings, not from the result. A reminder not yet due owes its next occurrence. A due or
   interrupted one owes that occurrence at once if the operator ruled it still to be sent, and nothing
   for it if ruled sent; a series owes its next occurrence after the stop in both cases.
   Obligations and open intentions that can speak first pair one to one, and each pair has the same
   words, unit, room, requester and schedule: anchor, offset, first due time, cadence, interval, zone,
   end and the number that remain. No other intention can be claimed to speak first: none chooses its moment, and
   no published due stimulus belongs to an open head outside the pairs. No pending job, schedule or
   bridge work comes from the finished copy.
6. **Gap.** Every arrival that should wake a reflection, by unit, item and occurrence, has exactly one
   stimulus: one from the finished copy or a new, unclaimed one.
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
