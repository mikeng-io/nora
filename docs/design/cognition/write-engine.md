---
class: design
subject: "how the graph is written: the store part every writer uses, and the write engine for what Nora proposes and people ask"
owns:
  - graph engine: "the two sides of the one way to the graph: the query engine reads it, and what is written goes through the store part, over one schema, one boundary and one set of rules for forgetting"
  - store part: "the one place that writes a graph row and its edges: identity, scope, edge check, revision, order of locks and what is told to the reflection loop; called by every writer inside its own transaction"
  - write engine: "what stands above the store part for whoever may be refused: it checks what Nora proposes and what people ask, and answers in the form of the query engine"
  - note card: "the one form of everything Nora writes: code fills in who may know it and when it is from, both read from its links; Nora links what it is from and writes what, how sure and why"
  - write context: "who writes, on whose authority, in which unit and place, and what they were shown; minted by code and never widened by the writer"
area: cognition
links:
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/storage.md, rel: uses}
  - {to: docs/design/cognition/surface.md, rel: uses}
  - {to: docs/design/system/read-path.md, rel: uses}
---

# Write engine

Every read of the graph goes through the [query engine](query-engine.md). Every write goes through **one store part**, and
what may be refused passes the **write engine** first. The examples are invented.

```mermaid
flowchart LR
    accTitle: How the graph is written and read
    accDescr: What happened and what code computes is written by the store part at once, in the writer's own transaction. What Nora proposes and what people ask passes the write engine, which asks Clearance, and then the same store part. Reads go through Clearance, the query engine and the guard.

    S["what happened<br>messages, places, pictures, games"] --> P
    C["what code computes<br>evenings, talks, endings"] --> P
    N["what Nora proposes<br>beliefs, links, promises"] --> W
    H["what people ask<br>forget, dispute, stop, change"] --> W
    W{{"WRITE ENGINE<br>may it, and does it hold?"}} --> P["STORE PART<br>identity, scope, edges,<br>revision, order of locks"]
    P --> G[("the graph")]
    G --> Q{{"QUERY ENGINE"}} --> A["Nora, pages, calls"]
    CL["Clearance"] -.-> W
    CL -.-> Q
```

## The note card

Everything Nora writes, a belief, a plan, a lesson or a note to itself, is one note card.

| | filled in by | read from | invented example |
|---|---|---|---|
| **who** may know it | code | the people of its sources, as [Clearance](../system/read-path.md) counts them when it is asked | Ben, May and Tom, who are in that chat |
| **when** | code | its sources; for a plan also the time to come that Nora gave | Thursday 14:10 |
| **from what** | Nora links, code checks the link | the rows it was shown | Ben's message |
| **what** | Nora | | dinner is on Friday at seven |
| **how** sure, and **why** it matters | Nora | | Ben said so; May still has to book |

Two checks stand on it, and neither reads what, how or why:

- **Saving asks whether the links are good**: each row it names is there and Nora was shown it, and a row it replaces is the
  latest version.
- **Speaking asks whether everybody there is among who**: [Clearance](../system/read-path.md#before-something-leaves), asked about
  each source with the people of that moment. What a unit or a person chose, such as telling at work or sharing where they
  are, decides who is among them and is no check of its own.

What follows from the card needs no rule beside it:

- **Several sources**: those who may know all of them.
- **No source**: of a belief it is not saved, for nothing shows it; anything else is told to nobody.
- **A plan** is a card with a time to come. Without one it has no alarm and may come up when it fits.
- **A password** is like anything else that was said: who decides.
- **What a pass keeps of its own work**, a note to itself, a draft, an act and its outcome, has for sources its room and all that the
  pass was shown.

**What code cannot see is a source that was used and not linked.** A pass in a room has that room added by code. One that thinks a
whole unit over has only what it links, so naming its sources is part of its instruction and is measured, never guessed from
words that look alike.

## Why two layers

| | what happened, what code computes | what Nora proposes, what people ask |
|---|---|---|
| **can it be refused?** | no: it happened, or it follows | yes, with a reason, so that it can be put right |
| **needs** | to be written at once and in the same form | its links checked |
| **asks who is there** | no; it carries the place it came from, and [Clearance](../system/read-path.md) asks when it is read | no; who may know it is asked when it is said. The writer is only told where it could not be said now |
| **goes through** | the store part | the write engine, then the store part |

One gate for both would make a message wait for lists of people, or let a proposal pass as a fact.

## The store part

- **It writes a row, its place in the registry and its edges together or not at all**, inside the transaction of whoever calls it.
  Nothing is written now and made a graph row later.
- **It knows the form**: which [edge](graph.md#rows-edges-and-two-axes) may join which kinds, on which basis, and that both ends are in the same unit.
- **It takes scope from what a row rests on**, and never widens it. A row without a source is open to nobody.
- **There is one order in which anything is locked**, and a graph row is locked only here, so two writers never wait for each other.
- **What is written twice is there once**, so a source may send again and code may rebuild.
- **It notes for the [reflection loop](observation.md#stimuli)** what has changed for whoever rests on it.

## The write engine

It has the contract of the read side, so whoever knows one knows the other:

| | [query engine](query-engine.md#requests) | write engine |
|---|---|---|
| **who asks** | a read context, minted by code | a write context, minted by code |
| **what is asked** | operations | actions: add, join, revise, end, forget |
| **what it is about** | rows and edges, by the same ids, kinds and states | the same |
| **who may know** | Clearance | Clearance |
| **the answer** | ok, partial or unavailable, with the cause | written, refused with the reason, or unavailable |

- **What Nora proposes passes [admission](surface.md#admission)**, which is the first check of [the note card](#the-note-card). What a person asks passes the checks of its
  own: [forget and dispute](claims.md#disputes-deletion-and-decay), [stop](graph.md#intentions), [change](boundaries.md#scope).
- **What belongs together is one group and stands or falls as one**; groups beside each other do not wait for one another.
- **It says only what the writer may know.** Whether something is there already, has changed or was refused is answered within the
  writer's own clearance; what lies outside reads as not there.
- **A write that could not be confirmed is unavailable**, never taken as nothing written.

## Clearance on the way in

- **What it may rest on**: only what the writer's own read was cleared for. What was told in a private chat never becomes the ground of
  something in a group, but for a matter of a room that somebody [asked in private to change](boundaries.md#scope).
- **Who may know it later**: it keeps every source that shaped it, also one it does not quote. A writer can keep it to fewer people and
  never open it to more.
- **A plan for a room in which somebody may not know it is saved**, and its writer is told so at once. When it comes due it is asked
  about, and while that holds it is not said. It is asked about again only when the plan, the people of that room or what they chose has changed,
  never by the clock, and it ends with its window like any other, so reflection hears of it once.

## What keeps it one

- **Code that writes a graph table without the store part fails the build**, as reading outside the query engine does. Who still does is
  on a list that gets shorter.
- A writer that moves here loses its own rules in the same change.

## Why this shape

- **Each source with its own way of writing** had to know the registry, scope, edges and locks for itself. Each got some of it right, and
  what it left out was seen by nobody.
- **A gate that judged the text**, for likeness, tone, length, secrets or its fit with a rule, was much code and nearly none of
  the refusals. It mistook a harmless question for a leak because Nora had noted the same words.
- **A graph database** walks edges faster and makes none that nobody made, and would be a second store to keep in step.

**The reading that would reopen this**: something that happened needs to be refused and put right; something told to who may not know it because a source was not linked, more than once in ordinary use; or the store part needs to know which
source is calling it.
