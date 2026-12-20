---
class: adr
subject: Nora has one API; the portal, the command line and MCP are callers of it, derived from one contract document
owns: []
---

# 0045 · Nora has one API, and every client derives from it

- **Status:** accepted (operator, 2026-12-20)
- **Date:** 2026-12-20
- **Related:** [0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md)
- **Index:** none until built

## Context

Nora's interfaces grew one caller at a time. The portal's routes are named after it and some
answer one screen; management, bridge health and spoken input sit under the same name. Each
bridge, the voice controller, the computer and the social reader answer in words of their own.
The command line reads the database directly. An MCP server or any new client would need another
interface, with its own idea of who may see what.

The operator ruled on 2026-11-23, and again on 2026-12-20, that management, operation and the
graph are exposed through one integrated API that MCP derives from, and that it is universal, not
dedicated to the web app. A command line is generated from it.

## Decision

1. **One API, in contracts named for what they hold.** No route belongs to one caller. Each
   collection and each kind of change has one owner; a contract owns no rule.
2. **One contract document, generated from the types Nora serves.** The portal's client, the
   command line and the MCP tools are generated from it; a bridge in another language is checked
   against it.
3. **Two doors over the same routes.** The public one accepts only a person's session, or the
   grant a person gave an MCP client. Services and the operator use the private one. A door
   establishes the caller for every route behind it.
4. **Every change is an operation with one closed set of outcomes; every event enters through
   intake.** The graph has no write route.
5. **No gateway.** The process that does the work serves the contract. The API starts beside
   the loops and can become its own process, if measurement shows pages waiting on her thinking.
6. **An old route goes when its last caller has moved**, never by date.

## Consequences

- A capability added once is in the portal's client, the command line and MCP.
- Access is decided in one place for all of them.
- A person can use Nora from a terminal, and a script can do what the portal does.

**Worse**

- **A screen may need several reads** where a route made for it needed one.
- **The contract is public to every client**, so a rename is a breaking change and costs a version.
- **The first screen waits** for the conventions and the contract document to exist.
- **Two vocabularies live side by side** until the bridges, voice and the computer have moved.

## Rejected

- **An API for the portal, and others later.** It is what the old portal has, and the next client
  would start again.
- **GraphQL.** One flexible query language would have to prove scope, cost and partial answers for
  every shape a client can ask for; the contracts prove them for each read.
- **A gateway in front of the services.** A second hop, and a second owner of every access decision.
- **Exposing MCP as the API.** It is made for models: it has no live changes, and its answers leave
  for someone else's model.

Reopen the single public door if an outside developer, not a person Nora knows, ever needs access.
