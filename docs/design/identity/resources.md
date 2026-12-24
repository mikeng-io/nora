---
class: design
subject: the resource registry, the topology of workspace, unit, space and room that access is granted on
owns:
  - topology
  - resource: "anything Nora can be admitted to or an operator can manage: a workspace, a unit, a space or a room"
  - resource registry: "the one record of every resource's address, kind, parent and settings"
  - resource address: "a resource's kind and its stable key: an operator-declared key for a workspace or unit, a platform-scoped key for a space or group room, the key direct messages gives a direct room"
  - space: "one platform container of channels placed in one unit, such as a Discord server; a scope for grants, never a read boundary"
  - unit: "the boundary of what is read and shared by a group of people reachable in more than one room; rooms of one unit share state, rooms of different units never do, and one unit is primary while the rest are affiliates"
  - workspace: "a group of units under one operator, an authority scope only and never a read boundary"
  - live policy change
area: identity
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/rooms.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
---

# Resources

A **resource** is anything Nora can be admitted to or an operator can manage. The
**resource registry** is the one record of every resource: its address, its kind,
its parent and its settings. [Access](access.md) says who may do what on a
resource; the registry says what exists and where it sits.

A grant is only as precise as the thing it names. A container that exists only as
an expansion rule in a file cannot carry a grant, cannot be published
to the grant store, and cannot be checked by its evaluator. So every level a grant can
name is a registered resource.

## Topology

```
workspace          a group of units under one operator: an authority scope only
└─ unit            a group of people: the read boundary
   ├─ space        one platform container placed in the unit, such as a Discord server
   │  └─ room
   └─ room         one conversation: its transcript, its culture
      └─ conversation id   one platform thread id; a room may hold several

platform adapter   transport for a network: receives, sends, reports health.
                   It owns nothing about people and is never an address.
```

| kind | is | keyed on | comes from |
|---|---|---|---|
| workspace | an authority scope, never a read boundary | its declared key | declared |
| unit | the read boundary; one is primary, the rest are affiliates ([graph](../cognition/graph.md)) | its declared key | declared |
| space | a platform's container of channels; a grant scope, never a read boundary | platform and container id | declared |
| room | one conversation, of one of two kinds ([rooms](rooms.md)) | a group room: platform and primary conversation id; a direct room: as [direct messages](direct-messages.md#keys-and-scope) keys it | a group room is declared, registered from a chat or discovered in a space; a direct room is held for each identity allowed `direct` |

- **An address is a kind and a stable key.** Workspaces and units carry the
  key the operator declared. Spaces carry a platform-scoped container id,
  such as `discord:<guild_id>` for a Discord server entry. Room keys follow
  the [room identity rules](rooms.md).
- **Every resource below a workspace has exactly one parent**, so the reach of a
  statement is never ambiguous. With no workspace declared, the installation has one
  default workspace holding every unit.
- **Containment is verified, never supplied.** The registry places a resource from
  Nora's own configuration, an administrator's recorded registration and the platform's
  own report of where a channel lives, never from a name a caller or a model passes.
  A channel of a declared space is a
  room of that space even when the operator also declares it, so one channel is
  never two resources.
- **The primary unit** is a setting of exactly one unit. It holds the sealed
  [direct rooms](direct-messages.md) of each identity allowed `direct`, its account room
  and its portal room, keyed as [direct messages](direct-messages.md#keys-and-scope)
  states; no statement names a direct room and none on the tree reaches one.

## Declared, registered from a chat and discovered

Workspaces, units, spaces and individually listed rooms are **declared** by the
operator. A group room may also be **registered from a chat** by an
[administrator of its unit](administration.md#registering-a-room). A space's rooms are
**discovered**: its platform adapter reports the
channels the container holds, and each becomes a room of the space keyed by its
channel id.

- **Discovery registers; it never grants.** A discovered room is reachable only
  through what [access](access.md) allows on it or on an ancestor. It is recorded
  like any registered room ([access](access.md#what-a-statement-gates)).
- **A declared channel shadows discovery.** When the operator also declares a
  channel of a space, the declaration supplies its settings; it stays a room of the
  space, and its access is statements like any room's.
- **The registry keeps a registration made from a chat**, with who made it and when.
  Nora never writes it into the configuration, which stays the operator's alone. The
  room starts without tools, location disclosure or ambient recording.
- **The configuration wins.** Once it declares such a room, the declaration holds it and
  the registration from the chat has ended, so deleting the declaration removes the room.
- **A group its platform moves to a new id stays the same room.** For a room registered
  from a chat, the registry records the new id beside the old one when the platform itself
  reports the move, as Telegram does. Nothing else links two ids.
- **A removed room comes back only to the unit that held it.** Its history belongs to
  that unit; placing it in another takes the operator's configuration.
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
  removes loses its allow for *anyone*, and one registered from a chat
  [starts clean](administration.md#registering-a-room). They match
  nothing while it is retired and apply again if the same address returns; a retired
  room's history stays where it was.
- In a Discord space, text, announcement and forum channels are rooms. Channels
  with the same display name have independent room ids.
- **A name never keeps a channel out.** A room is known by its id; its label only has to be
  its own within the unit. A discovered room is labelled with its channel's name. Where
  another room of the unit has that name, in the same space or another one, or a network is
  called so, each discovered one gives way and a declared one keeps its label: the label adds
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

- **Nora's own words use its label**, which the operator chose. A renamed group changes
  nothing she was told.
- **People are shown what the platform calls it**: the group's own name as last seen with its
  member list, and of a Discord channel its name with its server's beside it. The label stands
  in only while no name was seen.
- One rule names a room for every read of the API, so no two pages call it differently. It
  answers for a registered room alone, and a read gives the name to whoever may be told of the
  room, exactly as it did with the label.
- The name decides nothing: no statement, setting or address rests on it.
- **A unit is one name for people**, the one the operator gave it, else its key made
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
| purpose note | group room | one optional, very short operator-written line saying what the room is, for people reading the configuration; never shown to the model |
| conversation ids | group room | every platform id the room carries, of which one is primary |
| ambient | group room, space | whether ingest records unaddressed messages for reflection ([loop](../cognition/loop.md)). A Discord space can enable this for all admitted channels or select channels by id. Discovered rooms without the grant are mention-only. |
| tools | group room, space | the tool servers a room may use |
| location disclosure | group room, space | whether the room may hear where its people are |
| home room, proactive | group room | the room she acts from for the unit, and whether her own unprompted rows may fire there |
| voice | group room | this room receives what is spoken in its server's voice channels; at most one per server |
| music channel | group room | the output-only channel its server's music announcements go to; never a room ([music](../voice/music.md)) |
| excluded channels | space | channels selected by channel id for exclusion from registration |
| primary | unit | the unit that holds the direct rooms |
| direct-room tools | primary unit | the tool servers its direct rooms may use |

A space's settings are the defaults of its discovered rooms; a declared room's
settings are its own.

## One registry

The registry is Nora's. The operator's configuration declares it, and registrations from
a chat add group rooms to it. The grant
store receives the registry's containment, so its inheritance follows the same
tree; it never creates a resource or a parent of its own.

- A statement naming an address the registry has never held is refused, not stored.
- A parent changes only in the registry: an operator edit for a declared resource or a
  room registered from a chat, the platform's report for a discovered one. Until the
  grant store reads back
  the new containment, the resource is unavailable, never denied and never answered
  from the old parent.

Workspace structure, a unit's workspace and the primary unit change only at a
restart ([live policy change](#live-policy-change)).

## Live policy change

Room registrations, admission, account bindings, tools and trust flags change
without recreating any process. Each resident process keeps its last validated
snapshot. Platform names refresh through the
[display name cache](identity.md#display-name-cache).

- A candidate runs the same loaders and cross-file checks as startup and replaces
  the snapshot whole, so no reader sees a half-applied file. A broken edit leaves a
  working process unchanged and reports why.
- Content, not a timestamp, defines a change. A refused file is reconsidered only
  when its content changes again.
- A turn in flight keeps the context it captured; later admissions read the new
  snapshot.
- Workspace structure, a unit's workspace and which unit is primary change only at
  a restart. A candidate that touches them is refused in full, because applying it
  partly could send one person's speech or understanding to the wrong tenant.
- Missing, malformed or allow-nothing policy refuses startup. Health reads stale
  while the visible file differs from the applied snapshot.
