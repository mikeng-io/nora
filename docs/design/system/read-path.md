---
class: design
subject: "the read path: how everything that shows what Nora holds asks Clearance first, and is checked by it again"
owns:
  - read path: "the way of every answer that shows what Nora holds: its readers, their clearance, a store that searches within it, and the guard"
  - Clearance: "the one part that decides who may know what, by the golden principles; it holds no data and opens no store"
  - a clearance: "what given readers may be shown, as conditions on where a record came from; given by Clearance alone and never widened after"
  - readers: "the identities an answer is for; nobody, when Nora thinks something over"
  - guard: "Clearance asked again, record by record, on what a store found, before anybody is shown it"
  - outlet: "one place where something Nora holds can reach somebody or a model: a reply, a tool, a block of context, a page, a file, a notice or a message that leaves"
area: system
links:
  - {to: docs/design/principles.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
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

## Two questions

Whoever asks Nora for something is asked about twice, by two parts that never answer for each other.

| | [access](../identity/access.md) | Clearance |
|---|---|---|
| **asks** | may this person **do** this here? | may everybody who will hear it **know** this? |
| **about** | one person, one action, one place | all readers, one record |
| **goes by** | statements, the tree and suspension | the record's sources and who is in each of those rooms now |
| **method** | allow and deny: nothing is allowed until a statement allows it, and a deny wins | information flow: what is made from several sources is open only to those whom every one of them is open to |
| **answers** | allowed, denied, unavailable | open, closed, unavailable |

```mermaid
flowchart LR
    accTitle: The two questions
    accDescr: A request is first put to access, which says whether the person may do it here. If allowed, Clearance says what everybody who will hear the answer may know. Only then is a store opened. A no reads as something that does not exist, and not being able to tell is unavailable.

    Req["somebody asks"] --> Access{"<b>Access</b><br>may they do this here?"}
    Access -->|"allowed"| Clear{"<b>Clearance</b><br>may all who hear it know this?"}
    Clear -->|"a clearance"| Store[("a store is opened")]
    Store --> Out["the answer"]
    Access -->|"denied"| No["as if it did not exist"]
    Clear -->|"closed"| No
    Access -->|"cannot tell"| Un["unavailable"]
    Clear -->|"cannot tell"| Un
```

- **Being allowed to look at a room is not being allowed to know all that was made there.** A note written in a room may rest on
  another room, or on a private chat.
- **A permission never opens a record.** An administrator who may change a room is told no word from it for that.
- **Both are asked with the people of now**, never with those of when the record was made.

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
| **oneself**: a private chat on any platform, a call, one's own pages | one identity | its private chats, and the groups it is among the people of | when it is in the unit | its own; location of those in one of these groups that names it who share it, where it is on; play as the unit's things. A guest in the group closes neither |
| **thinking alone** | nobody | the unit's groups; or one private chat with the groups its identity is in | yes | yes |
| **sending** | whoever is where it arrives | as for that place | as there | as there |

- All of it stays inside one unit.
- A group where [anyone may look](../principles.md#who-is-what) is open to every reader Nora knows who is not shut out of it, and opens
  its own words alone: whom it lets in is not in the unit for that, and hears nothing there of where somebody is.
- In a unit that [tells across its rooms](../principles.md#who-may-know-what) Clearance also opens to Nora, for a room or a private
  chat, what rests on nothing but what people typed in the unit's groups. That is marked **once, when a message arrives**: the
  platform's bridge says that a person typed it, and Nora keeps that where it is a line of a group without a file. A
  corrected message keeps the mark while its newest wording has it, a talk while each of its messages does, and what Nora
  makes carries it on. No mark is made later, so whatever nobody marked stays closed. The search leaves the closed rows of such a
  room out before it picks. One's own pages have none of it.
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
proposal, or what a person asks for, may rest on, and keeps the sources by which it is judged here. A plan to say something in a
room is asked about for whoever can read that room now, as when it comes due. One they may not hear is saved, and Nora is told so and
can rest it on something else, leave it, or wait: it is not said while that holds.

## Where the limits of a record come from

```mermaid
flowchart TB
    accTitle: Limits follow what a record is made from
    accDescr: Friends holds Anna, Ben and Carl. Games holds Anna and Ben. A note made from both is open to Anna and Ben alone. A note made from Anna's private chat is open to Anna alone. A document made from the first note keeps its limits, so Carl may not read it.

    F["<b>Friends</b><br>Anna · Ben · Carl"] --> N1["a note from both<br><b>Anna · Ben</b>"]
    G["<b>Games</b><br>Anna · Ben"] --> N1
    P["<b>Anna's private chat</b><br>Anna"] --> N2["a note from it<br><b>Anna</b>"]
    N1 --> D["a document from the note<br><b>Anna · Ben</b>"]
```

- **It is the same for everything Nora makes**: a note, a plan, a document, a picture, a file on her computer, the report of a job, a
  kept result of a tool. Each keeps its sources where it is kept, and none is judged by its room alone.
- **A change keeps the sources of what it changed**, and adds its own.

## Before something leaves

```mermaid
sequenceDiagram
    accTitle: Asking again before something is sent
    accDescr: When a message is due, the sender asks access whether the one it is for may still have it sent there, then asks Clearance about every record that was before the model, with whoever is in the place now. If all are open it is sent. If one is closed it is made anew without it. If nobody can tell who is there it waits.

    participant S as whoever sends
    participant A as Access
    participant C as Clearance
    participant P as the place
    S->>A: may this still be sent there?
    A-->>S: allowed
    S->>C: who is there now: may they know each record it was made with?
    alt all are open
        S->>P: sent
    else one is closed
        S->>S: made anew without it, or not sent
    else nobody can tell who is there
        S->>S: it waits
    end
```

- **Every way out does this**: a reply, a planned message, a relay, a draft, the result of a job, a file, a picture and what is said aloud in a
  room. An answer to somebody still there costs one read of who is there.
- **What did not say where it is from was for those who were there.** Once somebody has joined, what was made with it is
  not sent, for it cannot be asked about again.
- **What goes to somebody outside**, a provider asked or a network posted to, has everybody as its readers.
  [An answer under a public post](../social/README.md#public-summons) is made from that post, what stands under it and
  what is looked up in public, with no room and no memory; a notice to a device carries no words.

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
  the [principles](../principles.md#who-may-know-what). What she did in a room, and what happened to the room itself, is from
  that room like what was said there. One without any is a fault and is shown to nobody.
- **Who somebody is, and who is in a room**, is [access](../identity/access.md).
- **What may cross to another place when somebody asks** is in the [boundaries](../cognition/boundaries.md#scope). It is
  cleared for the readers there like everything else that is sent.

## What keeps it one

- **No store answers without a clearance**, and only Clearance makes one. Code that opens a store around its adapter
  fails the build. That holds for every store with something of somebody's in it, not for the graph alone: messages, documents, pictures
  and files, jobs, the computer, music, posts and where people are.
- **Every outlet is on one list**, with the readers it names and the store it opens. The list is made from the code: the
  collections of the API, the tools, the blocks of context, the notices and the ways out. One that is not on it, or that names
  no readers, fails the build, so a new feature cannot forget to ask.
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
- **A permission engine for this too**: it knows who may look at a thing, and nothing of what the thing was made from.
- **A ready framework for information flow**: those there are follow labels such as *private* through one run of an agent. Nora's
  limits are the people of rooms, change every day and outlive the run. The method is theirs, the table of people is hers.

**The reading that would reopen this**: a guard that fires in ordinary use; a clearance that needs a special case for a page
or a tool; or an answer that comes too late because of it.
