---
class: design
subject: "one read semantics for prefetch, read tools and the queries of Nora's API"
owns:
  - walk: "going from several rows at once along their edges, the nearest first, and bringing back what was reached together with the way that led there"
  - nearness: "how strongly the graph joins a row to where a walk started; it says what is looked at first and never that it matters"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
---

# Retrieval

Retrieval is the [query engine](query-engine.md)'s read behind prefetch, every
graph read tool and the graph queries of [Nora's API](../api/contracts.md#reading):
scope first, resolve what is asked once, find seeds, walk edges, load current rows.
A read starts at its anchors and grows outward; it never starts from
everything it may see.

## Steps

| step | actor | does |
|---|---|---|
| **scope** | code | fixes, once for the read's snapshot, the unit, room, persons and exposure the read may see, as conditions every later step applies; it enumerates no rows |
| **resolve** | model | turns "that image", "we", "back then" into a reference with handles, time constraints and what stays ambiguous; a query of the API has no such step |
| **seed** | code | resolves the read's anchors and exact references by key, then searches text and vectors through the [search index](storage.md#access), and scans the scope for the terms the read names as exact; each hit is resolved along its revision chain to its current revision, inside the scope |
| **walk** | code | follows edges from all seeds together ([the walk](#the-walk)) by endpoint and type, checking each edge and endpoint against the scope, bounded in rows, edges and working time |
| **load** | code | reads each selected row's content and evidence handles from its table |
| **return** | code | a subgraph, derived rows first, each row reduced to what its judgement turns on (below), with the read's coverage |

Its users differ in who chooses the anchors: code for prefetch, the model for a read
tool, the caller for a query of the API. All return the same shape.

**A query of the API** reads under the [member authority](query-engine.md#authority), which
for an MCP client is narrowed by [what may leave](../api/clients.md#mcp) before anything is
searched. Its seeds are the caller's `words`, the holdings it names by id, or both, taken as
given inside one unit: no model resolves or rewrites the question. Every other step is the
same. A named row outside the scope reads as one that does not exist. Such a query finds by words
alone, and looks for, weighs and ranks them only in what its answer may show of a row, so it confirms
no masked coordinate and no text that is withheld. A row and a link count towards its bounds only
once they are admitted, so a bound tells of nothing kept back.

## The walk

A list answers what is asked. A walk also finds what nobody asked for, because ways that start apart can meet.

- **It starts from two sides at once**: from what is going on, and from what the graph holds of Nora's mind: her open intentions, what
  others owe, the wants that grew and what she expects. What lies between the two is where something can be done. A query of
  the API starts from what it names alone. Her
  [first wants](cycle.md#where-her-wants-come-from) are doctrine and start no walk; with them she reads what it brings.
- **It starts from, passes and ends at any entity**: a person, a place, a project, a game, a matter. A way from one place by a dish to
  another place needs nobody on it.
- **What belongs here is direct, indirect or related**: something names it, several hints together point to it, or it is joined to what
  was found that way. This is no mechanism, it is what a graph is.
- **The nearest comes first, never ring by ring.** A way through something with few edges says more than one through a person who is
  joined to everything; several ways to one row bring it nearer; a rare hint says more than one that fits every day.
- **Time makes things fade and cuts nothing off.** What mattered for a day is far within days, a talk within months, and what comes again is near again. What is
  open, wanted or still holds does not fade.
- **It has no fixed number of steps or days.** What bounds it is the work one walk may do; whoever needs more walks again from where
  they are.
- **Everything is worked out within the reader's own scope**, how busy a row is too, so no nearness and no gap tells of something kept
  back. Edges are counted only up to a bound: beyond it a row is simply busy.
- **Each row comes back with the way that led to it**, by the kinds of its edges, and the walk says what it left out. The way is the
  reason: "the photo" is a word, "asked for after both dinners" is a thought.

| who | decides |
|---|---|
| **[Clearance](../system/read-path.md)** | what is there at all for this reader |
| **code** | what is near, by one rule for every kind of row and every reader, set by measuring |
| **Nora**, or the caller of a query | what matters, and whether and from where to walk on |

**What the ways mean is not computed.** That two people never met and both like the same thing, or that something comes after every
dinner, is there for Nora to see, and [emerges](emergence.md) from true edges and good ways.

## What the index holds

A read searches what Nora can answer from, never the raw record row by row.

| indexed | by text | by vector |
|---|---|---|
| claims, entities, intentions | their content and names, a claim's [title and value](claims.md#the-label) apart from its content | their content |
| conversation, as [exchanges](observation.md#aggregates) | who said what, in order | the exchange's text |
| other computed episodes: stays, trips, co-locations, outings | who, where and when | that text |
| visual media items: images, stickers, GIFs, video | the [shared reading summary](../media/comprehension.md#one-read-three-levels-of-detail), including any coverage caveat | the bytes, in the same space as text; a GIF or video by frames sampled from it |
| what Nora did, as [deeds](observation.md#deeds), never their handoff notes | that text | that text |
| other items that are not conversation: social posts, fetched pages | their text | their text |

- A single message is evidence, not a search row: a read reaches it through
  the `cites` edge of the exchange or claim that answered, for a quote or its
  author. A voice note's words reach search inside its exchange; audio has no
  vector of its own.
- A tool call and its result are evidence too, never search rows: a read
  reaches them through the deed that folds them, or as later evidence about what
  a claim is about. It shows how the call ended first, at a bounded
  length: short in a search, longer where a reflection takes up what the pass did.
- A text query and a picture land in one vector space, so "the noodles photo"
  can find an image nobody described.
- An index entry belongs to one graph row and carries that row's scope. The
  same bytes seen in two rooms are two media items with two entries; the vector
  may be computed once, but each entry is admitted only under its own row's
  scope. Forget, hide and retention remove a row's text and vector entries with
  the row.
- A graph read's exact-term coverage is over the conversation's exchanges,
  which hold every message confirmed to have reached the room ([observation](observation.md#aggregates)),
  and over the understood rows. The words as written and who wrote them are the
  transcript tools' read ([surface](surface.md#tools)): a query-engine read of
  the message tables, not retrieval.

## Worked example

A room of two, made up for illustration. The raw input arrives as items:

| item | content |
|---|---|
| m1 | Ana, Fri 19:02: 「聽日行山？」 |
| m2 | Ana, Fri 19:02: 「獅子山」 |
| m3 | Ben, Fri 19:20: 「ok 8點」 |

On Friday, observe derives an exchange and a wake reads it:

| row | basis | content | edges |
|---|---|---|---|
| x1 exchange | computed | m1–m3, Ana and Ben, Fri 19:02–19:20 | cites m1, m2, m3; about Ana, Ben |
| e1 entity | inferred | place: Lion Rock (獅子山) | |
| c1 claim | inferred, told, high | Ana and Ben plan to hike Lion Rock on Saturday at 08:00 | cites x1; about Ana, Ben, e1 |

On Saturday nobody writes in the room. Each wake sees what was recorded by
then and what earlier wakes wrote:

| time | recorded | the wake writes |
|---|---|---|
| 08:02 | presence events a1 (Ben's stay began, 07:55) and a2 (Ana's stay began, 08:02) at Lion Rock Park, emitted from the collector's fixes; Ana's arrival a2 is a [stimulus](observation.md#stimuli). Computed from them: stays s1 and s2, and co-location k1 (Ana and Ben, since 08:02), which cites a1 and a2 and rides as context. | links s1, s2 and k1 to e1; c3, inferred, abduced, high: Ana and Ben are at Lion Rock together, as planned; cites k1; draws on c1 |
| 09:10 | Ana's story i1, tagged Lion Rock, from the social collector: a new stimulus | prefetch from Ana reaches c1, k1 and c3; links i1 to e1; revises c3 to cite i1 too |
| 10:40 | Ben's photo, media item p1, in the room | c2, inferred, abduced, high: p1 shows a summit trig point with the harbour behind; cites p1. Revises c3 to "they reached the summit", drawing on c2 as well |
| 11:30 | presence events for both stays ending wake a pass; s1, s2 and k1 close | revises c3: they hiked Lion Rock on Saturday, 07:55–11:30 |

Presence carries the claim; the photo's reading is a premise c3 draws on, not
evidence, since a claim never cites a claim. The wakes never talk to each
other: the graph is where their work meets, and "search before creating" keeps
one Lion Rock and one hike. Without presence, c3 would rest on the story and
the photo's reading alone, at lower confidence.

The index then holds x1, e1, c1, c2, c3, s1, s2, k1, i1 and p1 (by its bytes),
never m1–m3 or a raw location fix. Asked 「上個月行咗邊座山？」 ("which hill did
we hike last month?"), a read seeds c3, c1 and e1 by text and vector, and p1 by
vector, then walks one hop. It returns, derived first: c3 citing k1 and i1, c1,
e1, then p1 as the photo's handle. Without reflection, the same read could only
return x1: a transcript, not an answer.

## Prefetch anchors

Prefetch brings back the [area](cycle.md#the-area) the pass's input lands in: near by link, by meaning
and by time. Each occasion declares its anchors and bounds ([context](context.md)). The
anchors follow from the pass's input ([loop](loop.md#passes)):

- **called, proactive, wake**: the input, its room, its people and every other entity code can tell that it names, the
  open intentions they touch, the most recently settled ones and the entities the
  presentations need. A wake on a verdict adds the earlier verdicts of the same
  class; a wake on a pass's [leftovers](loop.md#what-a-pass-leaves) anchors
  that pass's items. A claimed post, place change or chat picture or video also anchors the
  stays and co-locations that began nearest before it, and the co-locations' members.
  A wake also anchors each of its people's most confident home places and
  workplaces current in its window, a few of each kind, never an unlabeled place
  and never a co-location member's; any other place is reached by search.
- **wake, in parts**: each claimed change is an anchor of its own, and what the changes share makes them
  a [gathering](reflection.md#gather). Its area is searched by the meaning and the words of what came in; what has neither, such as an
  arrival, by its people, place and time. Each talk, picture and post is a question of its own, because one
  vector of four things means none of them. It asks with the vector the index already holds of it as it stood at the clock, so a
  wake waits for no embedding; one that has none asks by its words alone, and the read says so. The questions come after
  the wake's own read, with a part of the time that is left. Each step of them reads by itself and has a share of that time: whatever
  happens in one, the wake keeps what it read and what the other steps found, and is told which one failed. What was found is shown
  as it stands when it is loaded, a thing that was renamed or joined to another as what it is now. The nearest notes and
  intentions they find lead on to the talks, pictures and posts these cite, one step and no further. What several searches agree on comes
  first, and no question outweighs another. What they find takes at most half the places the anchors left, those of what the walk
  reached last. Beside it, and in no row's place, the **entities** near to what came in are shown, no people among them, the nearest with
  what their newest notes are called. They have a search of their own, however far and however old they are: a name is no text, and a
  thing is not of a day. They are shown so that a note can name what is there already. [Looking around](reflection.md#looking-around) starts from a view of how
  things stand and not from a search, and what is taken up from it is an anchor like any other.
- **what is in mind** in each of these: every open intention, and everything others owe, that names somebody, something, a place or a day
  that is here now is brought whatever else is; no promise waits for a lucky walk.
- **review**: the rows due for verification or grading and a bounded window
  of later evidence about each.

Declared bounds are ceilings, never targets: a read may stop short of them.

## Cost

Retrieval runs on the engine's cost and past-time rules
([query engine](query-engine.md#cost)): its anchors, candidates,
frontier edges, evidence rows, returned rows and time are its budget.
A step that is full names its limit, and one out of time what it did not read
([more is not unread](query-engine.md#more-is-not-unread)).

## Rules

- A boundary is applied before the search; filtering after a global search is
  not a boundary.
- **What a claim is about ranks before what it mentions.** Among the claims a query's
  words match, one matched by its title or its attribute's value comes first: a long
  content mentions many things in passing. These parts can also bring in a claim whose
  content does not hold the words. They remove no match, and exact-term
  coverage stays over the content. An instance turns this on.
- **A rare word says more than a common one.** The words of a query are weighed by how few rows
  hold them, and a long row counts for less than a short one with the same words. So the words of a
  whole talk find the earlier talk about the same thing. How rare a word is, is counted in
  talks alone, those the readers are told whatever else is known: a row that is kept back shifts no
  order, no weight and nothing of what is found. Where nobody said anything yet, all words weigh alike.
  What a row must hold to be found is measured by the rarest word that was said in those talks. One that nobody said, such as a
  pair of characters that only the cutting of a text without spaces made, adds to a score and hides nothing.
- **Words and meaning find different things, and both are always asked.** What prefetch starts from
  is joined by rank, so neither takes every place; a search names what meaning alone found as near.
- **In an answer what is found leaves places for what links lead to**, and each step of a walk leaves some for the next; what
  one does not use the others get. Each row gives its newest link before any gives its second, whatever their kind, and a message
  comes as its talk. Every other read takes the nearest first.
- A search score is not the probability that something is true, and never
  outranks a row's current revision.
- A claim is returned with the newest items about its subject recorded after
  it was asserted, inside the read's time window and bounded in total across
  the read, so a fresh direct statement beats stale understanding before
  reflection has revised it. Newer items left unexamined are a limit of the read.
  A query of the API returns the rows its walk reached, each with its time, and looks for no newer items.
- Raw location fixes are never indexed; presence events and computed episodes
  such as stays and trips are the read surface.
- Structural edges support evidence lookup; a person is never a fan-out to
  everything they wrote.
- Current content comes from the row's table, so stale index text cannot
  revive a retired claim.
- A failed read returns unavailable, never nothing found.
- A read marks rows the pass was already shown and states how many were new;
  repeats are metadata, never a status.
- **Derived before raw.** Claims, entities and aggregates come before the
  items they cite. When a read names a query or exact terms, a derived row
  answers only by matching them; being linked to a scoping anchor answers only
  a read that names nothing else. One found by meaning alone comes back marked so: it is offered as
  near and not claimed as an answer, and whoever asked judges it. Items stand in only when no derived row answers, and the read says
  so. Rows containing an exact term are never suppressed: they are returned or
  counted after the derived rows. Newer items about a returned claim's subject
  still come with it (above).
- **A row carries what its judgement turns on, and nothing else:** its
  content, who it concerns and how (author, depicted, participant), when it
  happened as a calendar time, and one short handle that every graph read and
  write tool resolves inside the pass. An open intention also carries what
  would close or end it. A recurring intention shows the last elapsed and next
  future times against the pass clock. Delivery for the elapsed occurrence
  depends on scoped act outcomes and stays unknown without proof. A situation
  claim carries its staleness. A verdict carries
  the intention it settled, by content and handle, and the witness that closed
  it, if any: an outcome without its subject teaches nothing. They are read with
  the verdict under the same scope, never copied into it. Basis,
  confidence, assertion time, state and edges appear only when they differ
  from an observed, live item's defaults: an inferred claim shows its
  reasoning and confidence, a retired row its state. A store name is never
  shown, and a full row id only to a caller of the API, who walks on from it.
- **Coverage is measured, not assumed.** A read that names exact terms scans
  its whole scope for them. It is complete when the scan finished within its
  budget and every row containing a term was returned or counted, so "nothing
  in scope says X" is a result the model can report. It is partial when the
  scan stopped at a bound or a matching row was dropped. Ranked text and
  vector candidates that fill the returned slots decide what is shown, never
  coverage. A read that names no exact terms claims no coverage: finding
  nothing close is not "nothing says X". The read states the window it
  searched.
- **A time is a question without words**, as a person or a kind is. It lists what is remembered of
  it, of every kind unless one is named: what was told or done in it, a talk or a stay that ran
  into or out of it, and a plan on its own day, whenever it was told and also while that day is
  still to come. A plan is not listed between its telling and its day. The kinds take turns, so many
  claims never hide what was said and done, and a list that was cut says so.
- **What may not be told takes no place.** Every search, by exact words, by likeness or by time, says
  only what it looks for and in which order. One piece of code takes the rows: it asks the one check
  about them in that order until the places are full, so a row it leaves out neither pushes another
  out nor counts as more. A new way to search takes its rows there too.
- **A word is found as a word.** Text that does not part its words holds one wherever its letters
  stand; a word of parted letters is never found inside another.
- **Whoever is in a room that a read may use can be asked for by name**, in a private chat as in a
  pass for the whole unit. Anybody else is unknown to it.
- **A profile reads the claims about its entity**, never every item about it,
  so an entity with no claims has an empty, complete profile. Reading an
  entity's neighbourhood, such as the exchanges and play sessions about a
  game, walks its `about` edges under the read's bounds.
- **Profiles, a room's situations, lessons and learned skills each have places of their
  own**, so many situations never push out what lasts. Within one kind the subjects and
  the parts of a claim take turns, a fact coming round twice as often because it holds
  however old it is, and only the block whose claims did not all fit names that limit.
