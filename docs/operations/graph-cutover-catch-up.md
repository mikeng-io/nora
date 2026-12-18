---
class: operations
subject: how the cutover catch-up merges production's later changes into the finished copy and proves it
owns:
  - "merge base: the state of production that the finished copy already contains, kept so a change by production can be told from a change by the backfill"
  - "catch-up round: one merge of everything production changed since the merge base, after which that production copy becomes the next merge base"
links:
  - {to: docs/operations/graph-cutover.md, rel: uses}
  - {to: docs/design/cognition/storage.md, rel: uses}
tracked_by: "GitHub issue #518"
---

# Graph cutover catch-up

[Graph cutover](graph-cutover.md#the-catch-up) states what a cutover catch-up must carry and when it
is proved. This page states how it does that.

The catch-up is a three-way merge, like a merge of two branches. Three databases at one schema are
compared row by row:

| database | what it is | written |
|---|---|---|
| base | production as the finished copy last took it | never |
| production copy | production now, restored from a dump | only by its own migration |
| finished copy | the base, plus the graph and everything the backfill added | by the merge |

What differs between base and production copy is what production changed. What differs between base
and finished copy is what the backfill changed. The merge applies the first to the finished copy and
leaves the second alone. It never connects to the running production database: it reads a dump.

## Why the finished copy is the side that is kept

The other direction starts from production's last state and imports the graph into it. Raw rows would
then be right without a merge. It is rejected for three reasons:

- every stored row would be registered inside the window, and full registration is the longest stage
  there is, while this direction registers only the rows that changed;
- deletions and revocations would still have to reach the imported graph;
- reminders, the owner of each arriving input and the outward-work check would be the same work.

What that direction gives for free, a production record that is right by construction, this one earns
by the [proof](#the-proof).

## One schema first

The finished copy is converted to head once, before the first round. Each production copy, and the
base, is migrated to head as a private copy with the migrations the release carries. So:

- rows are compared only between equal schemas, with each rename done by the migration that owns it;
- one source revision, the release's, runs every step: merge, registration, backfill and finalize;
- tables the migrations rename, such as the pre-graph `entity`, land in their `legacy_*` names;
- a production copy that holds graph rows after its migration stops the round, because production
  without a graph cannot have them.

## Rounds

A catch-up round can run as often as wanted while production serves. The last one runs in the window,
from the stopped database, and is the only one whose result is installed.

1. Dump production, restore the dump beside the finished copy and migrate that restore.
2. Work on a copy of the finished copy. A failed round is thrown away with its copy, never resumed
   or repaired, and running it again from the same inputs gives the same result.
3. Merge, register the arrivals, settle reminders, then run the proof. Registration reads the
   candidate policy, an offline Discord channel directory and, for managed identity, a private Kratos
   and Keto restored from dumps of the same moment.
4. Accept the result. The production copy becomes the next merge base.

Between rounds the backfill can resume to the new end. It is a paid run and has its own approval.
Each round leaves less for the next, so the window pays only for the last hours.

The first merge base is the dump the finished copy was made from, and it is kept until the cutover is
accepted. If it is lost, the base is the finished copy with every version undone that the backfill
recorded in `row_history`. A table without history then cannot tell who changed a row, and each
difference in it needs the operator's ruling.

## Ids

Both sides take new numbers from the same sequences, so one number can mean two rows. Before the
first round, every numbered row that the finished copy added to a shared table moves above a fixed
line that production's numbers stay far below, together with every column and history image that
names it. The sequences of the finished copy then continue above the line.

Production's rows always arrive with their own ids and can't meet one of ours, in any later round.

Graph ids don't move. An item's graph id comes from its table and production's own key. An
aggregate's comes from its content key and unit. So a claim's evidence still points at the same thing
after the row behind it is replaced. The one case where a moved number would change a graph id is an
item row that the backfill itself added to a production table. No wake can write one, and finding one
stops the round.

## One rule per table

Every table belongs to exactly one class. The classes come from the registers the code already keeps
(`nora/memory/domain/registration.py`, `nora/infra/sql/history.py`), and a table in none of them
stops the round before anything is written.

| class | tables | rule |
|---|---|---|
| production's alone | identity (`managed_*`), queues and work (`bridge_*`, jobs, music, summons), documents, pre-graph memory, sessions, revisions, operating state | the result equals the production copy exactly; a row or change of ours stops the round |
| items | messages, edits, reactions, deletions, pages, social items, platform observations | production's columns come from production, graph columns stay ours; arrivals are registered |
| aggregates | presence, rollups, heads of platform objects | a changed row is replaced in every unit and registered again under the same graph id |
| source readings | `source_health` | arrivals are added and placed in their units; expired ones go the way retention takes them |
| shared caches and logs | fetched media records, stickers, geocodes, tool calls | joined by key; production's row wins, ours stays only where production has none |
| graph | registry, claims, entities, intentions, edges, stimuli, verdicts and their claims | production has none; changed only through registration, revocation and the reminder rule |
| history | `row_history` | merged by row, as below |
| derived | search, exchanges, media items, revocation overlays, replay readiness | never merged; rebuilt by their own code after the rest |

When both sides changed the same production column of the same row, production's value is kept and the
row is listed under its rule with both changes named. Nothing is overwritten without a line in the
report.

**History** is written, not recorded again. The history trigger is off for the merge, because it would
stamp every arriving version with the time of the merge. Production's later versions arrive with their
own times and ids. Where a row is registered, its chain is joined in time order: each version carries
production's columns as they were then, and the graph columns as they were then. Every row ends with
exactly one open version, equal to the row.

## Deletions and revocations

Each one goes through the code that does it in the running Nora (`nora/infra/sql/item_retention.py`),
never through a plain delete, and is recorded with production's own time.

| in production | effect on the graph |
|---|---|
| hidden: someone withdrew it | it leaves every read, and a claim that rested on it is withdrawn with it |
| gone, and older than its retention | its registry entry becomes a tombstone and the lost coverage is recorded; what was learned from it stands |
| gone, and younger than its retention | listed for the operator, who says whether it expired or was withdrawn |
| an opt-out, a lost membership or a revoked account | the current policy and identity decide every read, and media and rollups are revoked by their own code |

Deletions run before arrivals, so nothing that is gone is ever registered or searchable in between.

## Reminders

Production delivers from `reminders`, the release only from `intention`. The merge leaves exactly one
open intention for each open reminder, and silences every other one that could speak by itself.

| production's reminder | what the finished copy holds | result |
|---|---|---|
| open and not yet due | exactly one open intention with the same unit, room, person, due minute and recurrence | that intention is kept; it has the evidence |
| open and not yet due | none | one is created from the reminder, its id derived from the reminder's, its series continuing at the same occurrence |
| open and not yet due | several | the operator chooses; the round does not finish |
| delivered, cancelled or failed | an open intention that matches it | that intention is ended, with the reminder's outcome and time |
| interrupted while being sent, or already due at the stop | any | listed for the operator: it may or may not have reached the room, and finalize would close it unsent |
| none | an open intention that chooses its moment, by time or by condition | it stays open and known, but is changed to come up only when the subject does |

The last row is what keeps a model's reading of an old conversation from messaging someone after the
cutover. Nothing the backfill decided can start a conversation unless production held the same
promise. The change goes through the graph's own revision, so the earlier wording stays in history.

Open work of the pre-graph loop that the release no longer reads, such as a wake Nora set for herself,
stays in its table and is counted in the report. It isn't turned into anything.

## Who works the gap

Each arriving input gets its stimulus in the same transaction that registers it, from the writers the
running Nora uses. The stimulus is the record of ownership: it is unclaimed until one wake takes it,
and raising it twice changes nothing. So every input has exactly one owner:

- a wake of the resumed backfill, if one runs before the window;
- otherwise the live reflection loop, after the cutover.

This follows the rows that arrived, not a range of time. A message that reached production late, with
a time the backfill had already passed, is an arrival like any other.

Reflection only reads and writes the graph, so working the gap late never answers a message twice.

## Files

The report compares every object key and file path that the finished copy names
(`nora/infra/sql/blob_refs.py` lists the columns) with a listing of production's storage. A cache row
of ours whose file isn't there is dropped. Any other missing file stops the round.

## The proof

The proof is a separate pass. It reads the finished result, the production copy and the base, and
nothing the merge wrote about itself. It passes only when:

- every row of every production table in the production copy is identical in the result, or is named
  by one rule, with a count per table and rule;
- every row in the result that production doesn't have belongs to the graph, to an allowed shared
  table or to a copy of a production row for another unit;
- every claim, intention, edge, entity, verdict and stimulus of the finished copy is still there and
  unchanged, or is named by a deletion, a revocation or the reminder rule;
- everything in the result that can reach a person has its production counterpart, one to one;
- every arrival is registered in each unit that may see it, and has its stimulus;
- every history chain is whole, every foreign key holds and every sequence is past its highest id;
- the identity tables agree with the `kratos` and `keto` databases.

Exit code 0 means all of it. The report holds counts, table names and rule names, never content. The
lists that need a ruling hold ids only and stay on the host.

Generated data proves the code: a pair of databases with every table filled, each rule exercised, and
one planted fault per line above that the proof must catch. A rehearsal on production-sized data
proves the installation, and gives the time and disk use of each stage.

## What stops a round

An unknown table, a change of ours in a table that is production's alone, an item row the backfill
added, two matches for one reminder, a missing file, a production copy with graph rows, or any line of
the proof. A stopped round changes nothing: production still runs, and the finished copy and the base
are as they were.
