---
class: design
subject: the resource registry, the topology of workspace, unit, space and room that access is granted on
owns:
  - topology
  - resource: "anything Nora can be admitted to or an operator can manage: a workspace, a unit, a space or a room"
  - resource registry: "the one record of every resource's address, kind, parent and settings, the same in both backends"
  - resource address: "a resource's kind and its platform-scoped key, never a name"
  - space: "one platform container of channels placed in one unit, such as a Discord server; a scope for grants, never a read boundary"
  - unit: "the boundary of what is read and shared by a group of people reachable in more than one room; rooms of one unit share state, rooms of different units never do, and one unit is primary while the rest are affiliates"
  - workspace: "a group of units under one operator, an authority scope only and never a read boundary"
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
an expansion rule in a file cannot carry a grant, cannot be exported to another
store, and cannot be checked by a second evaluator. So every level a grant can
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
| workspace | an authority scope, never a read boundary | its name | declared |
| unit | the read boundary; one is primary, the rest are affiliates ([graph](../cognition/graph.md)) | its name | declared |
| space | a platform's container of channels; a grant scope, never a read boundary | platform and container id | declared |
| room | one conversation on one platform ([rooms](rooms.md)) | platform and primary conversation id | declared, or discovered in a space |

- **An address is a kind and a platform-scoped key**, never a name. Names and labels
  are settings; they resolve addressing inside a unit ([rooms](rooms.md)) and never
  identify a resource to a grant.
- **Every resource has exactly one parent**, so the reach of a grant is never
  ambiguous. A room of a space belongs to the space's unit.
- **Containment is verified, never supplied.** The registry places a resource from
  Nora's own configuration and the platform's own report of where a channel lives,
  never from a name a caller or a model passes.
- **The primary unit** is a setting of exactly one unit. A direct message is a room of
  it ([direct messages](direct-messages.md)).

## Declared and discovered

Workspaces, units, spaces and individually listed rooms are **declared** by the
operator. A space's rooms are **discovered**: its platform adapter reports the
channels the container holds, and each becomes a room of the space, named by its
channel.

- **Discovery registers; it never grants.** A discovered room is reachable only
  through what [access](access.md) allows on it or on an ancestor.
- An excluded channel is never registered, so no grant can reach it.
- A discovery read states its completeness. A room missing from a stale, partial or
  failed read is unavailable, never removed and never treated as empty.
- In a Discord space, text, announcement and forum channels are rooms; they are
  mention-only unless named ambient, an operator opt-in like any room's. A collision
  of channel names fails closed for that channel.
- A thread, including a forum post, is never a resource. Its messages belong to the
  parent channel's room and carry the thread's id, so a reply goes back into it.

## Settings

A resource carries settings that describe it: a label and description, the home
room, mention-only or ambient, the tools a room may use, a room's location
disclosure, and which unit is primary. Settings are not grants. Who may speak, view
or manage is never a setting; it is a statement in [access](access.md).

## One registry in both backends

The registry is Nora's, and the operator's configuration declares it under either
backend. The managed backend receives the registry's containment, so its
inheritance follows the same tree; a grant store never creates a resource or a
parent of its own. A grant on an address the registry does not hold is refused, not
stored.

Workspace structure and a unit's workspace binding change only at a restart
([access](access.md#live-policy-change)).
