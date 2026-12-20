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
| `intake` | what happened, for Nora to take in | the app | people, MCP where allowed, bridges, collectors |
| `presence` | current positions, stays, trips and time together | the app | people; MCP without positions |
| `documents` | documents, their revisions, files and media | the app | people, MCP |
| `management` | identities, accounts, sessions, rooms and access statements | the management service | people, bridges for [roster synchronisation](../identity/access.md#roster-synchronisation) |
| `operations` | a process's health, tools, skills and doctrine; its queues, reload and pause | every process of Nora's | people; the operator for anything that changes a process |
| `platform` | [sends, reactions, reads and custody](../platform/README.md) on one platform account | each bridge | the app |
| `voice` | a voice connection and what it plays ([voice](../voice/README.md)) | each audio controller | the app, a bridge that holds the connection |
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

`platform`, `voice` and `computer` are called only by Nora's own processes. They follow
the same conventions, so a bridge in any language is checked by the same suite. No
contract calls back up: a bridge never reads the graph, and what it needs arrives in the
operation it was given. A bridge's *confirmed* is the API's *complete*.

Building, deploying and restarting Nora belong to the deployment, never to the API.

A new subject joins the contract it fits. A new contract is a change to this table.
