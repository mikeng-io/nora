---
class: design
subject: "basis and scope, the planes, the five kinds, intentions, edges and presentations"
owns:
  - basis: "the first axis of every row and edge, how it is proven (authored, observed, computed, inferred or committed), which decides who may write it and how it is checked"
  - scope: "the second axis of every row and edge, who it concerns and where it may be read or go: unit, origin room, persons, lineage and exposure"
  - entity: "an anchor row for a person, room, unit or Nora, an acquaintance, or for a thing people deal with, such as a place, project, course, game, topic or kept thing, computed when code resolves it and inferred when its identity is judged"
  - item: "an observed row of something that happened, appended once and never edited"
  - aggregate: "a computed row derived over items, such as a computed episode, rollup, count, baseline, verdict or track record, recomputed and never edited"
  - claim: "an inferred row, a belief about an entity or relation, supported or contradicted by the observed and computed rows it cites"
  - intention: "a committed row of what Nora has committed to, open until a recorded outcome closes it or it is dropped"
  - reasoning: "how an inferred row was reached, told, deduced, induced or abduced, held at low, medium or high confidence"
  - lineage: "the source restrictions a derived row inherits from what it cites, deciding which rooms may be shown it and checked when context is assembled"
  - presentation: "a read over rows assembled for an occasion, such as a profile, intentions and situations, lessons or likes, which nothing writes"
  - intentions and situations: "Nora's current position in a room: what she holds open, owes and has on offer, what was recently settled and the open situations, read from intentions and claims"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# The graph

## Rows, edges and two axes

The Cognitive Graph is rows and the typed edges between them. Every row and
every edge carries two axes and nothing else classifies it:

- **basis** — how the row is proven, which decides who may write it and how it
  is checked;
- **scope** — who the row concerns and where it may be read or go.

What the row says is its kind and content. Whether it is a belief or a
commitment, curated or raw, operator-facing or room-facing, is answered by
basis or scope, never by a third axis.

## Basis

| basis | means | proven by | written by |
|---|---|---|---|
| **authored** | a human wrote it | the file is the truth | the operator; it lives outside the graph as doctrine and configuration |
| **observed** | it happened | the recorded row is the proof | code, at intake |
| **computed** | code derived it from observed or computed rows | re-deriving it gives the same result | code |
| **inferred** | Nora judges it to be so | never proven; supported or contradicted by what it cites | the model proposes, code admits |
| **committed** | Nora decided it | its own admitted write is the proof that she decided; its outcome is proven by an observed row | the model proposes, code admits |

An **inferred** row carries how it was reached and how strongly it is held:

- **told** (someone said it), **deduced** (it follows necessarily),
  **induced** (it generalises several instances) or **abduced** (it is the best
  explanation);
- confidence **low**, **medium** or **high**.

An abduced value leaves Nora as a question, never as a settled fact. A frequency or routine rests on a computed aggregate, not
on one memorable item. A perception reading — what an image, voice note or video shows — is inferred. Nora's own words are
observed as her act; they ground only that she said them.

**Citation rules.** An inferred row cites only observed or computed rows; a
claim may *guide* a search for another, but it never supports it. A computed
row derives only from observed or computed rows, and from the conditions and
rests-on edges of the intentions it evaluates; never from a claim's content.
A committed row may rest on rows of any basis, because resting is what makes
its reasons reconsiderable.

**Edges take a basis by the same rule.** An edge recorded with an item (carries) is observed; an edge code derives (closed by, at,
part of) is computed; an edge Nora judges (draws on) is inferred; an edge from her own decision (rests on, serves) is committed.

Three edge families never stand in for each other:

| edge | from → to | is evidence |
|---|---|---|
| **cites** | a row → the observed or computed rows it rests on | yes, the only evidence |
| **about** | a row → what it concerns: an entity, an episode, a matter | no: an index for retrieval |
| **draws on** | a claim or intention → another claim or intention | no: context or premise |

An `about` edge is a retrieval index. It is computed with the row it indexes when code derives it from that row's identity
pointers, and inferred when the model declares a subject: with a new row, or later in orient's link from an existing item or
exchange to a row that already exists. Each stage's basis rule governs the row and its evidential and premise edges (`cites`,
`draws on`, `rests on`, `serves`).

**Support and dependency stay apart.** `cites` is evidential support: it gives a claim its strength and must trace to observed
or computed rows. `draws on` is inferential dependency: claim B built on claim A's premise. It is recorded so revision can
follow the chain, and it adds no strength. When a row is revised, retired or contradicted, every claim that draws on it and
every intention that rests on it is due for reconsideration.

**The graph is only as good as its edges to every kind of entity.** Where all end at people and rooms, no matter leads to another.

- **What a row names is an edge and not only a word or a field**, for every source alike: a talk, a picture, a post, a game, a
  stay. What names it for certain, such as a game or a saved place, code joins; what people or a picture name, Nora joins with
  `about`, once it is particular or comes again.
- **Two edges say where an episode lies, and code derives both**: **at**, from an episode to its place, and **part of**, from a
  talk, a picture or an episode to the larger episode it lies in, by who and when. Each carries the limits of both its ends
  and is made again with its episode, so none outlives it.
- **What one thing has to do with another is a claim about both**: that the question about the photo came of the dinner, or that
  two delays have one cause. It is short, cites what shows it, can be wrong, and is a step of the [walk](retrieval.md#the-walk)
  like any row.

The edge vocabulary is closed and reviewed: each type names its legal endpoint kinds. A new meaning is a reviewed edge type, never a
new store.

## Scope

- **unit** — the outer read boundary. A row is read only inside its unit. Each Nora
  has one **primary** unit, the people she mainly serves; other units are **affiliates**,
  each still its own boundary. A person's DM with
  Nora happens in their sealed [direct room](../identity/direct-messages.md) of her
  primary unit.
- **origin room** — where the row was established, which governs where it may render and where
  an act about it lands. A row records it as the full room, platform and id, when it is written.
  A row reflection writes takes its room and limits from everything it cites, rests on, draws
  on or serves, and names at least one source. A person, room, unit, Nora or source pointer
  entity identifies what a row is about and supplies no evidence. Evidence from multiple rooms,
  or only from roomless sources, gives the row no origin room. DM evidence keeps its DM. An
  intention that delivers names its destination room.
- **persons** — the people it concerns, by id.
- **lineage** — the restrictions inherited from its sources: what a
  row may be rendered as, where, and to whom. Exposure always inherits. For
  DM-origin evidence the raw items and every row citing them stay with the DM's
  holder ([boundaries](boundaries.md)).
- **exposure** — **external** (may reach a room through the guards), **location** (may reach rooms with
  location enabled, internal elsewhere), **internal** (a working note of Nora's, on no page but for the account
  of a [deed](observation.md#deeds) on a [thread](../web/threads.md#who-sees-a-thread), never to [MCP](../api/clients.md#mcp)), or **operator** (Nora never reads it).

A boundary is drawn by scope, never by a filter applied inside it.

## Planes every row carries

| plane | holds |
|---|---|
| identity | the row's id and its kind |
| provenance | the writer, the occasion, the pass, the trace, the model, and the revisions in force: code, instruction and skill, configuration, identity and policy |
| time | when it occurred, when it was asserted, and the span it is valid for |
| revision | the revision it replaces; a stale base is refused, never overwritten |
| evidence | its edges to what it cites or rests on |
| lifecycle | its state in its kind's lifecycle |

Provenance is stamped by code, never written by the model. Replay and restore
evaluate a row under the revisions recorded with it, or return unavailable.
A correction adds a
revision or a retirement; it never erases the history that made the earlier
row inspectable.

## Five kinds

| kind | basis | is | lifecycle |
|---|---|---|---|
| **entity** | computed when code resolves it; inferred when its identity is judged | an anchor: a person, room, unit or Nora, an [acquaintance](acquaintances.md), or a thing people deal with, such as a place, a project, a client, a course, a game, a topic or a [kept thing](../media/recognition.md#in-the-graph) | admitted, merged, retired |
| **item** | observed | something that happened: a message, link, reaction, online-status change, presence event (a stay or trip began or ended), fetched page, watch result, tool outcome, Nora's own send | append-only |
| **aggregate** | computed | a derivation over items: computed episodes (exchanges, deeds, stays, trips, co-locations, outings), rollups, counts and baselines, verdicts, track records, support tallies | recomputed, never edited |
| **claim** | inferred | a belief about an entity or a relation | revised, retired, or ended by its valid-to time |
| **intention** | committed | what Nora has committed to | open, then closed by an outcome or dropped |

Registered [identities](../identity/README.md), rooms, units and Nora have code-resolved pointers to their identity and
[resource](../identity/resources.md) records; no model proposes, merges or retires those canonical records. Each unit has its own
graph pointer to a canonical identity, preserving that unit's disclosure boundary. A sender code cannot resolve stays unresolved on
the item. Other entities are inferred and exist only as endpoints of admitted, evidenced edges: a new inferred entity cites the
items or exchanges naming it, takes its limits from them, and is admitted with the first claim or edge that needs it; an
[acquaintance](acquaintances.md) always with a claim. The exception is a thing a platform names by a stable key (a game's, a track's
or a saved place's id), which code resolves when an item carries that key. A chat mention links to that entity by an inferred
`about` edge; a judged sameness is a claim, never a merge of the code-resolved entity. A graph entity or inferred same-as claim
never establishes account ownership.

### Intentions

An intention's **content** is one plain sentence: what Nora means to do and why. She writes
it when she decides and revises it when the decision changes; an intention without one is
refused. Its conditions say when it ends, never what it is for. The sentence records her
decision and is evidence of nothing else.

An intention names its **owner** (Nora, or the person whose request she holds)
and who it is **owed to**, and has one of two **forms**:

- **achieve** — closes when its **done-when** condition is met by the recorded
  witness its form requires (the conditions table below);
- **maintain** — holds while its **holds-while** condition stays true, is
  reviewed at its **review time**, and advances through child achieve
  intentions that serve it.

Either form carries:

- **drop-when** — the condition under which it is abandoned;
- **rests-on** — the claims, lessons and aggregates it depends on; when one of
  them is revised, the intention is due for reconsideration;
- **serves** — the parent intention a child advances;
- **watches** — for a maintain intention, the outside sources code polls on its
  behalf while it holds ([agenda](../agenda/README.md#watches)), each an entity
  with a **source reference** an intake adapter can poll; admission refuses others;
- **event** — when and where it takes place, if she was told ([agenda](../agenda/README.md#an-event));
- **delivery** — *choose a moment*, re-judged at delivery, or *when it comes
  up*, raised only in a natural opening. A chosen moment has a [delivery
  trigger](../agenda/README.md#delivery-triggers): a time, a typed condition, or an
  item match: an item family, the entity it is about, its kind and fields equal to
  a value or present, such as a person arriving. Moving it is a revision citing its evidence;
- **closed-by** — the item or aggregate that ended it, and its outcome.

**Outcomes.** An achieve intention ends with a verdict: **achieved** (its done-when was
met), **dropped** (its drop-when was met), **leaked** (its time passed with
neither, while every source that could have closed it was healthy) or
**unknown** (its time passed and a source it depended on was not healthy, or nobody answered).
An outage is never a leak.

- A recurring series ends achieved only when every occurrence has its own fulfilling
  delivery whose outcome is done. Silence, an uncertain or failed send, or a heads-up
  leaves it owed, and such a series ends leaked or unknown at its window. A **repeating
  look**, such as a daily price check, owes nothing while silent: its first such delivery ends it.

A maintain intention ends **ceased** (its holds-while was observed false) or
**dropped** (its drop-when was met); its watches stop when it ends. While its
condition cannot be evaluated because a source is unhealthy, it stays open: its
review is unavailable and writes nothing. It has no verdict of its own: its
track record is its children's verdicts.

**Conditions** are one of a closed set of forms, each evaluated by code to
true, false or unknown; what somebody said only once a pass has named it. The
form decides the witness and who writes the ending:

| what it waits for | form | closing witness | written by |
|---|---|---|---|
| Nora's own work done, spoken or silent | item match on her act, naming the operation and target that fulfil it | that act's outcome item reporting done | observe's compute |
| a person's response, such as accepting a suggestion | a named item of theirs | the person's explicit item: the acceptance, the pick, the confirmation | observe's compute, once a pass names the item |
| a state reached | predicate over an aggregate or current head, such as a poll having a winner or an [offer](../web/cards.md#offers) being answered by everyone asked | the aggregate revision that meets it | observe's compute |
| time passing | deadline | the clock instant, with the health of the sources it depended on | study's verify; no closed-by edge |
| that Nora says it when it comes up | her own delivery | her message that said it | observe's compute, once a pass names it |
| nothing code can evaluate | untyped | a person's later message | observe's compute, once a pass names it; else study's verify, at its deadline |

**An answer is named, never matched by its words.** Nobody can predict how a
person will say yes. Only an achieve intention waits this way, and its condition
names just the person and the room. The pass that reads the answer proposes the
close and names that item as the witness; code derives the closed-by edge only
if that person wrote it, in that room, after the intention was opened, and it
still stands. Whether it says yes is Nora's reading; that they said it is
observed. A no is a drop citing the item. Nothing else ends the wait, so such an
intention carries a deadline, and one nobody answers ends unknown: silence is no answer.
What Nora said in passing and what is untyped are named the same way: a message sent after the intention was opened, that closes no other. Her own word shows only that she said it, so it never closes an untyped one.

**The reading that would reopen this**: sampled closes whose named item does not
say yes; then an independent judge confirms the answer before the verdict counts.

**A person may stop what is owed to them,** and an
[alert](../agenda/README.md#delivery-triggers) about them. Whatever its drop-when says, the
intention, achieve or maintain, also drops on that person's explicit
[stop](../web/threads.md#what-a-person-can-do), an item of theirs that names it. Code writes
the ending with it, unread for meaning; it wakes no pass, and ordinary ones read the verdict.

**A deadline never achieves.** Time passing is not the promised thing done: a
deadline may be a drop-when or the end of an intention's window, never its
done-when. When a **drop-when** deadline passes, the intention is dropped. When
the **window** of a typed achieve intention ends with neither its done-when nor
its drop-when met, it is leaked — or unknown, if a source it depended on was
unhealthy or it waited for a person's answer. Untyped and maintain intentions keep their own endings below.

A condition in none of these forms is **untyped** and never closes by itself. An untyped achieve intention must carry a
deadline; when it passes, the intention ends unknown, never leaked. An untyped maintain intention
must carry a deadline in its drop-when; each review keeps or drops it
explicitly, and at the deadline it ends dropped; a typed one carries such a deadline too. Untyped conditions are counted as loose.

An intention has at most one scheduled delivery at a time, and every delivery
passes the unit-wide arbitration in [the loops](loop.md). An intention grants
no delivery authority: whatever it leads to still passes the fire path, the
disclosure rules and the cap on unsolicited proposals.

## Presentations

A presentation is a read over rows, assembled for an occasion. Nothing writes a
presentation.

- **profile** — the claims about one entity, in the parts [claims](claims.md)
  defines. A room's or unit's profile is its culture; Nora's is how she has
  come across.
- **Intentions and situations** — Nora's current position in a room: what she holds open, owes
  and has on offer, what was recently settled and how, her newest deeds, and the open
  [situations](claims.md#situations). A settled intention shows its content, what it rested
  on, its ending and what closed it; they are bounded by count,
  newest first, never by age. It reads intentions and the reflection loop's claims,
  showing each situation claim's age and how many items arrived since, or that they
  are more than a talk holds, so a stale claim reads as stale. Nothing writes it.
- **lessons** — the claims about Nora's own practice in a unit; its learned
  skills render in the [skill catalogue](../agent/skills.md), not here.
- **likes** — the claims about what people enjoy, for a fixed destination
  audience.

## The existing names, in these kinds

| name | is |
|---|---|
| Record | items |
| Rollup, computed episode | aggregates |
| memory-graph entity and relation | entity; claim, or an observed or computed edge |
| note (an open matter) | achieve intention |
| memo (a settled matter) | a closed intention, kept with its verdict |
| commitment | achieve intention owed to a person |
| decision of Nora's own | intention whose deliberation recorded the options; "reopen if" is a rests-on condition |
| reminder | the scheduled delivery of an intention |
| event, a gathering | an item once it happens; before it, a claim about the plan, and the event of Nora's intention for her own part |
| topic | entity, with the claims about it |
| live thread | its state is a claim with a valid-to time; its question is an achieve intention |
| Character, culture | profile presentation |
| lesson | claim about Nora's practice |
| learned skill | claim about how Nora gets one kind of result, in a unit |
| Intentions and situations, Register | presentations over intentions and claims |
| assess report, tension | aggregate or claim with operator exposure |
