---
class: design
subject: "the instruction, the tools per pass, and admission"
owns:
  - tool class: "what a tool's most visible effect touches, declared once with the tool; a pass holds classes, never a list of tools"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# The model's surface

The model's surface is what a pass shows the model and lets it call. It is
derived from the graph: the instruction states what each kind means, the
context is retrieval's prefetch, and the tools are retrieval plus one write
verb per basis the model may propose, and `graph_dispute`, which records a
person's request as an item.

## Instruction

- **Prelude**: Nora's purpose in this pass.
- **Objective**: the stages the pass runs and the few rules code cannot
  enforce.
- **Guidance**: each offered tool's own short guidance, injected only when the
  tool is offered, so the instruction follows the actual surface.
- **Context**: declared blocks assembled by context assembly; every block
  carries what its judgement turns on — time, who, and what would close it.

## Tools

| tool | stage | writes |
|---|---|---|
| read tools: **graph_search** (text, vectors and exact terms over the scope), **graph_read** (a row and its neighbourhood), the transcript (the words as written and who wrote them, over a room's whole history), domain timeline queries (`location_query`, `activity_query`, `social_read`), live reads (`location_read`, `activity_read`), media and permitted outside reads (`social_fetch`, `social_search`, public web) | orient, decide | nothing |
| **graph_propose** | orient, study's learn and grade | entities, claims, edges (inferred); lessons are claims about Nora's practice; a grade is a claim about the graded row, citing its later evidence |
| **graph_commit** | decide | intentions (committed): open, revise, drop, and close — a close names the `closing_evidence` its condition requires ([graph](graph.md)), and observe's compute writes the closed-by edge; a deadline ending is never proposed, study's verify writes it |
| **graph_dispute** | act, on request | nothing directly: records a dispute or forget request as an item, which hides or flags the claim ([claims](claims.md)) |
| **message_send** | act | nothing; delivery is recorded by observe |
| **act tools**: effects (music, a document, the computer, permitted social actions `social_engage`, `social_relation` and `social_publish`) and delegations (a sub-agent job, or a service job such as a video) | act | nothing; each passes the [act envelope](acts.md) and its outcome is recorded by observe |

`graph_dispute` is offered on called passes only. A proactive pass works on
the [documents](../documents/lifecycle.md) of its destination, under the
intention it carries out. A lookup refused at the call limit supplies
no result, even when earlier calls to the same tool succeeded.

**What reflection holds.** A shared unit's reflection looks with everything an
engagement pass looks with: every read tool, and Nora's own computer and
browser. It holds nothing a person would notice or use: those classes belong to
the engagement loop, and reflection reaches them by committing an intention.

- A lookup whose answer depends on the room takes the room's name as she is
  shown it; a call without a known room is refused, never guessed.
- Work on her computer answers the pass alone and is never reported to a room.
  When the computer is busy the pass is told so and nothing is left queued.
- The graph tools are loaded from the start; the rest are listed in the
  catalogue and loaded when she wants them.
- A direct room's reflection holds the same looks, within what that room may
  read: its own documents, the unit's shared ones its person may read, the public
  web, and no lookup reported to its subject. An outside query from it carries only the minimum public
  question ([boundaries](boundaries.md#egress)). It holds no workspace.

**Names.** Every tool Nora defines is named `<domain>_<verb>` from one
canonical table, with no exemptions and no aliases; a tool a framework vends
under its own fixed name is outside the rule ([ADR 0042](../../adr/0042-every-tool-name-is-canonical.md)).
A transcript read can name another room in the same group. Place reads
resolve either a name or coordinates. Music controls play, read, update and cancel.

`message_send` delivers text, media or a reaction; text may carry a
[card](../web/cards.md). The send that ends a turn may carry a
[handoff note](loop.md#what-a-pass-leaves), which is recorded and never sent. With no destination it
uses the calling room and ends the turn once the send settles, unless further
work was declared. When she finishes an answer someone is owed and does not send
it, code makes that call with exactly her words. The call is her act like any
other, under the same guards and records, and its id says that code made it.
Where the call cannot run or the platform refuses it, recovery delivers the
words over that same calling-room route, and never repeats a send in doubt. Naming
another room invokes the relay permit and disclosure guard. The relay is
attributed to the asker and leaves an answer owed in the calling room. A turn
opened by a relay may answer locally but cannot name a relay destination.

`draft_create` proposes the words instead of sending them: a
[draft](../web/cards.md#drafts) that only its asker reads and approves. `offer_create`
puts an [offer](../web/cards.md#offers) to named people and opens the intention that
waits for their picks, under the one it is about. A draft belongs to who asked for it, so only a
pass that answers somebody holds it. An offer may also be Nora's own idea: on a
proactive pass it opens nothing new, and the intention being delivered then waits for the picks.

The domain is the subject the tool works on; every tool that reads or writes
graph rows has the domain `graph`, whichever pass offers it. A name says what
the tool is, never which store or legacy subsystem serves it.

## Tool classes

A tool declares one class, by the most visible thing it can do, and each pass
declares the classes it holds. A tool without a class is offered to no pass.
The class is the one place that decides this; no list of tools per pass stands
beside it.

| class | touches | called | proactive | wake |
|---|---|---|---|---|
| **look** | nothing; a lookup its platform reports to its subject is declared so by its adapter and refused unless a person asked | yes | yes | yes |
| **workspace** | her own computer, browser and files | yes | yes | yes |
| **shared work** | what a room keeps: creating, revising, archiving, restoring and removing [documents](../documents/lifecycle.md); sharing one with the unit only when a person asks | yes | yes | no |
| **noticed** | people, at once: a message, reaction, image, exported file, music, a social action | yes | as each tool's permits allow unasked; music and poll votes never | no |
| **delegation** | work that reports later: a sub-agent job, a service job such as a video, or stopping a queued computer task | yes | yes, for something [she wants to do](cycle.md#initiative); it reports to her intention | no |
| **people** | who someone is; a person's dispute; turning off [recognition](../media/recognition.md) of one's own face | on the asker's own authority | no | no |
| **administration** | who is admitted, which rooms she is in, or a room itself | only a marked [administration request](../identity/administration.md), which then holds this class and the reply alone | no | no |
| **graph** | the graph, through admission | below | below | below |

- A class says what a pass may hold. A tool's own permits still apply inside
  it, so holding a tool never grants what its area refuses.
- A live pass holds the looks that answer quickly. The rest is a [call
  request](../voice/live-call.md#call-requests), whose called pass holds only what nobody but the
  caller would notice.
- A review pass holds only looks at its graded rows and its grades.
- A replayed pass is offered the same tools as a live one and told the same about
  what a proactive pass could do in each room. Its graph writes land on the copy.
  A look answers as of the replayed instant; what cannot, and every act outside
  the graph, answers `unavailable` and does nothing. A tool says of itself that
  it can answer as of an instant, so a new one is listed and unanswered until it does.

## Surface per pass

| pass | reads | graph_propose | graph_commit | message_send |
|---|---|---|---|---|
| called | yes | no | only what the reply promises | yes |
| proactive | yes | no | only revising, closing or dropping the intention it delivers | yes |
| live | the quick ones | no | no | no; she speaks |
| wake | yes, and her own computer and browser | yes | yes, and the [answers](loop.md#what-a-pass-leaves) it owes | no |
| review (the judge) | the graded rows and their later evidence | grades only | no | no |

The engagement loop never proposes understanding; the reflection loop writes
it from the recorded passes and their [leftovers](loop.md#what-a-pass-leaves).
A proactive pass may revise, move, close or drop only the intention being
delivered, so a delivery never creates another delivery. A wake's answer names
the rows written for the deed or dismisses it with a reason; a dismissal is an
item of the wake's pass and changes no claim or intention.

## Admission

Admission is the check at saving of [the note card](write-engine.md#the-note-card). It compares facts about rows and never judges what a
text says. A proposal ends in one of three ways:

| | when |
|---|---|
| **saved** | its links are good |
| **saved, put right** | its links are good and its form was not: code corrects what follows from the rows and says what it changed |
| **not saved** | a link is not good, or there is nothing that can be read as a note card |

**A link is good** when the row is in this unit and the pass was shown or read it, and, for a row that is replaced or ended,
when it is the latest version and still open. An entity a block presents counts as shown even when nothing is known about it
yet. What a pass may not do at all, such as changing a plan while it speaks, is its [class](#tool-classes) and its
[surface](#surface-per-pass), and no property of the card.

**Form is put right wherever the rows decide it**:

- a link between rows that its type cannot join becomes the type that can;
- a belief cited as evidence becomes what was drawn on, and its own sources count;
- *told* without a person's own words behind it becomes *deduced*;
- a belief with nothing behind it but Nora's own words is marked so, and [supports](claims.md) nothing;
- a plan for which no time was given becomes one for when it comes up.

Where two readings are left, such as a weekday that is not that date's, or a time was given that cannot be read, it is not
saved, and the answer says which. A promised alarm is never dropped as a matter of form.

- **The answer always names what to do**, and also tells of a plan where it could not be said as things are.
- **A part may ask for more, by facts alone**: a [lesson](learning.md) its number of verdicts or a person's correction, a grade its later
  evidence, a [learned skill](learning.md#learned-skills) its deeds and its own check. Each stands in that part's page with its reason.
- Provenance, the pass, model, instruction and trace, is stamped by code.
- Valid siblings are saved independently. A store failure whose commit state is uncertain is unavailable, never proof that
  nothing was written.

## Reasoning and authority

- Told, deduced, induced and abduced are different promises; a routine or
  frequency rests on an aggregate, and an abduced value leaves as a question.
- Nora's own words ground only that she said them, and a deed or a handoff note
  only what she did or decided.
