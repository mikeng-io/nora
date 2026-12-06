---
class: design
subject: the access model, its two stores, and the one management boundary that changes it
owns:
  - admission
  - access model: "one set of statements, each allowing or denying a subject an action on a resource, evaluated the same way in both backends"
  - access statement: "a subject, an action, a resource and an effect, allow or deny"
  - action
  - scoped authority
  - management operation
  - operation outcomes
  - roster synchronisation
  - live policy change
area: identity
links:
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Access

## The access model

Access is one model in both backends: a set of **statements**, each allowing or
denying a subject an action on a [resource](resources.md).

| part | is |
|---|---|
| **subject** | an identity, or *anyone*: every sender, resolved or not |
| **action** | one of the closed set below |
| **resource** | a registered workspace, unit, space or room |
| **effect** | allow or deny |

| action | allows the subject to |
|---|---|
| **speak** | be answered by Nora there |
| **view** | see the resource and what is shared in it, and count among its audience |
| **direct** | talk with Nora privately; granted on the primary unit ([direct messages](direct-messages.md)) |
| **manage members** | add and remove members |
| **manage grants** | allow and deny access actions to others |
| **delegate** | give management actions to others |

- **Deny by default.** Nothing is allowed until a statement allows it, and Nora
  refuses to start if the model allows nothing.
- **Statements reach down the tree.** A statement on a workspace, unit or space
  covers every resource beneath it; a whole Discord server is one statement on its
  space.
- **Deny always wins**, at its resource and below, over any allow from any level.
  A restriction denies every action at its resource and below.
- **Membership is not a statement.** A member of a room may speak and view in that
  room only. Membership of a unit or workspace confers nothing, and membership never
  carries a management action.
- **An administrator is statements, not a role store.** Administering a scope is
  being allowed the three management actions on it.
- **Subjects are identities, never platform ids**, so adding an account to an
  identity covers it everywhere the identity is already allowed. *Anyone* admits
  unresolved senders too, which widens neither what the room reads nor what it
  discloses.
- **A platform's roles and rosters are observations.** Nora allows nothing for being
  a server owner or platform administrator; an installation may delegate bounded
  authority to a role explicitly, and removing the role removes what it carried.
- **The model is closed.** A new action, subject or resource kind is a change to the
  model in both stores at once, never a rule only one of them knows.

Speaking in a room needs the room to be registered and the sender to be allowed
**speak** there. Tool use, delivery, background work and web reads check current
access, not only the inbound gate.

## One model, two stores

| | file backend | managed backend |
|---|---|---|
| statements | the policy file, read into statements at load | the scoped grant store, written through the management boundary |
| evaluated by | Nora's evaluator over the loaded statements | the store's declared permission model |
| resources | the [resource registry](resources.md) | the same registry, its containment published to the store |

- **The policy file is a way of writing statements, not a second model.** Each of
  its shorthands, such as a whole-server entry, a list of identities allowed direct
  messages or a room open to anyone, reads into ordinary statements. A shorthand
  that reads into nothing the model holds is a load error.
- **Both evaluators answer alike.** One conformance set of statements and expected
  verdicts runs against both, so a store that answers differently fails the build.
- **Every consumer asks the selected backend**: admission, tools, delivery, the web
  app, presence and the bridges' projections. Nothing reads grants from the policy
  file beside it.
- **A handoff moves one statement set.** Moving between backends exports the
  statements, imports them and asks both evaluators the same questions before the
  switch. A statement the target cannot hold refuses the handoff before anything
  changes.

## Scoped authority

Authority is scoped by the resource tree; the reading boundary stays the unit
([boundaries](../cognition/boundaries.md)).

- Registering, granting access and delegating power are separate operations.
  Adding a member does not permit appointing an operator or editing the operator's
  own authority.
- Holders approve their own links and ownership changes
  ([linking](linking.md)); room and unit administration cannot.
- Installation authority sets the backend, the first management authority and the
  global identity lifecycle. It is established out of band, never by the first
  identity to issue a command in a room.
- A local nickname is descriptive and Nora's own, set by scoped operators. A scoped
  name view uses the nearest nickname up the room-to-workspace chain, then the
  global name; siblings never borrow each other's. It follows the disclosure
  boundary of the context that uses it.

## One management boundary

Platform adapters, in-room requests and the web app change identities, accounts,
membership and grants through the same private operations. None of them writes a
backend or a file on its own.

- Every operation carries a **typed actor** resolved once from the authenticated
  invocation: a service acting within its approved sources, a holder, a scoped
  operator or the installation. A model argument or a quoted message never names
  the actor or widens a service's scope.
- An explicit command and ordinary language express the same intent. A prefix
  distinguishes a command from conversation and confers no authority. An ambiguous
  target or an unstated consequential scope asks first; a quoted or forwarded
  request is not a fresh instruction from its author.
- Operations carry an idempotency identity and the revisions they observed. Authority
  is checked again when the effect applies, so a revoked operator cannot act on an
  earlier interpretation, and a revocation invalidates cached decisions.
- The web app proves provider login, then asserts the holder's identity bound to
  the exact request. Authentication supplies neither consent nor installation
  authority, and each data path still checks its own unit audience.

### Outcomes

Every mutation ends in one of four outcomes:

| outcome | means |
|---|---|
| **complete** | the effect committed and was read back |
| **denied** | the actor lacked authority, or the request was invalid |
| **unavailable** | a store could not be reached; nothing committed |
| **incomplete** | part committed; reconciliation is owed |

An explicit refusal and an inability to check are different, and neither
authorises. An unreachable authority is unavailable, never an implicit grant.
Because the identity store, the binding store and the grant store do not share a
transaction, the management service journals each change and resumes it at startup
and periodically. Dependent access stays blocked until the stores agree, and
success is claimed only on read-back.

## Roster synchronisation

An operator approves which platform collections may be onboarded. A bridge reports
accounts and membership with the provenance to interpret them; it cannot grant
beyond that scope. Join, leave and role events keep membership current and
reconciliation repairs missed events.

- A roster states its own completeness. Only a complete, fresh observation of a
  collection establishes absence from it; a partial, stale or failed one is
  unavailable and removes no one.
- The newest accepted observation per source and collection wins. An older one
  never supersedes it, and a replay returns its recorded result.
- A server roster is not a channel audience: a room's membership and disclosure use
  the channel's own visibility. Leaving a collection retracts only the grants
  derived from that collection.
- Registering an observed account grants no access and claims no other identity's
  account.

## Live policy change

Rooms, admission, people, accounts, names, labels, tools and trust flags change
without recreating any process. Each resident process keeps its last validated
snapshot.

- A candidate runs the same loaders and cross-file checks as startup and replaces
  the snapshot whole, so no reader sees a half-applied file. A broken edit leaves a
  working process unchanged and reports why.
- Content, not a timestamp, defines a change. A refused file is reconsidered only
  when its content changes again.
- A turn in flight keeps the context it captured; later admissions read the new
  snapshot.
- Workspace structure and external workspace bindings change only at a restart. A
  candidate that touches them is refused in full, because applying it partly could
  send one person's speech or understanding to the wrong tenant.
- Missing, malformed or allow-nothing policy refuses startup. Health reads stale
  while the visible file differs from the applied snapshot.
