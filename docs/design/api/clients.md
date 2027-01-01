---
class: design
subject: "the derived clients of Nora's API: the portal, the shared contract-driven client engine, the command line and the MCP server"
owns:
  - client engine: "the shared contract-driven core (`clients/`) that reads `/v1/contract` and serves both the command line and the MCP server without importing Nora"
  - command line: "the `nora` command: a caller of Nora's API driven by `/v1/contract`, with a small hand-written set of host commands for when Nora is not running"
  - MCP grant: "an MCP client's client sign-in: a person's permission for that client to call Nora's API for them, naming the operation kinds allowed"
  - MCP server: "an entry point over the shared client engine that offers allowed parts of Nora's API to an outside model as MCP tools, on behalf of one person"
area: web
links:
  - {to: docs/design/api/callers.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
  - {to: docs/design/api/conventions.md, rel: uses}
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/obs/audit-log.md, rel: uses}
  - {to: docs/design/principles.md, rel: uses}
---

# Derived clients

Every client of [Nora's API](README.md) derives from `/v1/contract` and adds no route and no
rule. What separates daily use, host operations and outside models is the
[door and caller](callers.md#two-doors-one-api) behind the request, never duplicated client logic.

| client | door and caller | built from | for |
|---|---|---|---|
| **portal** (`portal/`) | public door, browser session and [fresh proof](../web/sign-in.md#fresh-proof) | generated from `/v1/contract` | daily human use, [live changes](conventions.md#live-changes), the [control panel](../web/control-panel.md) and every act that needs fresh proof |
| **command line** (`nora`) | private door (operator credential) or public door (person's [client sign-in](callers.md#client-sign-in)); plus offline host commands (`host_cli/`, `app/`) | [client engine](#the-client-engine) (`clients/`) | host operations, maintenance, scripting and host bootstrap when Nora is stopped |
| **MCP server** | public door (person's [MCP grant](#mcp)) | [client engine](#the-client-engine) (`clients/`) | outside models and agents: application usage, data reads and writes, and granted control |

## The client engine

The command line and the MCP server share one contract-driven **client engine** (`clients/`),
which imports nothing of Nora's but her version.

- **One discovery path.** At runtime it fetches `/v1/contract` from the server it talks to,
  reads the `x-nora-*` metadata and schemas ([conventions](conventions.md#versions)), and
  resolves reads, queries and [operations](conventions.md#paths-and-methods).
- **Two thin skins over what the door opens.** The command line turns discovered routes into
  `nora get` and `nora do`; the MCP server turns the routes and kinds opened to its
  [MCP grant](#mcp) into MCP tools. Each skin offers only what the server's contract document
  opens to its caller.
- **Role follows the door and credential.** The engine holds no authorization or egress rules.
  Nora's door decides what a request sees and may do from the credential and
  [client class](callers.md#client-sign-in) behind it.
- **Outside models connect through the MCP server.** Whoever holds a person's command-line
  sign-in acts with that person's full read access — Nora cannot tell a person typing in a
  terminal from a process running there — so a person keeps their command-line sign-in for
  their own terminal and scripts, and connects outside models through the MCP server with an
  MCP grant. A script or hook whose output an outside model reads is such a model: it holds an
  MCP grant.

## The portal

The [portal](../web/README.md) is a caller like any other. Its client is generated from the
contract document, and it puts its screens together itself. It owns the browser session, the one
[fresh-proof](../web/sign-in.md#fresh-proof) ceremony, and subscriptions to
[live changes](conventions.md#live-changes).

## The command line

`nora` drives Nora through the [client engine](#the-client-engine) while she runs, and holds a
small set of host commands for when she is stopped or must not be needed.

| command | is |
|---|---|
| `nora get {collection} [id]` | a one-shot read (page, item or contract query) |
| `nora do {contract}.{kind}` | an operation; it waits for the outcome and exits by it |
| `nora login {server}`, `nora logout` | the person's [client sign-in](callers.md#client-sign-in) at one Nora, for this device |
| `nora mcp`, `nora mcp login {server}`, `nora mcp logout` | the [MCP server](#mcp) on standard input and output, and the person's [MCP grant](#mcp) for it on this device |
| `nora init`, `up`, `down`, `status`, `logs`, `platform`, `upgrade`, `doctor` | offline host commands that run her with Docker Compose: making an installation with its inside secrets, starting and stopping it, choosing its chat platforms, taking up a release and finding what is wrong (`host_cli/`) |
| `nora instance`, `setup`, `config`, `auth`, `db` | offline host commands on what she holds at the host: adding an [instance](../system/README.md#instances), her set-up link, her host facts, her own logins at providers, her [services' credentials](callers.md#her-services) and her database migrations (`app/`) |

- **Names are part of the contract.** Each collection and each operation kind has one stable
  name in `/v1/contract`. Renaming one is a breaking change.
- **Only a caller while Nora runs.** Generated commands reach Nora through a door and hold none
  of her code. Work on what Nora holds while she runs is an API operation through the private or
  public door, never a command that opens her database directly.
- **What runs her does not need her.** `host_cli/` imports nothing of Nora's, so it can be
  installed where there is Docker and none of her code. What needs that code or her database, such as a
  migration or the set-up link, it asks of her own command in her container. It deletes nothing
  she knows.
- **Installed without her as `nora-cli`.** That distribution (`packages/nora-cli/`) is `clients/`
  and `host_cli/` under one `nora` command, at Nora's own version. Of each command that needs her
  code it says how to run it in her container.
- **Two doors, stated plainly.** At the host it uses the operator credential on the private door
  for operations and maintenance (`system`, `management` at instance level, `graph` lessons,
  `intake` corrections and naming, `unplaced-events`); elsewhere it uses a person's client
  sign-in on the public door. It states which of the two it is using.
- **Signing in** uses OAuth's device authorization grant ([client sign-in](callers.md#client-sign-in)).
  The command line keeps one sign-in per server under the instance's name where only that user
  can read it; `--instance` chooses among them, else the default. `nora logout` removes the
  registration at the issuer before forgetting it, and keeps it if asking again could end it.
- **A sign-in goes only where its server may lead it.** For the command line and MCP alike
  (`clients/issuer.py`), signing in and out call addresses over TLS only, except on this very
  device. A server elsewhere never names this device to them by an address or as `localhost`.
  A kept sign-in is used and renewed by the same rule, and so is the page a person is shown to
  approve one. An address that is refused is sent nothing, not even to end the registration; logout
  then forgets the sign-in here and says that it may still be live.
- **No fresh proof or chat administration on a client sign-in.** On the public door, acts
  needing [fresh proof](../web/sign-in.md#fresh-proof) are refused (do them in the portal, or as
  the operator on the private door), and marked [chat
  administration](../identity/administration.md#where-it-is-asked) is never carried out from the
  portal room.
- **Output for people and scripts.** Human-readable by default and the contract's own JSON on
  request, so a script reads the exact shape the portal does. Credentials submitted at the host
  are read from standard input ([credentials](../system/connections.md#credentials)).

## MCP

The **MCP server** offers allowed reads and granted operations as MCP tools, built on the same
[client engine](#the-client-engine) as the command line: all of them, or the part it is
started for. It adds no route, no rule and no offline host command.

- **Connected by an MCP grant.** Approved in the browser with OAuth authorization code and PKCE
  and [fresh proof](../web/sign-in.md#fresh-proof), bound to that person, that client, this Nora,
  the `mcp` [client class](callers.md#client-sign-in) and the operation kinds allowed.
- **Kept apart from the command line's sign-in.** `nora mcp login` takes the browser's answer on
  this device alone and keeps the grant in a store of its own (`clients/mcp_login.py`), readable by
  that user only. The MCP server uses that grant, or one its environment gives it, and nothing
  else: the command line's sign-in and the operator credential are refused, never a fallback. So
  no outside model reads what only a person's own terminal may.
- **Renewed by the MCP server, and only as an MCP grant.** It renews the kept grant when it runs out
  or is refused, one process at a time, and uses a token only once Nora's own contract document has
  shown that it is an MCP grant. A grant that cannot be renewed calls nothing, and the model is told
  so. `nora mcp logout` removes the registration at the issuer before forgetting it, and keeps it if
  asking again could end it.
- **Fail-closed on writes and per-kind opt-in.** Each operation kind declares whether an MCP
  client may be granted it; silence means no, enforced both at approval and at the door. An MCP
  grant that names no kinds is read-only, and it can never submit a kind that needs fresh proof.
- **Acts for one person only**, never for the instance, and never with more than that person may
  do at that moment ([client sign-in](callers.md#client-sign-in)).
- **Application usage, data and granted control.** An MCP client reaches only what
  [contracts](contracts.md) explicitly open to MCP across `graph`, `intake`, `files`, `music`
  (list control alone, never device playback or audio bytes) and read-only `system` status
  (`health`, `installations`, `tools`, `skills` at the non-administrative view). It never reaches
  `presence`, `management`, process-changing `system` operations or [live
  changes](conventions.md#live-changes). A path or kind that is closed to it, or that its grant does not
  name, reads as one that does not exist.
- **It can be started for a part of what its grant opens**, because an outside model chooses better
  among few tools. Narrowed to named contracts, such as `graph` alone, it lists only the
  collections and granted operations of those. Bound to one unit, it fills in `unit` on every call
  that takes one and does not ask the model for it, and leaves out the `rooms` of `graph`, which tell
  the units there are. Whichever part it is started for, `rooms` stays, for that unit where one is
  bound, whenever a tool still offered needs a room.
- **That focus is never a security boundary.** It takes tools out of the model's sight, at the
  client, and nothing out of the grant's reach. The public door still asks for the grant, the `mcp`
  class, clearance and egress on every request, as if nothing had been narrowed.
- **What it returns leaves Nora**, to a model someone else runs. So it is
  [egress](../cognition/boundaries.md#egress): it receives no internal or location row, nothing
  from a direct room, no deed or ended intention ([threads](../web/threads.md#who-sees-a-thread)),
  no coordinate, no personal face reference or picture mark, no original video or unstripped file
  metadata, and no management, setup, queue or credential data, whatever the person themselves
  could see. The [clearance](../principles.md#who-may-know-what) of the person is narrowed before
  anything is read, so what is left out is neither counted nor hinted at, not by where a page ends
  either, and what it may not read of the graph it cannot change. A file goes out only where Nora has
  looked through it and nothing in it tells where it is from; one she cannot look through stays.
- **Closed unless opened.** Every route, every part of an answer and every operation kind states
  whether an MCP client may use it; anything that says nothing is withheld, so an addition never
  leaks or becomes callable by accident. The public door serves an MCP client a filtered
  `/v1/contract` containing only what is opened to it and named by its grant.
- **What it does leaves a trace.** Each operation it submits of a kind that is opened to it and
  granted is in the [audit log](../obs/audit-log.md) as its person's own, with the client sign-in it
  came through, so a grant somebody was tricked into tells what was done by it.
- **Nora enforces every limit**, on every answer and file, from the authenticated caller and
  client class behind the token. The MCP server is not trusted to filter answers or enforce scope.

## Why this shape

- **One engine for the command line and MCP.** Both consume `/v1/contract` without screens.
  Sharing discovery, argument validation and operation calls avoids maintaining two parallel
  clients while keeping the contract surface consistent.
- **Role by door, credential and client class, not by separate feature sets.** Operator
  maintenance and personal use call one API; the private door separates host authority from
  internet callers, and the recorded `mcp` class separates outside models from a person's own
  terminal.
- **A focused view of the graph, not a server for it.** An outside agent that works on the graph
  needs fewer tools, not another way in: a second server would bring a second sign-in and decide
  clearance again. The same `situations` and `holdings` [queries](contracts.md#reading) serve the
  portal, a hook that an outside coding agent runs once, and a model that asks through a focused
  MCP server. The last two hold an [MCP grant](#mcp), since both answers leave Nora. All of it
  only reads: what the graph holds is written from `intake` and by Nora's own loops. Her
  [plugins](../agent/plugins.md) face inward, adding sources and actions to her, and are no part
  of fitting her into another agent.
- **Fresh proof in the portal alone.** One browser ceremony leaves one place to defend against
  phishing and prompt injection and keeps both derived clients small.
- **Fail-closed MCP grants and egress.** An outside model can be steered by untrusted text it
  reads, so reads, fields and operation kinds all default to closed, and `management`,
  `presence` and private rooms stay off MCP entirely.
