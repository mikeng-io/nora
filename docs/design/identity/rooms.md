---
class: design
subject: rooms and conversation ids, and how a room is resolved, addressed and listed
owns:
  - room: "one conversation within a unit, with its own transcript and culture: a group room keyed on platform and primary conversation id, or a direct room keyed as direct messages states"
  - conversation id: "one platform thread identifier, what arrived, which a platform may change; a group room may hold several and a conversation id belongs to at most one group room"
  - group room: "a platform chat or channel Nora takes part in, keyed on its platform and primary conversation id"
  - room id: "the generated id a group room is known by everywhere in Nora, or the key direct messages gives a direct room"
  - room resolution and relay
  - room directory
  - home room: "a unit's one designated room, through whose roster a unit-wide room-scoped read resolves"
  - conversation: "one platform chat admitted as a group room, holding one or more conversation ids of which one is the stable primary"
area: identity
links:
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/context.md, rel: uses}
---

# Rooms

## Rooms and conversation ids

A room is one [resource](resources.md) kind: one conversation. Every room is one of
two kinds:

| kind | is | keyed on |
|---|---|---|
| **group room** | a platform chat or channel Nora takes part in | its platform and primary conversation id |
| **direct room** | one identity's private conversation with Nora: its account room across its accounts, or its [portal room](direct-messages.md#the-portal-room) on her own surface | that identity, as [direct messages](direct-messages.md#keys-and-scope) keys each |

An account room is the same room whoever writes first and whichever platform carries
the message; another identity's direct room is a different room. A conversation
between two people that does not include Nora is no room of hers. A platform may
change the id that arrives in a group room (a group upgrade).

- Each room has a stable **room id**. A group room's is generated when it is registered and
  contains nothing of its platform; the platform's conversation ids lead to it through its
  [platform addresses](resources.md#topology).
- A platform conversation id belongs to at most one group room on that platform.
  A migrated chat can carry both its old and new conversation ids under the
  same room id.
- Addressing, relay and the directory cover group rooms. A direct room has no
  display name and is never listed, read or addressed from another room.
- A unit holds as many rooms as its people use, on any platforms, including several
  on one platform. Shared state across its rooms is the unit's own, rendered through
  the guards ([boundaries](../cognition/boundaries.md)); a room's transcript is never
  fed into another room.
- A unit has at most one home room.
- **A direct message happens in a direct room**: a sealed room of the primary unit held
  by one identity, [keyed](direct-messages.md#keys-and-scope) by what carries it. A
  **voice channel is a surface of a room**, not a room ([voice](../voice/README.md)).

## Room resolution

A message resolves once, at arrival: its platform and conversation id name its room, and
the room names its unit. A direct message resolves through its sender's identity: from a
platform, to that identity's account room; from Nora's own surface, to its portal room.
An id no room carries is not a room of any unit, and nothing infers one.

## Addressing and relay

Sending to another room takes its **room id** and resolves it within this unit's
group rooms. An unknown id and an id in another unit receive the same refusal.

- **A name two rooms share names neither.** When a person asks by the plain name of a
  channel that [gave way](resources.md#added-and-discovered) to
  another room, nothing is sent or read, and the answer lists every room of the unit that
  has the name, one with a label of its own included. A label that no other room
  has as its name still names its room.
- The directory supplies destination choices. Names from the
  [display name cache](identity.md#display-name-cache) and the room's scoped
  culture and recent topics help Nora interpret a person's request. When several rooms
  fit, she asks which one the person intended.
- The source and destination must have distinct room ids. Two rooms on the
  same platform can relay between each other.
- **The trust boundary does not move.** The sender must resolve to an identity, both
  rooms must share a unit, the asker must be among the people of both and the
  text passes the egress guards. Choosing among the unit's rooms changes which
  admitted room receives it, never whether a room is admitted. The reply
  identifies the destination of a confirmed send.
- A relay into a destination that is not up refuses before it fires. A reconnecting
  transport may recover; a degraded or unknown one carries no such promise. No
  wording turns a failed send into a claimed one.

## Room directory

One directory resolves the current room, the unit's other group rooms and each
transport's health, and feeds both the situation shown to a pass and the room tools,
so the prompt and the tools cannot disagree about which rooms exist.

- The directory supplies the current room and visible group rooms keyed by
  room id. [Context](../cognition/context.md) owns how the pass presents them.
- The model sees a room as a scoped reference derived from its room id, never
  the native conversation id, which stays private evidence
  ([observations](../platform/observations.md)).
- **Health is read when she speaks**, not cached. Up, reconnecting, needs a person,
  not running and unknown are distinct; an exception while reading health is
  unknown, never up. An unreadable directory, roster or record is unavailable,
  never zero members, zero activity or an empty history.
- **Listing and reading are two disclosure levels.** Listing returns each room's
  id, network and transport state, and its roster count and human activity only where everybody
  present is among its people, with no message text or member names. Reading takes a room id and returns what
  people said there under the same disclosure rules as the current transcript.
  Another unit's room and an unknown one read the same.
- Activity comes from the record, not from a capped transcript, and counts human
  rows and distinct resolved speakers over the window, excluding Nora; a message
  count is never presented as a speaker count.
- Transcript times use the room's readable calendar and age vocabulary, never raw
  epoch values. A full page says whether older records exist, a cursor excludes its
  own point and never splits a same-time group, and an empty earlier page means
  nothing is recorded before that point.
