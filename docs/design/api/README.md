---
class: design
subject: "Nora's API: the one interface everything outside a process uses to read her or to tell her something"
owns:
  - Nora's API: "the one interface through which every caller, the portal and the command line included, reads Nora or tells her something"
  - contract: "one namespace of Nora's API, named for what it holds, with one owner, one set of implementers and a stated set of callers"
  - contract document: "the machine-readable description of every contract, generated from the types Nora serves and served by Nora herself"
area: web
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Nora's API

Nora has one API. The [portal](../web/README.md), the command line, an MCP client,
a platform bridge and anything built later are all callers of it, under the same
rules. None of them has an interface of its own, and none reads Nora's stores.

## Parts

| part | is | defined in |
|---|---|---|
| **conventions** | the paths, methods, answers, outcomes, paging, versions and live changes every contract follows | [conventions](conventions.md) |
| **contracts** | what each namespace holds, who serves it and who may call it | [contracts](contracts.md) |
| **callers** | how a caller proves who it is, which door it uses, and how the portal, the command line and MCP derive from the contract document | [callers](callers.md) |

## Invariants

- **Named for what it holds, never for who calls it.** No path, type or answer
  belongs to one caller. A screen that needs three things makes three reads.
- **It returns resources and Nora's own presentations, never a page.** Layout and
  composition are the caller's.
- **Nora decides.** Who is asking and what they may see or do is established by Nora
  on every request. A caller's own checks are a courtesy to its user and protect
  nothing.
- **The unit is the read boundary.** A request names its unit and is answered inside
  it ([boundaries](../cognition/boundaries.md)).
- **One owner.** Each collection and each kind of change has
  [one owner](contracts.md#who-owns-what), which decides what it says and who sees it. The API carries it and adds no rule.
- **One way in.** What happened reaches Nora only through `intake`. The graph has no
  write route: understanding is written by the loops.
- **Absence and failure never look alike.** A read that cannot be made is
  unavailable, never empty.
- **One contract document.** Every client is generated from it or checked against it,
  so a drift fails the build.
- **No private shortcut.** Something a caller needs and cannot get is an addition to a
  contract, available to every caller allowed to call it.

## Where it lives in the code

Areas and layers are [ADR 0037](../../adr/0037-code-is-grouped-by-area-and-depends-inward.md)'s.

| part | owner |
|---|---|
| outcomes, and what an operation is and how it moves | `domain/`, the shared kernel, which knows nothing of HTTP |
| the shape of requests and answers, the doors, change notices, the contract document | `web/`, which is given its handlers and builds none |
| a collection or an operation kind an area owns | that area: rules in `domain/`, the use case in `app/`, the route and its types in `adapters/`, put together in `wire.py` |
| a collection or an operation kind of the shared runtime | the runtime package that does the work |
| who a caller is, sessions, grants and proof | `people/` |
| gathering the areas' routes and opening the doors | `app/`, the composition root |
| the command line's generated commands, and other clients | `clients/`, which imports nothing of Nora's |
| the command line's own commands for the host | `app/` |

## Why this shape

- **One API, not one per app.** An interface made for one screen is rebuilt for the
  next caller, and each copy decides access again.
- **Contracts, not a gateway.** Each contract is served by the process that does the
  work. A gateway would be a second hop and a second owner of every access decision.
- **The command line proves it.** A second caller with no screens shows at once when an
  answer was shaped for a page.
