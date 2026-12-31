---
class: design
subject: the resource registry, the topology of instance, unit, space and room that access is granted on
owns:
  - topology
  - resource: "anything Nora can be admitted to or somebody can manage: the instance itself, a unit, a space or a room"
  - resource registry: "the one record of every resource's address, kind, parent and settings"
  - resource id: "the generated id of an instance, unit, space or room, by which everything else names it; it never changes and nobody chose it"
  - slug: "a word somebody chose for a resource, unique among its kind and free to change, for people who type; no stored relation uses it"
  - platform address: "what one id of a platform means: a space, a room or a channel that is none; the only place a platform's own id of one is held"
  - resource address: "how a contract or a person names a resource: its kind with its id or its slug, or the key direct messages gives a direct room"
  - space: "one platform container of channels placed in one unit, such as a Discord server; a scope for grants, never a read boundary"
  - unit: "the boundary of what is read and shared by a group of people reachable in more than one room; rooms of one unit share state, rooms of different units never do, and one unit is primary while the rest are affiliates"
  - live policy change
area: identity
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/rooms.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
---

# Resources

A **resource** is anything Nora can be admitted to or somebody can manage. The
**resource registry** is the one record of every resource: its address, its kind,
its parent and its settings. [Access](access.md) says who may do what on a
resource; the registry says what exists and where it sits.

It is held in the [instance](../system/README.md#instances)'s database. A grant is only as precise as the
thing it names, so every level a grant can name is a registered resource, and whatever names a
resource names one that exists.

## Topology

```
instance           one agent: an authority scope, never a read boundary
└─ unit            a group of people: the read boundary
   ├─ space        one platform container placed in the unit, such as a Discord server
   │  └─ room
   └─ room         one conversation: its transcript, its culture
      └─ conversation id   one platform thread id; a room may hold several

platform adapter   transport for a network: receives, sends, reports health.
                   It owns nothing about people and is never an address.
```

| kind | is | found by | comes from |
|---|---|---|---|
| instance | the agent itself, an authority scope and never a read boundary; exactly one | its slug | the install |
| unit | the read boundary; one is primary, the rest are affiliates ([graph](../cognition/graph.md)) | its slug | somebody who manages rooms on the instance |
| space | a platform's container of channels; a grant scope, never a read boundary | platform and container id | somebody who manages rooms on the instance |
| room | one conversation, of one of two kinds ([rooms](rooms.md)) | a group room: platform and primary conversation id; a direct room: as [direct messages](direct-messages.md#keys-and-scope) keys it | a group room is [added or discovered](#added-and-discovered); a direct room is held for each identity allowed `direct` |

- **A resource is one generated id.** A unit, a space and a room are their resource, under the same id, so whatever
  points at a place points at one thing that exists, whatever its kind. Nothing derives the id and nothing is read out of it.
- **A word somebody chose is a slug**: unique among its kind, for a settings file and the command line, and free to change.
  Nothing stored refers to it, so changing it changes one row.
- **A platform's own id of a space or a room is held in its platform address and nowhere else.** A group room is found by it at the door, and by its
  resource id from there on ([rooms](rooms.md)). A space and a channel of one platform may have the same number, so an address says which of the two it is.
- **Every resource below the instance has exactly one parent**, so the reach of a
  statement is never ambiguous. A room of a server lies in the server's unit, on its platform.
- **Containment is verified, never supplied.** The registry places a resource from
  what an administrator recorded and the platform's own report of where a channel lives, never
  from a name a caller or a model passes. A channel of a registered space is a room of that
  space however it was added, so one channel is never two resources.
- **An id of a platform means one thing**: one room, or a channel that is none. The database
  refuses a second meaning.
- **The primary unit** is a setting of exactly one unit. It holds the sealed
  [direct rooms](direct-messages.md) of each identity allowed `direct`, its account room
  and its portal room, keyed as [direct messages](direct-messages.md#keys-and-scope)
  states; no statement names a direct room and none on the tree reaches one. It is the first unit
  made, and moves to another only at the host with Nora stopped, because everybody's private rooms
  and everybody's `direct` move with it. It is never removed. Another unit is removed only once no room and no
  server is left in it.

- **A unit that is off** is one no setting names while what Nora holds of it is kept: she works on nothing of it
  and tells nobody of it, what people take back is still forgotten, and once it is named again it goes on with what it had,
  except that a plan whose time passed meanwhile has ended without a word.

## Added and discovered

Units, spaces and rooms are **added** by somebody who manages rooms there: in the [control
panel](../web/control-panel.md), on the operator's command line at the host or, for a room, [from inside
it](administration.md#registering-a-room). It is one operation wherever it is asked for, and it records who
asked. A space's rooms can also be **discovered**: its platform adapter reports the channels the
container holds, and each becomes a room of the space keyed by its channel id.

- **A space takes new channels by itself, or only those it is given.** That is its setting. An agent that
  was let into a server for two channels is given those two.
- **Discovery registers; it never grants.** A discovered room is reachable only
  through what [access](access.md) allows on it or on an ancestor. It is recorded
  like any registered room ([access](access.md#what-a-statement-gates)).
- **A room begins closed.** However it was added it starts without tools, location disclosure or ambient
  recording, or, in a space, with what the space has.
- **A room or a server added from outside waits for a sign from inside.** Until then the bridge treats it as
  one that is not registered: nothing is recorded, discovered or answered there, and the page says that it waits and
  for what. The sign is that the platform's member list shows an account of whoever added it, or that somebody who
  manages rooms there [says so in the room](administration.md#registering-a-room). Otherwise one could have Nora
  record a group one is not in.
- **A group its platform moves to a new id stays the same room.** The registry records the new id
  beside the old one when the platform itself reports the move, as Telegram does, or when an
  administrator who knows both says so. Nothing else links two ids.
- **A removed room is never discovered again.** Only adding it brings it back.
- **A removed room comes back only to the unit that held it.** Its history belongs to
  that unit; placing it in another takes somebody who manages rooms on the instance, and is said
  first with what it means for that history. A server's channel changes its unit only with its server.
- An excluded channel is never registered, so no statement can reach it.
- **The registry is durable.** A discovered room stays registered across restarts.
  A read that is stale, partial or failed removes nothing and leaves an unseen room
  unavailable, never empty. Only a complete, fresh read that no longer shows a
  channel retires it.
- **A process without the platform's adapter goes by what Nora stored.** With a space's
  channels she records when she last read them whole. A process that shares only her
  database, as the public door does, answers for the space's rooms while that read is
  fresh. After that, access to them is unavailable, even to those it still remembers, and
  so is every read that needs them. It never asks the adapter, whose credential is
  [not its own](../api/callers.md#her-services).
- **A retired resource keeps its statements, inert**, except that a room an administrator
  removes loses its allow for *anyone*, and one registered again
  [starts clean](administration.md#registering-a-room). They match
  nothing while it is retired and apply again if the same address returns; a retired
  room's history stays where it was.
- In a Discord space, text, announcement and forum channels are rooms. Channels
  with the same display name have independent room ids.
- **A name never keeps a channel out.** A room is known by its id; its label only has to be
  its own within the unit. A discovered room is labelled with its channel's name. Where
  another room of the unit has that name, in the same space or another one, or a network is
  called so, each one nobody named gives way and one with a label of its own keeps it: the label adds
  the category the channel stands in, or, where no category tells the rooms apart, the end
  of the channel's id. The registry keeps the category with the channel, so the label is the
  same after a restart and in every process that shares the record. When the clash ends the
  plain name returns, and nothing recorded under the room changes. The settings that
  select a channel never look at its label.
- A thread, including a forum post, is never a resource. Its messages belong to the
  parent channel's room and carry the thread's id, so a reply goes back into it.
- A private thread is never admitted. Its audience is smaller than its channel's, so
  anything kept from it could reach people who were never in it: nothing from it is
  captured, she sends nothing into it, and no read lists or names it. A thread whose
  privacy cannot be read is treated as private.

## What a room is called

A room has two names, for two readers.

- **Nora's own words use its label**, which somebody who manages the room
  chose, or else the channel's name. A renamed group changes
  nothing she was told.
- **People are shown what the platform calls it**: the group's own name as last seen with its
  member list, and of a Discord channel its name with its server's beside it. The label stands
  in only while no name was seen.
- One rule names a room for every read of the API, so no two pages call it differently. It
  answers for a registered room alone, and a read gives the name to whoever may be told of the
  room, exactly as it did with the label.
- The name decides nothing: no statement, setting or address rests on it.
- **A unit is one name for people**, the one somebody gave it, else its slug made
  readable. Nobody is shown a group as the list of its rooms, and whoever is in one group
  alone is not shown its name.

## Settings

A resource carries settings that describe it. Settings are not grants: who may
speak, view, talk privately or manage is always a statement in [access](access.md),
and no setting changes that verdict. Tools and location disclosure gate the room
itself, whoever is in it. Room settings are for group rooms and spaces; a direct
room carries none of its own and takes its tools from the primary unit.

| setting | on | means |
|---|---|---|
| label | group room, space | what Nora calls it, its own within the unit |
| purpose note | group room | one optional, very short line saying what the room is, for whoever looks after it; never shown to the model |
| conversation ids | group room | every platform id the room carries, of which one is primary |
| ambient | group room, space | whether ingest records unaddressed messages for reflection ([loop](../cognition/loop.md)), and with proactive whether a [quiet look](../cognition/loop.md#passes) may follow them. A Discord space can enable this for all admitted channels or select channels by id. Discovered rooms without the grant are mention-only. |
| tools | group room, space | the tool servers a room may use |
| location disclosure | group room, space | whether the room may hear where its people are |
| home room, proactive | group room | the room she acts from for the unit, and whether her own unprompted rows may fire there |
| voice | group room | this room receives what is spoken in its server's voice channels; at most one per server |
| music channel | group room | the output-only channel its server's music announcements go to; never a room ([music](../voice/music.md)) |
| takes new channels | space | whether a channel that appears becomes a room by itself |
| excluded channels | space | channels selected by channel id for exclusion from registration |
| primary | unit | the unit that holds the direct rooms |
| tells across rooms | unit | whether Nora may tell all of it what is said in its groups ([principle 10](../principles.md#who-may-know-what)); off unless set |
| direct-room tools | primary unit | the tool servers its direct rooms may use |

A space's settings are the defaults of its rooms. A room that has a setting of its own keeps it, whatever
the space's becomes.

## One registry

The registry is Nora's, and no file or second store beside it says what exists. [Access](access.md#one-record-one-answer) reads
the same tree, so what is inherited follows it at once.

- **While an install's groups, spaces and rooms still stand in a file, the registry's record follows it**, at each start and at
  each change of the file. The record is then only what [entries of the audit log](../obs/audit-log.md) point at: nothing
  is answered from it, and Nora runs without it. The file always wins. What leaves it is marked as removed
  and kept. The one hand-over from the file to the record takes over what stands, with its ids.
- A statement naming an address the registry has never held is refused, not stored.
- A parent changes only in the registry, by the same operation that adds a resource. The next question is answered from
  the new parent.

### What is registered, and what points at it

| | is | has |
|---|---|---|
| **a place** | the instance, a unit, a space or a room | a row here, under a generated id that is unique in the instance |
| **an identity** | somebody a statement or a source can name | its [canonical id](identity.md#one-identity-many-accounts), in the identity record |
| **a record** | a message, note, document, file, picture, job or anything else Nora holds | an id of its own where it is kept, and no row here |

- **Only what a permission can name is registered.** Nobody is allowed one document or one note: they are allowed a place, and
  the record's [sources](../principles.md#one-check) say which places it needs.
- **A record names a place by its resource id**, for where it sits and for each source, and the database refuses an id that
  is not registered. A platform's own id, a slug or a label is never a reference: a room that moves, or a second platform
  with the same number, would then change who may know something.
- **What the graph holds is registered in the graph**, in the [registry of its rows](../cognition/storage.md), which says of what
  kind a row is and that it was taken back. That one is about memory and answers no question of access.

Rejected: **one table with a row for every record of every kind**, each pointing at its table and key. The database cannot
check such a pointer, every write gets a second row to keep in step, and no permission names what it would register. It would reopen
if somebody could be allowed a single record, or if records came from systems Nora does not hold.

## Live policy change

Resources, their settings, account bindings and grants change without restarting any process. Platform names
refresh through the [display name cache](identity.md#display-name-cache).

- **A change is checked whole before it is stored**, by the rules above and against everything that names
  the resource. One that breaks any of them is refused with the reason and leaves nothing behind.
- **Every process learns of it from the record** and reads what stands anew, whole, so no reader sees half of
  one. A process that cannot read it keeps what it last read, says that it is old, and stops where
  [access](access.md) needs a current answer.
- A turn in flight keeps the context it captured; later admissions read the new state.
- **Each change keeps who made it, when, and what stood before.**
- **An empty registry admits nobody**, and Nora runs. One that cannot be read is unavailable, never empty.
