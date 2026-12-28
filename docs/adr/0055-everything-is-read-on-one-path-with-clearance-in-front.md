---
class: adr
subject: Everything Nora holds is read on one path, with Clearance in front of the search and asked again after it
owns: []
---

# 0055 · Everything is read on one path, with Clearance in front

- **Status:** accepted (operator, 2026-12-28); the same day Decision 5 was withdrawn for location and saved places,
  by the condition that reopens it, and Decision 4 made general: where somebody is counts as said by them in their groups
  ([principle 12](../design/principles.md))
- **Date:** 2026-12-28
- **Reverses, in part:** [0030](0030-content-filters-are-disabled-by-default-and-reversible.md), for the
  location audience and unknown people alone. Its other content checks stay off by default.
- **Index:** DEC-347, not enforced until built

## Context

The [golden principles](../design/principles.md) say who may know what, and that no feature answers it for
itself. An audit of the whole code against them found the graph's own reads asking one check, and about a dozen
other parts deciding for themselves: pages, documents, location, play, media, posts, saved places, the
computer's work, relays.

They erred both ways. A person asked Nora in private about an evening they had spent with others: a tool gave the
address, and the note of what took place was withheld as if it did not exist, because it also rested on
where the others were. On the installation most people were kept from 8 to 19 of every hundred notes that the
principles let them have. No leak was found among what could be counted there, though the code allows several.

[0030](0030-content-filters-are-disabled-by-default-and-reversible.md) had switched off the location audience
and the check for unknown people together with the filters on phone numbers and coordinates. So a tool told
where somebody was in a group with location off, or before a stranger, where a note was refused.

## Decision

1. **One [read path](../design/system/read-path.md).** Whoever asks names the readers. **Clearance** turns them into what
   those may be shown. The graph query engine searches only within it. Every other store keeps its own
   adapter, which takes a clearance to open.
2. **Clearance is a part of its own, before the engine**, and knows no database. The engine knows no rule.
3. **It is asked again after the search**, record by record, as a guard that should never find anything, and
   once more before something leaves for another place.
4. **In a private chat location is on for what its person could be told in one of their groups.**
5. **One guest Nora does not know closes location, play and saved places in that group**, whether content
   checks are on or off.
6. **Going around the path fails the build.**

## Consequences

- A chat, a call and a page give one person one answer about one record.
- A new way to search, or a new store, brings no rule of its own.
- **Worse: a single unregistered guest closes location, play and saved places in that group for everybody** for as
  long as they are there. Until then such a group was served.
- **Worse: every read pays for the second asking**, and a fault it finds makes the answer *partial*.
- **Worse: until every part has moved, two ways stand side by side.** Each part drops its own rule in the change
  that moves it.

## Rejected

- **Repairing each finding where it was found.** The next part would drift again.
- **Only filtering what a search returns.** What may not be shown would push out what may, and *nothing found* would
  be untrue.
- **One query engine for every store, and one closed list of every limit.** Both were in the first text. Each repair of it broke
  another case, because a live position is not searched like a graph and each part has limits of its own. A part may be stricter, never
  more open.
- **A rule product, or row security in the database alone.** Twelve rules that are the same for every unit need
  no language of their own, and the database cannot judge a provider's live answer or a message about to leave.
- **Keeping unknown people allowed for location.** The operator chose the stricter rule, knowing its price.

Reopen the fifth decision if groups are often closed because of people nobody will register.
