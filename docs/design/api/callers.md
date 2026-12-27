---
class: design
subject: "the callers of Nora's API: how each proves who it is, the two doors, and the portal client, command line and MCP server derived from the contract document"
owns:
  - API caller: "the authenticated party behind a request: a signed-in person, an MCP client a person allowed, one of Nora's own services, or the operator at the host"
  - API doors: "the public door, which serves people and the MCP clients they allowed, and the private door, which serves Nora's own network"
  - service: "a process of Nora's own that calls her API under a credential of its own, registered by the instance and never an identity"
  - client sign-in: "what a client other than the browser holds to call one Nora for a person: standard OAuth issued by that Nora's own Ory Hydra, approved by the person in the browser, listed with their devices and ended there"
  - issuer: "Ory Hydra, run by each Nora at her own public URL or at an address of its own beside it: it holds the clients, approvals and tokens of client sign-ins, tells the apps who somebody is, and asks Nora who is signed in"
  - app: "a site of its own that the instance names: it learns from the issuer who somebody is, by a name and a number made for it, and reaches nothing of Nora's"
  - command line: "the `nora` command: a caller of Nora's API whose commands come from the contract document, with a few for when she is not running"
  - MCP grant: "an MCP client's client sign-in: a person's permission for that client to call Nora's API for them, naming the operation kinds allowed"
  - MCP server: "an entry point that offers parts of Nora's API to an outside model as tools, on behalf of one person"
area: web
links:
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Callers

## Who is asking

Nora establishes the caller once per request. Nothing in the request's body, path or
headers may name another.

| caller | proves itself by | acts as |
|---|---|---|
| **a person** | a live [session](../web/sign-in.md) in the browser, or the command line's [client sign-in](#client-sign-in) | themselves, with what [access](../identity/access.md) allows them now |
| **an MCP client** | the token of its [grant](#mcp), never the person's session | the person who gave the grant, within what they are allowed now, the kinds the grant names and the limits on [what leaves](#mcp) |
| **a service** | its own credential, shared with no other service | itself, within the contracts, collections, kinds, sources and platform account it is registered for; one bridge can never submit for another |
| **the operator at the host** | the operator credential, on the private door and, one for each, at a process they change | the instance: [management](../identity/access.md#scoped-authority) at its top, `system`, and Nora's lessons: reading them in `graph` and correcting them through `intake`; correcting who a picture [shows](../media/recognition.md#where-references-come-from), through `intake` |

**The door asks, not the route.** Every route behind a door has a caller established before
it runs, and none has a wider view to fall back on when that is missing. So a new route
cannot forget the check. The [sign-in steps](../web/sign-in.md#what-people-can-reach-of-it) are the
one closed set the door lets through before it knows a caller, since they are how a person
or a client becomes one. They are declared apart from the contracts, and no collection or
operation can be added among them. Some steps [need the browser's session](../web/sign-in.md#what-people-can-reach-of-it),
the [issuer's hand-offs](#client-sign-in) among them: the door establishes that person first, and
the step acts on nothing but that person's own proof or the waiting sign-in.

An [app](#apps) is not in the table: it learns who somebody is and calls nothing.

An unknown caller is told only that it is not signed in. A check that cannot be made is
unavailable, never a refusal and never a pass.

## Two doors, one API

Both doors serve the same routes from the same code. They differ in who is let through.

- **The public door** faces the internet. It accepts a person's session or a
  [client sign-in](#client-sign-in) and nothing else, and serves only the contracts
  [each may call](contracts.md). Her [issuer](#client-sign-in) is reached at the same URL,
  or at [an address of its own](#the-issuers-address).
  A service or operator credential is refused there, so one that leaks is useless from
  outside.
- **The public door is a process of its own** beside Nora, from the same image, and exactly
  one runs. The two share the database and the identity services, and never call each
  other: what passes between them is stored. A live call's sound and pictures it passes to the call host. It records a
  [sign-in code's request](../web/sign-in.md#a-sign-in-code), and
  [a person's message](../web/chat.md#one-conversation) with the turn it is owed. Nora
  takes both up, sends the code, answers the message and stores the answer, which the door
  reads and tells the person's open connections of. It also records whose portal is open, which she
  reads before she [notifies a device](../web/chat.md#notifications). While she is stopped a message waits
  for her, and a code's request lapses unless she is back within the code's lifetime.
- **The private door** listens only inside Nora's own network, the private one her
  instance's processes share. It is a listener apart from the public door's,
  reachable from nowhere outside that network and forwarded by nothing in front of the
  public door, so no rule written for one door opens the other. Her services and the operator
  use it, the operator from inside that network, and every call on it is authenticated:
  being on the network proves nothing.
- An operation that changes a running process is never served on the public door.

The browser is bound more tightly than other clients, because it sends its session by
itself: an operation, an upload, a page fault or a page visit is accepted from a browser only when the
request names the portal's own configured origin. One that names another, or none, changes nothing.

## Her services

A **service** is a process of Nora's own that calls her API in its own name: a bridge, a
collector, the wake gate, an audio controller, the [call host](../voice/live-call.md#parts), the projection publisher, and the app where it calls
theirs. It is part of the instance and never an identity. It holds no session, client sign-in
or grant, and [access](../identity/access.md) is never asked about it.

- **The instance registers it.** Its [host facts](../system/settings.md) name each service with
  the contracts, collections, kinds, sources and platform it may use; a bridge's account is its [connection's](../system/connections.md). Nothing a service sends
  widens that, and a process they do not name is an unknown caller.
- **One credential for each server it calls, issued at the host.** The operator issues them
  with `nora auth`, a [host command](#the-command-line), when the service is set up. They are
  kept among the instance's [secrets](../../operations/configuration.md). The
  deployment gives each service its own and no other's, and never the operator's.
- **A credential is good at one server only.** Whoever calls several processes, the operator
  included, holds one for each, and each process is given only what recognises its own callers.
  One that is compromised can call as itself where it is registered, and use nothing it was shown.
- **No operation issues, shows or replaces one.** Nothing a person, an MCP client or
  another service can do through the API yields a service credential.
- **Replacing one is the deployment's.** The operator replaces the secret, and the service
  and Nora take it up when they are next started. From then the old one is an unknown
  caller. The two are never both accepted: a service still holding the old one is told it
  is not signed in, and what it has [captured durably](../platform/README.md#inbound) waits.

## Client sign-in

A client other than the browser signs in with standard OAuth, against the Nora it talks
to: the command line, an MCP client, and in future another agent. The **issuer** is Ory
Hydra, beside Kratos and Keto. Each Nora runs her own, at her own public URL or [beside it](#the-issuers-address).
It holds the clients, the approvals and the tokens, and knows no person: who is asking is
Nora's to say, from the [session](../web/sign-in.md#the-session).

| client | OAuth grant | because |
|---|---|---|
| the command line | device authorization | the person approves in any browser, so it works on a host with no browser of its own; a redirect to a loopback port needs a browser on the same machine |
| an MCP client | authorization code with PKCE | it is what MCP's authorization expects |

- **A server URL is all a client is given**, because every Nora, and in future every
  agent, has its own URL, and one client may hold sign-ins with several. Nora's public door
  publishes the metadata of the resource it is, naming her issuer; the issuer's own metadata
  then tells any client how to register and sign in. The command line finds it the same way
  an MCP client does.
- **Each client registers itself** with the issuer, and the command line does so once per
  device, so each device is one client sign-in, listed and ended alone. Registering grants
  nothing: nothing is reached until a person approves.
- **Nora answers the issuer from the browser's session.** The issuer hands the browser to
  Nora to take the code the command line showed, to ask who is signed in, and to ask
  consent. Nora answers with the person the session proves, or not signed in, and consents
  only on that person's approval. These hand-offs are accepted only from the browser, with
  the portal's own origin.
- **The issuer's private side is Nora's alone.** Whoever reaches it can answer for anybody, so no other
  service calls it, and what strangers send comes to the issuer only through a relay that
  forwards its public port and no other.
- **The approval decides who is asking.** A client sign-in speaks for the person who
  approved it and for nobody else: the command line is that person. What a client says of
  itself when it registers, its name included, is its own claim: the approval shows it as
  such, and it decides nothing.
- **The person approves it in the browser**, signed in by any [way in](../web/sign-in.md)
  they have. The client never sees the person's password, sign-in code or passkey.
  Approving it needs [fresh proof](../web/sign-in.md#fresh-proof) and names the client
  asking. It may also name the operation kinds the client may submit, and every token of it
  carries them; one that names none leaves the client every kind the person may submit. For the command line, the person types the code their own terminal shows, so a
  code from someone else's is not approved by mistake.
- **A token is bound to the Nora that issued it.** It names her as its audience, and no
  other Nora accepts it. The door asks the issuer about it on every request, so a token
  that was ended is refused on the next one.
- **A token grants nothing.** It says who is asking, through which client. What they may
  see or do is asked of [access](../identity/access.md) on every request, as for a session.
- **It is listed under the person's devices and ended there.** A client sign-in is the
  issuer's record of one person's approval of one client. Nora lists a person's own, each
  with the name the client claimed when it was approved, the kinds its approval names and
  when it was approved, and ending one withdraws that approval, which ends its tokens. When
  it was last used is unknown, because the issuer does not record it. A client ends its own
  by removing its registration.
- **Nora ends all of them herself.** Every client sign-in of a person ends when they are
  suspended, when any of their accounts is [unlinked](../identity/linking.md#unlinking), and
  when their identity is merged into another. Nora counts these endings in her own record of
  the person, in the write that causes one. An approval carries the count that stood before
  its fresh proof was checked, and the door accepts it only while that count stands. So an
  ending takes effect on the next request with the issuer away, and holds for an approval
  the issuer had not yet recorded. Clearing them at the issuer follows, is tried until it is
  done, and nothing waits for it.

### The issuer's address

The issuer is on the portal's origin, or has an `https` origin of its own on another host. The
portal's address is the web app, Nora's pages and her API; the issuer's own is the issuer alone.

- **Neither answers for the other.** The issuer's host gives what a client's and an [app's](#apps)
  sign-in use and nothing else, no page and nothing of the API. The portal's host then gives nothing of the issuer's.
- **A person's session stays at the portal.** Its cookie belongs to the portal's host. So the two never
  differ by a port alone, because a browser gives a cookie to every port of a host.
- **Nora says where the issuer is, and only she.** The portal's pages lead on where her answer says, and
  she gives no answer that leads anywhere but to the issuer her settings name. The page's own address
  decides nothing.
- **It is for good.** An app knows a person by the issuer's address and their number together, so at
  another address everybody is a stranger to every app.

## Apps

An **app** is a site of its own, such as a game, where people come in as who they are at Nora.
It signs them in with standard OpenID Connect at the same [issuer](#client-sign-in), and learns
who somebody is. It is not a caller: nothing it is given opens a door of hers, and it asks her one thing
only, to sign somebody in where [Discord shows it](../web/sign-in.md#inside-discord).

- **Who may come in follows from Nora.** She consents only for somebody who is active and has a
  current membership in any unit, as everywhere at Nora: on the unit's own list or a room's of it,
  while the settings name it. Which one does not matter, and an app keeps no list of people. Where
  none is found and one could not be read, the answer is unavailable, never a yes.
- **A guest of an app is nobody to Nora.** An app may let somebody in without a sign-in. They have no
  identity, number or name from her, and the app answers for them.
- **The instance names it**, in a [host fact](../system/settings.md): its id at the issuer, its name, the address of its page, the one
  address people are sent back to, how long it lets them stay and, where Discord shows it, as which application.
- **It is told two things.** A number made for this app out of the person's id, so that it is never
  that id and two apps cannot compare whom they know; and the name on their
  [identity record](../identity/identity.md#where-each-fact-is-held). No account, unit, room or
  picture. The number is made from the address people are sent back to, so no two apps share a host,
  and an app that moves to another host meets strangers.
- **The person is not asked.** Whoever runs Nora has named the app, and it is given nothing that
  acts for the person, so Nora consents for the person who is signed in without a page, and
  without [fresh proof](../web/sign-in.md#fresh-proof).
- **Only a request that is the entry, exactly.** Nora consents where the client and what it asks
  for are what an app of that entry is and no more: that id and that one way back, a code with a
  proof key, who somebody is as the only scope, a token that lives as long as the entry says, and no
  audience, no renewal and no other kind of token. A client's name decides nothing. Any other request
  is refused, or is a [client sign-in](#client-sign-in) and follows its rules.
- **Its token is nobody here, and can ask one question.** It names no audience and carries no approval,
  so the public door answers it as an unknown caller. The issuer answers it with whom the app was
  told of, and refuses it once that has ended. It lives as long as the app lets somebody stay, so
  one that ran out is not taken for somebody who is out.
- **It is no client sign-in**, nor among the person's devices: each one asks Nora again who is there.
- **Being signed in to an app is the app's own, and the app asks whether it still holds.** Nora ends
  what every app was told of somebody when they are suspended, when their last membership ends, when an
  account is [unlinked](../identity/linking.md#unlinking) and when their identity is merged into another.
  It is cleared at the issuer as [client sign-ins](#client-sign-in) are, and once more when no yes
  given before can still be on its way. The app is not told: it asks, and only a refusal that stands
  when it asks again says that somebody is out. Taking a unit out of the settings stops the next
  sign-in and ends no stay.

## The portal

The [portal](../web/README.md) is a caller like any other. Its client is generated from
the contract document, and it puts its screens together itself.

## The command line

`nora` is built from the contract document it fetches from the Nora it talks to, so an
addition to a contract is a command without a change to the command line.

| command | is |
|---|---|
| `nora get {collection} [id]` | a read; `--watch` follows [live changes](conventions.md#live-changes) |
| `nora do {contract}.{kind}` | an operation; it waits for the outcome and exits by it |
| `nora login {server}`, `nora logout` | the person's [client sign-in](#client-sign-in) at one Nora, for this device |
| `nora instance`, `setup`, `up`, `down`, `doctor`, `config`, `auth`, `db` | for when Nora is not running or must not be needed: adding an [instance](../system/README.md#instances), its set-up link, her configuration, her own logins at providers and her [services' credentials](#her-services), her database. Written by hand, at the host |

- **Names are part of the contract.** Each collection and each operation kind has one
  stable name in the contract document. Renaming one is a breaking change.
- **It is only a caller.** The commands that come from the contract reach Nora through a door
  and hold none of her code. Work on what she holds is an operation, never a command that
  opens her database.
- **Signing in** is OAuth's device authorization grant. The browser approves one waiting
  request, named by a code that is short-lived and used once, so two sign-ins at the same
  time cannot take each other's. The command line keeps one sign-in per server, under the instance's name and where only
  that user can read it. `nora login` names the server; `--instance` chooses among them, else the default. `nora logout` ends it at the
  issuer before forgetting it. When it could not, it says so, and keeps the sign-in if
  asking again could end it.
- **Fresh proof** is asked for in the browser in the same way, for the same acts. It is proof
  for the one operation shown there, and for no other.
- Output is for people by default and the contract's own shape on request, so a script
  reads the same thing the portal does.
- At the host it may use the operator credential instead of a person's sign-in. It says
  which of the two it is using.

## MCP

The MCP server offers reads, and the operations a person allowed it, as tools generated
from the contract document. It adds no route and no rule.

- A person connects it by giving it an **MCP grant**, with fresh proof. The grant is the OAuth
  grant of its [client sign-in](#client-sign-in), bound to that person, that client and
  this Nora. It is never the person's session and cannot become one.
- It acts for that person only, never for the instance, and never with more than
  they may do at that moment.
- **What it returns leaves Nora**, to a model someone else runs. So it is
  [egress](../cognition/boundaries.md#egress): it receives no internal or location row,
  nothing from a direct room, and no coordinate, whatever the person themselves could see.
- It may submit an operation only of a kind the grant names, and never one that needs
  fresh proof.
- **Closed unless opened.** Each part of an answer states whether an MCP client may receive
  it, and one that says nothing is withheld, so an addition never leaves by accident.
- Nora applies these limits to every answer, file and change notice, by the credential that
  asked. The MCP server is not trusted to have done it.

## Why this shape

- **A person's client is not told apart.** A rule that held only in the portal would be
  gone for anyone with a terminal, so every rule is Nora's.
- **Standard OAuth, not a protocol of Nora's.** MCP clients already speak it, and a client
  that starts from a URL can sign in to any Nora without being told how she works.
- **Hydra, not an issuer of Nora's own.** Issuing, refreshing and revoking tokens is a
  standard to implement exactly, and Hydra leaves who is signed in to whoever runs it, so
  Kratos stays the one record of sessions. One issuer per Nora keeps her the audience of
  every token she accepts.
- **Tokens asked about, not read.** A token the door could check alone would outlive the
  grant it came from until it expired; asking the issuer ends it on the next request.
- **An app through the issuer, not a ticket of Nora's.** Whoever builds an app has OpenID Connect
  at hand already, and its rules for a stolen code or a forged answer are settled. A ticket would
  be a second protocol, for one app.
- **An app asks.** Telling it needs an address, a signature and another try whenever it was away.
- **A count, not a time.** Two events in one instant, or two processes whose clocks differ,
  could let an older approval pass as a newer one. A count has neither.
- **Generated, not written.** Three clients kept by hand would be three descriptions of
  one API.
- **Two doors rather than one**: the internet needs none of what moves between Nora's
  own parts.
- **The public door outside Nora's process.** Anyone may call it, and a call holds
  connections, threads and memory while it waits. Inside her process those are the ones a
  conversation needs, and each new route is a new way to take them. Apart, a flood or a
  failure of the door ends at the door.
