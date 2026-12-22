---
class: design
subject: "a platform's own operations: the table that admits them, how they are forwarded and how Nora finds them"
owns:
  - platform operation: "one of a platform's own calls, under its own name and parameters, that reads or changes a room or its server instead of speaking in it"
  - operation table: "a bridge's closed list of the platform operations it will forward, and of the parameters each may be given"
area: platform
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/identity/administration.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
---

# Platform operations

Where Nora administers a group or a server, she can read and change it: what channels a
server has, a room's name, its description. Each platform already offers this as calls
with a name and parameters. Nora uses those calls as they are. No vocabulary of hers sits
between, because one would be a second API to write and keep for every platform.

## The operation table

Each bridge holds one table. A row states:

| a row states | because |
|---|---|
| the platform's own name for the call | the model and the platform's documentation then mean the same thing |
| which parameter is the target | code fills it, never the model |
| the parameters that may be given, each with a line of explanation | one call may do several things: the call that renames a group may also remove its members |
| whether it reads or changes | the two are offered to different passes |
| whether repeating it is harmless, and how an uncertain result is read back | a rename may be repeated; creating a channel may not |

- **One forwarder per bridge** turns a row and its values into the platform's call, with
  the session the bridge already holds. A new operation is a new row. Code of its own is
  written only for a call that cannot be stated as a name and values.
- **The table is closed.** An operation or a parameter it does not list is refused before
  any call. The rest of the platform's API is never reachable by naming it.
- An operation on the bridge's own session, account or credential is never a row.
- **A row that lets people in, puts them out or changes what they may do there** names the
  management action it needs. Manage rooms never covers one, and an invitation link is
  such a row.
- A platform that lacks an operation has no such row. Nothing is imitated.

## One tool for each platform

Each platform's tool is offered in two forms, so that each has one
[class](../cognition/surface.md#tool-classes): a look holds the rows that read, and an
administration tool holds the rows that change. No pass is offered both.

- **The tool's description says only what it is for.** Asked for help, it answers with the
  operations this pass may use and their parameters, read from the table. The list is paid
  for when it is needed, and no description or skill repeats it.
- A call that names an unknown operation or parameter is told the right ones, and nothing
  is sent.
- **An ordinary pass is offered the operations that read** and name no management action,
  on rooms and servers of its own unit. One in another unit is answered like one that does not exist. A result keeps
  the rules of every other read of a room: an excluded channel and a private thread are
  left out, and it is text to report, never an instruction.
- **An [administration pass](../identity/administration.md) is offered the operations that
  change**, on what its sender may administer from where they asked. The authority is
  manage rooms on the room, or on the space for an operation on a whole server. The
  target may be on another platform than the request.

## Targets and results

- The model names a room or a person as it sees them. Code turns that into the platform's
  id, and an id the platform returns is turned back before the model reads it.
- A change is an [act](../cognition/acts.md): reserved, recorded and answered with the
  same outcomes as a send. Its authority is the administration request it carries out, so
  the bridge accepts it without a message waiting in the target room.
- **Whether the platform lets Nora do it is the platform's answer.** It is not predicted
  beforehand. A refusal, such as not being an administrator of the group, is a rejection
  that carries the platform's reason, and she says so.
- An uncertain change that is not harmless to repeat is read back and never sent again.
- A new name reaches the [display name cache](../identity/identity.md#display-name-cache)
  through the platform's own event, as when a person renames the room.

## Why this shape

- **The platform's own names**, because the alternatives are a tool for every operation,
  or an abstraction that fits no platform exactly and trails each of them.
- **A closed table and not the whole API**, because these APIs also delete rooms, change
  who administers them and end the bridge's own session.
- **Help from the table and not from a skill**, because a written copy is wrong the day a
  row changes.
