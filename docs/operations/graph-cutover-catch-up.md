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
4. Build the statistics (stays, trips and the units' own) again with the release's code.
5. Settle what production changed under the graph, once, with the release's own code
   (`nora/memory/adapters/cutover_settle.py`): [the settle](#the-settle).
6. Build the statistics once more, then check the result (`nora/memory/adapters/cutover_check.py`):
   [the checks](#the-checks).

[One command](#the-command) runs the import, the settle and the check.

The finished copy is only read. The result is the database that the cutover installs.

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
why the settle rebuilds the overlays before any reader needs them.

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
  tombstone, as it would in the running Nora. [The settle](#the-settle) says
  what happens to the claim. A stay that only the release's way of computing finds arrives so too, and
  building the statistics makes it live again under the same id.

References sit in more places than edges: in arrays, in structured content, in receipts and in the
targets of a forget request. One catalogue lists every such column, as
`0169_source_coverage` does for its own check. Every reference in it ends at a live row or at a
tombstone with a stated reason. Any other stops the import.

## The settle

Every step after the import does what the running Nora does with the same change, by calling the
release's own writer or rebuilder. The catch-up adds two rules only, because the release has no
pre-graph tables: it turns open reminders into intentions, and it silences the finished copy's timed
intentions. The order is fixed:

1. **Overlays.** The import silences the revocation triggers, so the claim, media and aggregate
   overlays are rebuilt by the release's own preparation code before anything reads them.
2. **Pre-graph disputes.** Each `profile_dispute` row recorded after the snapshot is listed, by the
   time the row was recorded, which is the snapshot's own boundary. The operator names the claims it
   reaches, and each keeps its kind: a dispute through `dispute`, a forget request through `forget`
   without deleting at once, and only when its author is a person the claim is about, as the
   `graph_dispute` tool does. Any other forget is counted as refused. The forget writer's own recount
   is left to the next step.
3. **Support.** Every live or awaiting claim's support is counted once by the release's tally
   (`SqlClaimSupport.rebuild`), after the writers above, and only here. It counts what a claim cites
   that is still live and visible, so a hidden message, a retired exchange and an expired item stop counting.
   The statistics are built before it, or it would count stays that the release withdraws and miss those
   that it brings back. The running Nora counts a claim again
   only when a hide or a forget reaches it; the catch-up can't find that set without comparing two
   databases, so it counts every claim. The report gives the number whose count changed.
4. **Reminders.** Every open intention of the finished copy that chooses its moment is revised to come
   up only with its subject, so a due stimulus already published for it can't be claimed. Then each
   open production reminder becomes one intention from its own row, owed to its requester, or to the
   person a retired id became, in its own room, named by the policy's room key that the delivery
   recheck compares: its words, and its schedule from the row's occurrence with the series' anchor,
   offset and the number that remain. Nothing is matched with the graph's intentions, which share no key with a
   reminder.
   - A reminder due by the stop, as production's clock reads it (a row's minute has started), or
     interrupted while it was sent, is listed. The operator
     rules it `sent` or `send`. One to send becomes a one-time intention; a series goes on from its first
     occurrence after the stop, and an interrupted one from the next row production already wrote.
   - A reminder whose room no unit holds is listed and blocks the settle until the policy is fixed, which
     means registering again.
   - Proactive bookings aren't carried, and are counted: nobody asked for them.
5. **Gap.** `mark_gap` raises the stimulus each arrival since the unit's backfill began would have had
   live: see [who works the gap](#who-works-the-gap).
6. **Search and readiness.** Search, receipt inputs and replay readiness are rebuilt by their own code.
   Each search row then takes its vector from the finished copy when the model is the one the candidate
   settings name and the input is the same, under the id that registration gave the row
   (`nora/memory/adapters/cutover_vectors.py`). A withdrawn row takes none. The report counts the
   vectors copied and, by reason, the rows left for the release's embedding worker.

The settle reads every list first and refuses before writing while one isn't ruled, when a ruling
answers no listed case or isn't `sent` or `send`, or when it names a claim its unit doesn't hold. It
marks the database in a transaction of its own when it starts, and refuses a database it has marked:
a failed settle is thrown away and the catch-up starts again from the restore.

A claim learned from a hidden message stays readable until reflection revises it, unless the person
it is about disputes it. That is the running Nora's rule ([claims](../design/cognition/claims.md)):
there is no automatic withdrawal cascade.

The release's clock makes due every occurrence that fell while it was down, as after any restart, so
a series that repeats more often than the window lasts comes due more than once at the start.

## Who works the gap

A gap arrival is found by its missing stimulus, not by its time and not by whether the finished copy had
registered it. Both of those miss something: the copy registered items that lie after the point where
the backfill ended, and an item can reach production late with an old time. One whose time is before
the unit's backfill began is the exception: it gets no stimulus, like any item that old.

Registration raises no stimulus. So the writers that a backfill window uses, with the same view of
Nora's own accounts and the release's configured wake rules, go once over every live item since the
unit's backfill began. They decide whether an item should wake a reflection: Nora's own messages, for
example, don't. An item that already has a
stimulus of its own, of whatever kind, is left alone. A media reading of a post is an arrival of its own,
so one that landed in the gap is raised for a post the backfill worked. An item whose clock runs ahead of
the stop is marked too. The gap is worked now, so a post removed at its source since, or of someone who
has opted out since, wakes nobody, and neither do its counts and states or the person's polls. A state
that removes a post is news of the removal and still wakes one.

The stimulus is the record of ownership, because one wake claims it. Each input is so worked by the
backfill or left for the live loop, never both and never neither.

Presence events are the exception. Production doesn't record the collection state they are proved by,
so none are made for the gap. The stays and trips of those days are there, and the report says which
days have no events.

Reflection never sends a message to a person, so working the gap late answers nobody twice.

## The command

`python -m nora.memory.adapters.cutover STEP` runs one step: `import`, `plan`, `settle` or `check`.
`plan` writes nothing and lists what waits for a ruling. It takes the policy, identity and wake rules
from the candidate settings, the result from the database URL those settings name, and the finished
copy from `CUTOVER_FINISHED_URL`. It refuses a result named `nora`, which is the live database's name,
one database given as both, the two given the wrong way round, and any step before the import. It
also refuses a requester or a disputing person that the identity settings don't know, by current or
former id: add the person, or the former id, and run it again. Someone unknown whose posts are stored
counts as opted out, so their posts in the gap wake nobody. The finished copy is opened read-only.

The operator's JSON holds what no file of production says. An unknown key or value is refused:

| key | holds |
|---|---|
| `stop` | when the last writer stopped, with its zone |
| `snapshot_at` | when the backfill's snapshot was taken, with its zone |
| `self_ids` | Nora's own account ids on each platform that has a message, every alias included |
| `unworked` | the exact number of unworked inputs accepted per unit |
| `due` | `sent` or `send` for each listed reminder |
| `disputes` | the claims each listed dispute or forget request reaches; an empty list when none |
| `backfill_began` | the start for a unit the finished copy has no cursor for, and only for such a unit |

Reports hold counts, and the lists hold ids only and stay on the host. Exit code 0 means that the
step finished and nothing waits.

## The checks

The checks read the result alone and write nothing; each is a count that must be zero.

- **Settle.** It ran to its end; one that stopped halfway fails here. A case without a ruling is
  refused as in the settle.
- **Database.** Every constraint left `NOT VALID`, which the import's rows bypassed, validates; the
  simulated clock is absent.
- **Withdrawals.** No hidden message is in search.
- **Speech.** No open intention that chooses its moment comes from anywhere but the settle, the settle's
  ones number what its plan owed, and no due stimulus from before the stop belongs to another open head.
- **Owners.** No wake is claimed, and a trial gap run, rolled back, raises nothing.
- **Evidence.** A trial count of every claim's support, rolled back, changes none. So the check runs
  after the last build of the statistics: a stay it withdrew or brought back would show here.
- **Statistics.** No live edge points at a stay, trip or other computed row that is registered as live and
  that the current build doesn't hold (`cited_only_in_old_builds`). A belief that cites one can't be
  read at all.

Production's own tables are checked by the runbook: its digest across the steps after registration,
and its count of rows and files against the production dump. A
rehearsal on production-sized data gives the time of each stage.

## Before the window

The whole sequence can be run against a dump while production serves, as often as wanted. Each run
starts again from nothing, so a failed one is thrown away and repeated.

The backfill can then resume, to work the days since the snapshot, on the import's result with the
finished copy's cursor, before the settle: the settle acts at the time of the stop, and the backfill
would walk through earlier days behind it. That copy becomes the finished copy for the next run. It is a paid run with its own approval, and needs the
file identity backend. Without it the live reflection loop works the whole gap after the cutover.

Registration reads the candidate policy, an offline Discord channel directory and, for managed
identity, a private Kratos and Keto restored from dumps of the same moment.
