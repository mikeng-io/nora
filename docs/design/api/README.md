---
class: design
subject: "Nora's API: the one interface everything outside a process uses to read her or to tell her something"
owns:
  - Nora's API: "the one interface through which every caller, the portal and the command line included, reads Nora or tells her something"
  - contract: "one namespace of Nora's API, named for what it holds, with one set of implementers and a stated set of callers"
  - contract document: "the machine-readable description of what one process serves, generated from the types it serves, and the one description put together from all of them"
  - federation: "one standard for every interface of Nora's, served by many processes, with nothing in front of them"
area: web
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Nora's API

Nora has one API: one standard, served by many processes. The [portal](../web/README.md),
the command line, an MCP client, a platform bridge and anything built later are all callers
of it, under the same rules. None of them has an interface of its own, and none reads
Nora's stores.

## One standard, many servers

The API is a **federation**. What is one is the standard; what is many is who serves it.

| the same everywhere | each process's own |
|---|---|
| the [conventions](conventions.md): paths, names, outcomes, operations and their read-back, paging, versions | the [contracts](contracts.md) it serves, and the work behind them |
| how a [caller](callers.md) proves who it is, and that nothing in a request may name another | which callers it admits |
| the shape of the contract document | its own contract document, generated from the types it serves |
| one suite that holds any server to all of this, in whatever language it is written | when it starts, stops and fails |

- **A process serves its own contracts**, at its own address in Nora's network: a bridge its
  platform, a controller its sound, the computer its commands. Nora serves the contracts
  people call.
- **Nothing stands in front of them.** A caller goes to the process that does the work, so one
  that is down takes only its own contract with it.
- **A name means one thing within a contract**, whoever serves it. Two processes that serve the
  same part, as the bridges do, serve the same document, but for what each says it does not
  offer. What one cannot do is *unsupported*, said beforehand in its document and again when it
  is asked.
- **One description is put together from the parts** when Nora is built, and the build fails
  where two parts disagree on a name or a shape. Clients in Nora's own code are generated from
  it or checked against it. The public door serves the part of it that its callers may call,
  so it tells nobody outside what runs inside.

## Parts

| part | is | defined in |
|---|---|---|
| **conventions** | the paths, methods, answers, outcomes, paging, versions and live changes every contract follows | [conventions](conventions.md) |
| **contracts** | what each namespace holds, who serves it and who may call it | [contracts](contracts.md) |
| **callers** | how a caller proves who it is, the two doors, services, OAuth client sign-in and apps | [callers](callers.md) |
| **clients** | how the portal, the command line and the MCP server derive from the contract document and share one client engine | [clients](clients.md) |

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
  [one owner](contracts.md#who-owns-what), which decides what it says and who sees it.
  The API carries it and adds no rule.
- **One way in.** What happened reaches Nora only through `intake`. The graph has no
  write route: understanding is written by the loops.
- **Absence and failure never look alike.** A read that cannot be made is
  unavailable, never empty.
- **One contract document, put together from every server's.** Every client is generated from
  it or checked against it, so a drift fails the build.
- **No dialect.** A process of Nora's that is asked over a network answers by the standard, but
  for [models behind an adapter and what others send](contracts.md#between-noras-own-parts).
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
| the shared client engine driving the command line and the MCP server | `clients/`, which imports nothing of Nora's but her version |
| the command line's offline commands for the host | `host_cli/`, which runs her with Docker and imports nothing of Nora's; `app/` for what needs her code |

## Why this shape

- **One API, not one per app.** An interface made for one screen is rebuilt for the
  next caller, and each copy decides access again.
- **A federation, not a gateway.** A gateway would be a second hop, a second owner of every
  access decision and one place whose failure takes everything. A standard without a gateway
  gives a caller the same thing, one way to ask, and leaves each part to stand alone.
- **The command line proves it.** A second caller with no screens shows at once when an
  answer was shaped for a page.
