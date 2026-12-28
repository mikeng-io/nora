---
class: design
subject: "the write engine every change of the graph goes through: who may write what, the actions, the checks, and what one write does"
owns:
  - graph engine: "the two sides of the one way to the graph: the query engine reads it and the write engine changes it, over one schema, one boundary and one set of rules for forgetting"
  - write engine: "the one component every change of the graph goes through, whoever makes it; it checks, writes and tells who has to know, and judges no meaning"
  - write context: "who writes, on whose authority, in which unit and place, and what they were shown; minted by code and never widened by the writer"
area: cognition
links:
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/links.md, rel: uses}
  - {to: docs/design/system/read-path.md, rel: uses}
---

# Write engine

Every read of the graph goes through the [query engine](query-engine.md). Every change goes through the **write engine**:
what a source brings, what code computes, what Nora understands and promises, and what a person or the operator puts
right. Together they are the **graph engine**. The examples are invented.

```mermaid
flowchart LR
    accTitle: The graph engine
    accDescr: Sources, computing, Nora's two loops, and people hand actions to the write engine. Clearance says what they may rest on and who may know the result. The engine writes to the graph and tells the search index and the reflection loop. Reads go through Clearance, the query engine and the guard.

    S["sources<br>messages, places, pictures, games"] --> W
    C["what code computes<br>evenings, talks, endings"] --> W
    N["Nora<br>beliefs, links, promises"] --> W
    H["people, the operator<br>forget, put right"] --> W
    W{{"WRITE ENGINE<br>add · link · change · end · forget"}} --> G[("the graph<br>points and links")]
    CL["Clearance"] -. "what it may rest on,<br>who may know it" .-> W
    W -. "what is new" .-> R["search · what wakes her"]
    G --> Q{{"QUERY ENGINE<br>open · search · walk · compare"}}
    CL -. "what may be seen" .-> Q
    Q --> A["Nora · pages · calls"]
```

## The same contract as reading

Both sides are asked in the same way, so whoever knows one knows the other:

| | [query engine](query-engine.md#requests) | write engine |
|---|---|---|
| **who asks** | a read context, minted by code | a write context, minted by code |
| **what is asked** | operations, several in one request | actions, several in one request |
| **what it is about** | points and links, by the same ids, kinds and times | the same |
| **who may know** | Clearance, before | Clearance, before |
| **what it sees** | one state of the graph for the whole request | the same, and the one it changes |
| **how much** | a bound, and it says when it stopped there | the same |
| **the answer** | ok, partial or unavailable, with the cause | the same for each group: written, refused with the reason, or unavailable |
| **checked again** | the guard, on what was found | the store, on what was written |

- **What is written reads the same afterwards**: there is no form that only the writer knows.
- **There is one list of kinds, links and states**, and both sides take it from there.
- **They share the contract and not the work**: neither calls the other to do its own part, and a fault in one stops only
  that one.

## The actions

There are five, for everybody:

| action | does | among friends | at work |
|---|---|---|---|
| **add** | a new point | the dinner; that Ana likes noodles | the release; that Tom writes the draft |
| **link** | joins two points by one of the [kinds](links.md#the-kinds-of-links) | the photo talk came of the dinner | the notes are part of the release |
| **change** | a new revision of what is held; the old one stays readable | the dinner moved to Saturday | the date moved |
| **end** | it is over, or was wrong, and how it came out | the photo was sent | the review is done |
| **forget** | hides at once what was asked to be forgotten, in the [way it is kept](storage.md#retention-and-forgetting); what rested on it is weighed again and never withdrawn by itself | Ana wants a story gone | a page was withdrawn |

**What only makes sense together is one group.** A dinner with who was there and where stands or falls as one; a note beside
it with a fault is refused alone and takes nothing else with it.

## Who may write what

| writer | may | never |
|---|---|---|
| **a source** | add what it observed, and the links it names for certain | say what it means |
| **computing** | add and rebuild what follows from events: talks, evenings, stays, verdicts, and their links | read a belief to do so |
| **the reflection loop** | add, link, change and end beliefs, things, wants and intentions; end links of hers | change what was observed or computed |
| **a conversation** | what its reply promises; on a delivery of Nora's own, move or end the intention it delivers | understand on the side |
| **a person** | ask to forget, dispute, stop what is owed to them, and [change a matter](boundaries.md#scope) of a room they are in | change what others said |
| **the clock and the judge** | end what is due, and grade | add an understanding |
| **the operator** | the same as Nora, and repairs, each of which can be taken back | leave no trace of it |

Each writer hands over a **write context**, minted by code: who it is, its unit and place, which pass or source, and what
it was shown. This is the same rule as [each stage writing only its own basis](loop.md#oodas), held in one place.

## The checks

| check | asks | when it fails |
|---|---|---|
| **form** | is this kind of point or link allowed between these two, for this writer? | refused, with what would be allowed |
| **ground** | was the writer shown everything it names, and does what it believes end in something that happened? | refused |
| **known already** | is this thing, matter or link there already? | a sure one is joined to what is held; one that is only like it is shown to the writer, who says the same or apart |
| **up to date** | is what it changes still as the writer saw it? | refused, with how it stands now |
| **[Clearance](../system/read-path.md)** | see below | refused, or kept to fewer people |
| **protection** | credentials, doctrine, and the [content checks](boundaries.md#egress) that are on | refused |

- **What Nora proposes is checked for all of them; that is [admission](surface.md#admission).** What a source or a computation brings
  needs no proof that it happened, and is checked for form, known already and Clearance like everything else.
- **A refusal says why and what would do**, so that the writer can put it right.
- **It knows and says only what the writer may know.** Whether something is there already, whether it has changed and why a write was
  refused are answered within the writer's own clearance. What lies outside reads as not there, so two that are the same may stand
  beside each other, and [stay apart](acquaintances.md#how-one-is-held).
- **The engine judges no meaning.** That the photo came of the dinner is Nora's to say; that a talk can come of an evening is
  the engine's to know.

## Clearance on the way in

Clearance is asked on both sides, and it is the same one part. On the way out it says what these readers may see. On the way
in it says two things:

- **What it may rest on.** A writer can name only what its own read was cleared for. What was told in a private chat cannot
  become the ground of something that belongs to a group. The one exception is a room's own matter that somebody
  [asked in private to change](boundaries.md#scope): the matter keeps the people it had.
- **Who may know it later.** What is written keeps every source that shaped it, also one it does not quote, and is for those
  who may know all of them. A writer can keep it to fewer people and never open it to more.

**What a source brings needs no list of people to be written.** It carries the place it came from; who is there is asked
when it is read. So a list that cannot be read never holds up a message.

**A link has sources of its own.** Ana and the clinic may both be known to everybody, and that Ana goes there may not.

The [guard](../system/read-path.md#the-guard) checks what was found once more before it is shown. The write side has its
counterpart: what is stored without a source is a fault, is reported and is shown to nobody.

## One write

Everything belonging to one write happens together or not at all: the points and links, their place in the registry, the
earlier revision, and the note of what search and the reflection loop still have to take up. So nothing is ever half joined, and
nothing waits for them.

- **The same thing written twice is there once.** A source that sends again changes nothing.
- **There is one order in which anything is locked**, for the engine and for whoever still writes beside it, so two writers never
  wait for each other.
- **What a write touches is told to the [reflection loop](observation.md#stimuli)** by the engine alone; what is due by the clock is the
  clock's to tell. What only arranges, such as joining and naming, wakes nothing.
- **A write that could not be confirmed is unavailable**, never taken as nothing written.
- **Every write can be found again by who made it and why**, and a repair can be taken back.

## What stays outside

- **Taking in.** Words, pictures and raw positions are kept where they arrive, first and by themselves, also when
  everything else stands still. The engine makes points of them right after, and catches up on what it missed.
- **Work over everything**, such as a rebuild or a restore: a declared job, which uses the same engine in larger steps.
- **Reading.** A writer that has to look something up asks the query engine.

## What keeps it one

- **Code that changes a graph table outside the engine fails the build**, as reading outside the query engine does. Whoever
  still does is on a list that can only get shorter.
- **One table of cases** is asked of every writer: the same content from a room, from a private chat and from both.
- **A writer that moves here loses its own rules in the same change.**

## Why this shape

- **One engine with two sides**, and not one component: reading is about who may see it and what it costs, writing about what it
  rests on and what it changes. They share the boundary, the kinds and forgetting.
- **Each source with its own way of writing** had to know links, sources, revisions, search and waking for itself. Each got
  some of it right, and what it left out was seen by nobody.
- **Admission for everybody as it is**, which asks of a message what proves it, would refuse the world for lack of evidence.
- **A graph database** brings links that are walked faster. It brings none that nobody made, and a second store to keep in
  step with the words and pictures.

**The reading that would reopen this**: taking in messages gets slower because of it; a writer needs an action these five
cannot say; or the same check is needed in different ways for different sources.
