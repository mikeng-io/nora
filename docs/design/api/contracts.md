---
class: design
subject: "the contracts of Nora's API: what each holds, who serves it and who may call it"
owns:
  - API contracts
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/location/README.md, rel: uses}
  - {to: docs/design/documents/README.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
---

# Contracts

A contract is one namespace with one owner. A caller its row does not name has no
route to it, whatever network it is on.

| contract | holds | served by | called by |
|---|---|---|---|
| `graph` | what Nora holds, read only: [threads](../web/threads.md), claims, situations, the messages of a room | the app | people, MCP |
| `intake` | what happened, for Nora to take in | the app | people, MCP where allowed, bridges, collectors, the wake gate |
| `presence` | current positions, stays, trips and time together | the app | people |
| `documents` | documents, their revisions, files and media | the app | people, MCP |
| `management` | identities, accounts, sessions, rooms and access statements | the management service | people, bridges for [roster synchronisation](../identity/access.md#roster-synchronisation), the operator at installation level |
| `operations` | a process's health, tools, skills and doctrine; its queues, reload and pause | every process of Nora's | people; the operator for anything that changes a process |
| `platform` | [sends, reactions, reads and custody](../platform/README.md) on one platform account | each bridge | the app |
| `voice` | a voice connection, what it plays and what it reports ([voice](../voice/README.md)); a [venue](../web/venue.md) session | each audio controller, and the process that owns its connection | the app, a bridge that holds the connection, the controller for its reports only, people for their own part in a venue only |
| `computer` | the [computer](../computer/README.md)'s commands, browser and exports | the computer's own service | the app |

**People** means a signed-in person, through the portal, the command line or any other
client: the contract does not know which. What they reach is decided by
[access](../identity/access.md), never by the client.

## Reading

- `graph` and `presence` are read under the [query engine](../cognition/query-engine.md#authority)'s
  member and subject authorities for a person.
- A thread is one of Nora's own [presentations](../cognition/graph.md#presentations),
  so it is a resource of `graph`. A page is not.
- A coordinate is returned by one read only, the [map read](../location/README.md#the-map-read).

## Telling Nora something

Everything a person does that Nora should know of is one `intake` operation that
records an [item](../cognition/graph.md#five-kinds) as theirs: a message, a pick, a
stop, an approved draft, a dispute, a request to forget. Where code can settle it, such
as a [stop](../web/threads.md#what-a-person-can-do), it has taken effect when the
operation completes. Where it needs meaning, it is recorded and Nora takes it up.

- A bridge and a collector use the same contract. An event may also reach it over the
  durable queue; the route changes how surely it arrives, never what it means.
- A caller may submit only the kinds it is registered for. A person submits only as
  themselves.
- An event that cannot be placed is recorded as unplaced, never dropped and never
  guessed into a room.

## Between Nora's own parts

`platform`, `voice` and `computer` connect Nora's own processes; a person reaches only
their [venue](#sound) part of `voice`. They follow the same conventions, so a bridge in any language is checked by the same suite. No
contract calls back up: a bridge never reads the graph, and what it needs arrives in the
operation it was given. A bridge's *confirmed* is the API's *complete*.

## Sound

- A controller tells the process that owns its connection what happened, such as a track
  that ended, as a report operation carrying the event's own identity, the playback and
  the [connection's generation](../voice/README.md#the-controller). It is applied once,
  however often it is sent.
- Words the wake gate heard are an `intake` operation of the wake gate's.
- A live stream of sound is opened by an operation and belongs to the caller that opened
  it. Its frames are the stream's own, and it ends when the caller's access does.
- A person may join and leave a venue they may view, send their own microphone and hear
  the rest. They hold none of a controller's operations.

Building, deploying and restarting Nora belong to the deployment, never to the API.

A new subject joins the contract it fits. A new contract is a change to this table.
