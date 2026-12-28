---
class: design
subject: "the read path: how everything that shows what Nora holds asks Clearance first, and is checked by it again"
owns:
  - read path: "the way of every answer that shows what Nora holds: its readers, their clearance, a store that searches within it, and the guard"
  - Clearance: "the one part that decides who may know what, by the golden principles; it holds no data and opens no store"
  - a clearance: "what given readers may be shown, as conditions on where a record came from; given by Clearance alone and never widened after"
  - readers: "the identities an answer is for; nobody, when Nora thinks something over"
  - guard: "Clearance asked again, record by record, on what a store found, before anybody is shown it"
area: system
links:
  - {to: docs/design/principles.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/system/README.md, rel: uses}
---

# The read path

Whatever shows somebody what Nora holds, a reply, a call, a page or a tool, goes the same way: it says who
the readers are, **Clearance** says what they may be shown, the store searches only within that, and the
**guard** checks what was found. The [golden principles](../principles.md) say what is right. This page says where
that is decided, so that no part decides it for itself.

```mermaid
flowchart TB
    accTitle: The read path
    accDescr: A reply, call, page or tool names its readers. Clearance gives them a clearance. The graph query engine, or another store's own adapter, searches only within it. The guard asks Clearance again about every record found, and the answer goes to whoever asked.

    Ask["reply · call · page · tool"] -->|"who is here"| Clearance["<b>Clearance</b>"]
    Clearance -->|"a clearance"| Engine["<b>Graph query engine</b><br>words · meaning · time · links"]
    Clearance -->|"a clearance"| Other["<b>Other stores</b><br>documents · live location<br>files · pictures · posts"]
    Engine --> DB[("database")]
    Engine -->|"found"| Guard["<b>Guard</b><br>Clearance, asked again"]
    Other -->|"found"| Guard
    Guard -->|"answer"| Ask
```

## Parts

| part | does | never does |
|---|---|---|
| **who asks** | names its readers | choose what they may see |
| **Clearance** | gives the readers a clearance; says of one record whether it is within it | open a store, or know what was asked |
| **[graph query engine](../cognition/query-engine.md)** | searches the graph, the conversations and computed events, within the clearance | know a principle, or answer without a clearance |
| **another store's adapter** | the same for what it alone holds or can look at | the same |
| **guard** | asks Clearance about each record that was found | make up for a search that was too wide |

Clearance is a part of its own and in front, so the principles can be read, tested and changed without touching a
search. It works inside the search all the same: it hands over conditions, and the store looks only where they allow.

## Four clearances

| for | readers | rooms | the unit's things | location and play |
|---|---|---|---|---|
| **a room**: a group, or a voice channel | everybody in it now | this one, and the unit's groups whose people include every reader; never a private chat | while no guest is there | where location is on here: location of those in one of these rooms who share it and have it on there; play as the unit's things |
| **oneself**: a private chat on any platform, a call, one's own pages | one identity | its private chats, and the groups it is in | when it is in the unit | its own; location of those in one of these groups who share it, where it is on; play as the unit's things. A guest in the group closes neither |
| **thinking alone** | nobody | the unit's groups; or one private chat with the groups its identity is in | yes | yes |
| **sending** | whoever is where it arrives | as for that place | as there | as there |

- All of it stays inside one unit.
- What was held about one of the readers [before they joined](../principles.md#what-is-held-of-somebody-who-was-not-there) is within
  no clearance that has them among its readers. Which acquaintance is whom, and which messages
  the closed notes cite, is read where the lists of people are read, once for every caller: code reads those ids alone, before
  there is a clearance, and shows them to nobody. They are part of the clearance, so the search and the guard both decide by them.
- What rests on where somebody was, on what they played or on a saved place follows the last two columns, also in the room
  it was written in.
- What Nora makes while thinking alone shows nobody anything by itself. It keeps its sources, and they decide later.
- A clearance for sending is asked for just before it leaves, for people come and go.
- What depends on a list of people that could not be read is *unavailable*, never *nothing*. The place's own records still answer,
  except what tells of an acquaintance who is linked to somebody: who is there decides that.

**Clearance is asked on the way in as well.** The [write engine](../cognition/write-engine.md#clearance-on-the-way-in) asks the same part what a
proposal, or what a person asks for, may rest on, and keeps the sources by which it is judged here.

## The guard

It should never find anything, because the search kept to the clearance. It is there for an index that is behind, a
provider's live answer, and a mistake in a condition.

- When it does find something, the record is kept back, the fault is reported, and the answer is *partial*,
  never *nothing*.
- It asks Clearance about the record as the store holds it, and shares no condition with the search. A test gives both the same
  records and wants the same verdict.

A search that was too wide and cleaned up afterwards would let forbidden records push out allowed ones. So the guard
is no way to search more loosely.

## What a part may add

**A part may be stricter than Clearance and never more open.** Somebody's usual places are theirs alone, and a document made in an
open room is its asker's: each such limit stands in the page of the part it is about, with its reason and a test.

## What it rests on

- **Sources.** Clearance can only be as right as the sources a record carries. Whatever Nora records keeps them, by
  the [principles](../principles.md#who-may-know-what). One without any is a fault and is shown to nobody.
- **Who somebody is, and who is in a room**, is [access](../identity/access.md).
- **What may cross to another place when somebody asks** is in the [boundaries](../cognition/boundaries.md#scope). It is
  cleared for the readers there like everything else that is sent.

## What keeps it one

- **No store answers without a clearance**, and only Clearance makes one. Code that opens a store around its adapter
  fails the build.
- **One table of cases** is asked of every part: the same people and the same record in a room, for oneself and before sending. Each gives
  the principles' answer, and nothing is kept back that may be known.
- A part that moves here loses its own rule in the same change.

## Why

The principles were applied in half a dozen checkers, each a little differently: a tool told what a note was refused for,
and a page showed what a chat did not. Repairing each would leave the next to drift. Rejected:

- **Only cleaning up what a search returns**: it loses what is allowed and lies about *nothing*.
- **The principles inside each query**: nobody can read or test them there.
- **One engine for every store**: where somebody is this minute, or a picture's bytes, is not searched like a graph.
- **One closed list of every limit in Nora**: the parts own theirs, and a list beside them is always short of one.
- **A rule product, or rules in the database alone**: a dozen principles need no language, and the database cannot judge
  a live answer or a message about to leave.

**The reading that would reopen this**: a guard that fires in ordinary use; a clearance that needs a special case for a page
or a tool; or an answer that comes too late because of it.
