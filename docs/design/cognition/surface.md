---
class: design
subject: "the instruction, the tools per pass, and admission"
owns: []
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
| read tools: **graph_search** (text, vectors and exact terms over the scope), **graph_read** (a row and its neighbourhood), the transcript (the words as written and who wrote them, over a room's whole history), media and permitted outside reads | orient, decide | nothing |
| **graph_propose** | orient, study's learn and grade | entities, claims, edges (inferred); lessons are claims about Nora's practice; a grade is a claim about the graded row, citing its later evidence |
| **graph_commit** | decide | intentions (committed): open, revise, drop, and close — a close names the witness its condition's form requires ([graph](graph.md)), and observe's compute writes the closed-by edge; a deadline ending is never proposed, study's verify writes it |
| **graph_dispute** | act, on request | nothing directly: records a dispute or forget request as an item, which hides or flags the claim ([claims](claims.md)) |
| **message_send** | act | nothing; delivery is recorded by observe |
| **act tools**: effects (music, a document, the computer) and delegations (a sub-agent job) | act | nothing; each passes the [act envelope](acts.md) and its outcome is recorded by observe |

`graph_dispute` is offered on called and ambient passes, never on reflection.

**What reflection holds.** A shared unit's reflection looks with everything an
engagement pass looks with: every read tool, and Nora's own computer and
browser. It holds no tool a person would notice: nothing that sends, publishes,
plays, edits a member or hands work to a sub-agent, and no lookup that tells
someone they were looked at.

- A lookup whose answer depends on the room takes the room's name as she is
  shown it; a call without a known room is refused, never guessed.
- Work on her computer answers the pass alone and is never reported to a room.
  When the computer is busy the pass is told so and nothing is left queued.
- The graph tools are loaded from the start; the rest are listed in the
  catalogue and loaded when she wants them.
- A direct room's reflection holds the graph tools alone.

**Names.** Every tool Nora defines is named `<domain>_<verb>` from one
canonical table, with no exemptions and no aliases; a tool a framework vends
under its own fixed name is outside the rule ([ADR 0042](../../adr/0042-every-tool-name-is-canonical.md)).
A transcript read can name another room in the same group. Place reads
resolve either a name or coordinates. Music controls play, read, update and cancel.

`message_send` delivers text, media or a reaction. With no destination it
uses the calling room and ends the turn once the send settles, unless further
work was declared. Recovered prose uses that same calling-room route. Naming
another room invokes the relay permit and disclosure guard. The relay is
attributed to the asker and leaves an answer owed in the calling room. A turn
opened by a relay may answer locally but cannot name a relay destination.

The domain is the subject the tool works on; every tool that reads or writes
graph rows has the domain `graph`, whichever pass offers it. A name says what
the tool is, never which store or legacy subsystem serves it.

## Surface per pass

| pass | reads | graph_propose | graph_commit | message_send |
|---|---|---|---|---|
| called, ambient | yes | no | only what the reply promises | yes |
| proactive | yes | no | only revising the intention it delivers | yes |
| debrief, closing every engagement pass | its pass's items and the open intentions | no | yes, as its structured output; after a proactive pass, no new delivery | no |
| wake | yes, and her own computer and browser | yes | yes | no |
| wake, over history | yes | yes, never lessons | no | no |
| review (the judge) | the graded rows and their later evidence | grades only | no | no |

The engagement loop never proposes understanding; the reflection loop writes
it from the recorded passes. A proactive pass and its debrief may revise or
move only the intention being delivered, so a delivery never creates another
delivery. The debrief has no tools: its output is a list of `graph_commit`
operations, admitted exactly as the tool's would be.

## Admission

Every write passes code before its table:

- its citations resolve to rows the pass was shown or read, and every chain
  ends in observed or computed rows;
- an entity a block presents counts as shown even when nothing is known about
  it yet, so a first claim can be linked to the person it concerns;
- kind, edge type, endpoints and lifecycle transition are legal;
- reasoning and confidence are representable, and nothing inferred is promoted
  to told;
- its scope narrows but never widens beyond its evidence, except the DM-origin
  rule in [lineage](graph.md);
- credential and doctrine protections run before storage, and the content
  checks too when their operating mode enables them ([boundaries](boundaries.md));
- a lesson also passes the independent doctrine check, the citation floor and
  the unit's lesson budget;
- provenance — pass, model, instruction, trace — is stamped by code.

A refusal returns a typed reason so the model can repair the proposal. Valid
siblings are admitted independently. A store failure whose commit state is
uncertain is unavailable, never proof that nothing was written.

## Reasoning and authority

- Told, deduced, induced and abduced are different promises; a routine or
  frequency rests on an aggregate, and an abduced value leaves as a question.
- Nora's own words ground only that she said them.
