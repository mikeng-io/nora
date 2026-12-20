---
class: design
subject: "the contracts of Nora's API: what each holds, who owns and serves it and who may call it"
owns:
  - API contracts
  - API collection: "one named set of resources in a contract, owned by one area, which alone decides what a resource in it says"
  - operation kind: "one named change a contract offers, owned by one area, which alone carries it out"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/location/README.md, rel: uses}
  - {to: docs/design/documents/README.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/social/README.md, rel: uses}
---

# Contracts

A contract is one namespace with a stated set of callers. A caller its row does not
name has no route to it, whatever network it is on.

| contract | holds | served by | called by |
|---|---|---|---|
| `graph` | what Nora holds, read only | the app | people, MCP |
| `intake` | what happened, for Nora to take in | the app | people, MCP where allowed, bridges, collectors, the wake gate, the operator for corrections |
| `presence` | where people are and have been, and what they are doing online | the app | people |
| `documents` | documents, their revisions, files and media | the app | people, MCP |
| `management` | identities, accounts, sessions, rooms and access statements | the management service, in the app | people, bridges for [roster synchronisation](../identity/access.md#roster-synchronisation), the identity service to have a [sign-in code](../web/sign-in.md) delivered, the operator at installation level |
| `system` | a process's health, tools, skills and doctrine; its queues, reload and pause | every process of Nora's | people; the operator for anything that changes a process |
| `platform` | [sends, reactions, reads and custody](../platform/README.md) on one platform account | each bridge | the app |
| `sources` | reading outside on Nora's behalf, and the social writes that go out the same way | each reader, writer and collector | the app |
| `voice` | a voice connection, what it plays and what it reports ([voice](../voice/README.md)); a [venue](../web/venue.md) session | each audio controller, and the process that owns its connection | the app, a bridge that holds the connection, the controller for its reports only, people for their own part in a venue only |
| `computer` | the [computer](../computer/README.md)'s commands, browser and exports | the computer's own service | the app |

**People** means a signed-in person, through the portal, the command line or any other
client: the contract does not know which. What they reach is decided by
[access](../identity/access.md), never by the client.

## Who owns what

A contract is how the outside finds something. It is not an area and owns no rule. Each
collection and each operation kind has **one owning area**, which defines it, decides who
sees it and carries it out. A contract may gather collections of several areas; a
collection is never shared by two.

| contract | collections | operation kinds | owner |
|---|---|---|---|
| `graph` | threads, claims, situations, lessons | none | memory |
| | messages, rooms as a reader sees them | none | conversation |
| `intake` | | message, pick, approval | conversation |
| | | stop, dispute, forget, correction | memory |
| | unplaced events | an event, a roster observation or a reading from a source | the source's area |
| `presence` | positions, stays, trips, places, time together | none | location |
| | activity | none | people |
| `documents` | documents, revisions | publish, revise, restore, archive, delete | documents |
| | files | none | computer for its exports, media for what was sent or made |
| `management` | identities, accounts, sessions, grants to MCP clients, rooms, statements | register, profile, link, unlink, grant, retract, suspend, end a session, deliver a code | people |
| `system` | health, tools, skills, doctrine, queues | reload, pause, resume, maintain, clear a halt | the process that serves it |
| `platform` | account, rooms, members, messages | send, edit, react, withdraw | platform |
| `sources` | posts, profiles, places, provider memberships | refresh | the area that asks |
| | | engage, relate, publish | social |
| `voice` | connections, queue, venue sessions | join, leave, say, play and its controls, report | voice |
| `computer` | sessions, commands, files, exports | run, write, browse, import, export, cancel | computer |

This table names the sets; the [contract document](conventions.md#versions) holds each
one's exact name and shape.

## Reading

- `graph` and `presence` are read under the [query engine](../cognition/query-engine.md#authority)'s
  member and subject authorities for a person.
- A thread is one of Nora's own [presentations](../cognition/graph.md#presentations),
  so it is a resource of `graph`. A page is not.
- **The unit bounds the whole answer.** What someone wrote or owns is found in the unit
  it belongs to, and is not a way to see it from another.
- A coordinate is returned by one read only, the [map read](../location/README.md#the-map-read).

## Telling Nora something

Everything a person does that Nora should know of is one `intake` operation that
records an [item](../cognition/graph.md#five-kinds) as theirs: a message, a pick, a
stop, an approved draft, a dispute, a request to forget. Where code can settle it, such
as a [stop](../web/threads.md#what-a-person-can-do), it has taken effect when the
operation completes. Where it needs meaning, it is recorded and Nora takes it up.

- **One way in, not one handler.** `intake` authenticates, recognises a repeat and
  records; the area that owns the kind does the rest.
- A bridge and a collector use the same contract. An event may also reach it over the
  durable queue; the route changes how surely it arrives, never what it means.
- What another system sent is translated into Nora's own typed event before it is
  submitted. Its native shape goes no further than the process that received it.
- A caller may submit only the kinds it is registered for. A person submits only as
  themselves. A correction is the operator's alone: it retires a
  [lesson](../cognition/learning.md), and is recorded as theirs.
- An event that cannot be placed is recorded as unplaced, never dropped and never
  guessed into a room.

## Between Nora's own parts

`platform`, `sources`, `voice` and `computer` connect Nora's own processes; a person
reaches only their [venue](#sound) part of `voice`. They follow the same conventions, so a
bridge in any language is checked by the same suite. No contract calls back up: a bridge
never reads the graph, and what it needs arrives in the operation it was given.

- A bridge's *confirmed* is this contract's *complete*, said to the app: the platform took
  it. The [act](../cognition/acts.md) counts once observe has recorded it, and only that is
  shown to a person.
- A social write passes the [action boundary](../social/actions.md), which checks it again
  for itself. A halt it has raised is cleared by the operator, through `system`.
- Speech to text, the embedder and other software Nora runs but did not write keep their
  own protocols. They are behind an adapter, not in the API.

## Sound

- A controller tells the process that owns its connection what happened, such as a track
  that ended, as a report operation carrying the event's own identity, the playback and
  the [connection's generation](../voice/README.md#the-controller). It is applied once,
  however often it is sent.
- Words the wake gate heard are an `intake` operation of the wake gate's.
- A live stream of sound is opened by an operation and belongs to the caller that opened
  it. Its frames are the stream's own, and it ends when the caller's access does. The
  computer's browser connection is opened and ended the same way.
- A person may join and leave a venue they may view, send their own microphone and hear
  the rest. They hold none of a controller's operations.

Building, deploying and restarting Nora belong to the deployment, never to the API.

A new subject joins the contract it fits. A new contract is a change to these tables.
