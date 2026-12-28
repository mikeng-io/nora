---
class: design
subject: "the read path: the one way from a question to anything Nora holds, and how the golden principles are applied on it"
owns:
  - read path: "the one way from a question to anything Nora holds: readers, Clearance, query engine, stores"
  - readers: "the identities an answer is for, and the place they are in; nobody, when Nora thinks something over"
  - Clearance: "the one part that decides who may know what, by the golden principles; it gives readers their clearance, checks records against it, and holds no data"
  - a clearance: "what given readers may be shown, as conditions on where a record came from; given by Clearance alone, and never widened after"
  - store: "something Nora keeps or can look at, behind one adapter that answers only within a clearance"
area: system
links:
  - {to: docs/design/principles.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
  - {to: docs/design/system/README.md, rel: uses}
---

# The read path

Everything Nora holds is reached in **one way**. A reply, a call, a page of the web app, a tool, a job
and a message about to leave all ask in the same words, and none of them decides who may know something.
The [golden principles](../principles.md) say what is right. This page says where that is decided and
what makes going around it impossible.

```mermaid
flowchart TB
    accTitle: The read path
    accDescr: Chat, call, page, tool, job and outgoing message ask one question with their readers. Clearance turns the readers into what they may be shown. The query engine searches only within it. Each store answers through its one adapter. Before an answer is given, Clearance checks every record in it. Recording keeps the sources that Clearance needs.

    Ask["reply · call · page · tool · job · outgoing message"] -->|"who is here, what is asked"| Clearance
    Clearance["<b>Clearance</b><br>by the golden principles<br>knows no database"] -->|"what they may be shown"| Engine
    Engine["<b>Query engine</b><br>words · meaning · time · links · id<br>knows no rule"] -->|"question + clearance"| Stores
    Stores[("<b>Stores</b><br>graph · conversations · documents and files<br>location · play · posts · pictures · jobs")]
    Stores -->|"records"| Engine -->|"what was found"| Confirm["<b>Clearance, again</b><br>checks each record"]
    Confirm -->|"answer, and how far it looked"| Ask
    Write["what Nora records"] -->|"with its sources"| Stores
```

## Parts

| part | does | never does |
|---|---|---|
| **who asks** | names its readers and what it wants to know | choose what they may see, or leave something out by itself afterwards |
| **Clearance** | gives the readers their **clearance**, and checks each record of an answer against it | open a store, or know what was asked |
| **query engine** | plans the search, asks the stores, orders and bounds what comes back ([query engine](../cognition/query-engine.md)) | know a rule, or answer without a clearance |
| **store** | answers within a clearance, through the one adapter that opens its tables or its provider | decide who may know, or be opened by anybody else |

**Clearance stands in front of the engine and works inside it.** It is a part of its own, so the rules are
read, tested and changed without touching a query. What it hands over is a condition and no filter: the engine
searches only within it. Were the answer filtered afterwards, what may not be shown would push out
what may, and *nothing found* would be untrue.

## Readers

| who asks | readers |
|---|---|
| a reply, or anything said unasked, in a group | everybody in the group now, known or not |
| a private chat, on any platform or in the web app | its one identity |
| a call | the one who called |
| a voice channel | whoever is in the channel |
| a page of the web app, a client | the one who is signed in |
| a message, a draft or a result that goes somewhere | the people where it **arrives**, asked again just before it leaves |
| thinking over a unit, or one private chat | nobody; what is made of it keeps its sources |

A list of people that could not be read is not an empty one: the clearance is then *not known*, and the answer *could not look*.

## A clearance

A clearance is made of what the principles speak of and of nothing else:

| part | holds |
|---|---|
| **rooms** | the place itself, always; and the rooms whose people include every reader: for one identity, every room it is in and its own private chats |
| **the unit's things** | whether every reader is known and in the unit |
| **location** | of whom the readers may be told where they are |
| **stricter limits** | what was forgotten, opted out of or kept for the operator, each stated in the principles with its reason |

A record is within a clearance when **each of its sources** is.

## Asked three times

Clearance is asked at three moments, each against what the one before it cannot see:

| when | what for |
|---|---|
| **before** the search, as a condition | what may not be shown takes no place and is not counted |
| **after** it, record by record, on what the store really holds | an index that is behind, a provider's live answer, a mistake in a condition |
| **before it leaves**, where something is sent or shown later | somebody has joined or left, or it goes to another place than it was asked in |

**The second is a guard and no filter: it should never find anything.** When it does, the condition was wrong. The
record is kept back, the fault is reported, and the answer is *could not look*, never *nothing*. So the
condition and the guard are written apart, and a test gives both the same records and wants the same verdict.

## Asking

- **One question, several stores.** *What did I do last night?* is one question by time and person. The engine
  asks every store that can answer it, so where somebody was comes back together with what is remembered of that evening.
- **What Nora understood comes first**, in a search by meaning too. A note found by meaning says so, and whether it
  answers is judged by who asked.
- **What it means before what it is.** An answer leads with the event, its people and its place as people
  call it. Addresses, coordinates and times stand beside it as data, for a page to show and not for a voice to read out.
- **An answer says how far it looked**: found; nothing, when everything of that kind within the clearance was
  looked at; partial, when it stopped before the end; could not look. It never counts, hints at or names what lies
  outside the clearance. *Nothing* is not said for a store that was not asked.
- When a guest or an unread list closes the unit's things, Nora is told so once for the whole place, and never which record it kept back.

## Recording

Clearance can only be as right as the sources a record carries. So sources are kept by code and not left to the model:

- **A record made in one place for another names both.** When somebody asked for it to be carried over, that request
  is what allows it, and only the thing itself crosses.
- **Everything made keeps every source it was made from**: a document and each revision of it, a file, a job
  and its result as much as a note. A known room stays that room; it is never turned into *not known*.
- **Adding never takes away.** What comes from a smaller circle does not go into a note that a larger one may see. It
  becomes a note of its own, joined to the first, and shows where it may.
- A record whose sources cannot be told is not written.

## What keeps it one

- **Only a store's own adapter opens it, and only with a clearance.** Code elsewhere that opens a table, a file or a
  provider's list by itself fails the build.
- **Only Clearance gives one**, so nothing can ask for more than its readers may have.
- **One table of cases is run everywhere**: the same people and the same record through reply, call, page, tool,
  job and message. All must give the answer the principles give, in both directions: nothing shown that may not be,
  nothing kept back that may be known.
- A part that moves here loses its own rule in the same change.

## What it is not

- **Who somebody is, and who is in a room**, is [access](../identity/access.md). Clearance asks it.
- **What the operator sees** of the machine's work is [administration](../identity/administration.md), and holds no words of anybody.
- **What Nora chooses to say** of what she may say is doctrine.
- What she already holds before she asks, her context, comes by the same path as every search.

## Why

The rules were written once and applied in a dozen places, each a little differently: a note was refused where a
tool told the same thing, a page showed what a chat did not, and a private chat was told *nothing* about an evening its
own person was at. Every single repair would leave the next place to drift. Rejected:

- **Filtering what a search returns**: it loses what is allowed, and lies about *nothing*.
- **Rules inside each query**: they cannot be read or tested alone, and each new query is a new chance to forget one.
- **A rule product or a language for rules**: twelve rules, the same for every unit, fit one small part of our own code.
- **Rules in the database alone**: they cannot reach a provider's live answer, a file or a message about to leave.
- **One big store**: where somebody is this minute, or a picture's bytes, does not belong in the graph.

**The reading that would reopen this**: a question that cannot be asked within its time because of its clearance; or
a surface that needs an answer the principles allow and this path cannot give.
