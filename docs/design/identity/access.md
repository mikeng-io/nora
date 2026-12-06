---
class: design
subject: the access model, its two stores, and the one management boundary that changes it
owns:
  - admission
  - access model: "one set of statements, each allowing or denying a subject an action on a resource, evaluated the same way in both backends"
  - access statement: "a subject, an action, a resource and an effect, allow or deny, carrying its source as provenance"
  - access action: "one of the closed set of things a statement allows or denies: speak, view, direct, manage members, manage grants, delegate"
  - statement source: "who wrote a statement, the operator, a management operation or one roster; it decides what a retraction removes and never changes a verdict"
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
denying a subject an action on a [resource](resources.md). A verdict reads only the
statements and the [resource registry](resources.md): the same statements over the
same registry give the same answer in either store.

| part | is |
|---|---|
| **subject** | an identity; *anyone*, every sender resolved or not; or a platform role, whoever its roster currently reports holding it |
| **action** | one of the closed set below |
| **resource** | a registered workspace, unit, space or room |
| **effect** | allow or deny |

Each statement also carries its **source**: the operator, a management operation
or one roster. The source is provenance, not meaning: it decides what a retraction
removes and travels with the statement in a handoff, and it never changes a verdict.

| action | allows the subject to | allowed on | denied on |
|---|---|---|---|
| **speak** | be answered by Nora there | any resource | any resource |
| **view** | see the resource and what is shared in it, and count among its audience | any resource | any resource |
| **direct** | talk with Nora privately ([direct messages](direct-messages.md)) | the primary unit only | the primary unit or its workspace |
| **manage members** | add and remove members | any resource | any resource |
| **manage grants** | allow and deny access actions to others | any resource | any resource |
| **delegate** | give management actions to others | any resource | any resource |

### Evaluation

- **Deny by default.** Nothing is allowed until a statement allows it, and Nora
  refuses to start if the model allows nothing.
- **Allows and denies reach down the tree.** A statement on a workspace, unit or
  space covers every resource beneath it; a whole Discord server is one statement
  on its space.
- **Deny always wins**, at its resource and below, over any allow from any level.
- **A closed room takes speak and view only from itself.** A room the registry
  marks closed ([resources](resources.md#settings)) ignores speak and view allows
  from above; management allows and every deny still reach it. This is how one
  channel of an open server is narrowed to its own list.
- ***Anyone* is bounded.** It may only be allowed speak or view, never denied, and
  never given `direct` or a management action. An identity's own deny, restriction
  or suspension overrides an *anyone* allow; an unresolved sender matches *anyone*
  statements and nothing else.
- **A role is evaluated, not copied.** A statement for a platform role applies to
  whoever the role's roster holds at the time of the check; an incomplete or stale
  roster is unavailable, never empty.

### Shorthands

The policy file and the management operations also write shorthands. Each is a
fixed set of statements under its source; nothing but statements and the registry
feeds a verdict.

| shorthand | is |
|---|---|
| **member** of a room | allow speak and view on that room; a member of a unit, space or workspace gains nothing |
| **restricted** on a resource | deny every action that resource can carry |
| **administrator** of a resource | allow the three management actions there, and speak and view when the resource is a room |
| a room's or space's list of identities | allow speak and view on it to each; a declared room with its own list is also marked closed |
| a room or space open to any sender | allow speak and view on it to *anyone* |
| the list of identities allowed private conversation | allow `direct` on the primary unit to each |

- **Subjects are identities, never platform ids**, so adding an account to an
  identity covers it everywhere the identity is already allowed. *Anyone* admits
  unresolved senders too, which widens neither what the room reads nor what it
  discloses.
- **A platform's roles and rosters are observations.** Nora allows nothing for being
  a server owner or platform administrator; a role carries only the statements
  written for it, and removing the role from a person removes them.
- **The model is closed.** A new action, subject, resource kind or shorthand is a
  change to the model in both stores at once, never a rule only one of them knows.

A registered room needs **speak** for Nora to answer a sender there; a
[direct conversation](direct-messages.md) needs **direct**. Tool use, delivery,
background work and web reads check current access, not only the inbound gate.

## One model, two stores

| | file backend | managed backend |
|---|---|---|
| statements | the policy file: a general statement form and its shorthands | the scoped grant store, written through the management boundary |
| evaluated by | Nora's evaluator | the store's declared permission model |
| resources | the [resource registry](resources.md) | the same registry, its containment published to the store |

- **The policy file holds the whole model.** Anything the managed store can hold,
  the file can write, as a statement or a shorthand; a key that expands into
  nothing the model holds is a load error. In file mode the operator is the only
  writer: management statements are held and checked, and no in-room or web
  operation edits the file.
- **Both evaluators answer alike.** One conformance set of statements, shorthands,
  unresolved senders, suspended identities and unregistered addresses, with the
  expected verdicts, runs against both, so a store that answers differently fails
  the build.
- **Every consumer asks the selected backend**: admission, tools, delivery, the web
  app, presence and the bridges' admission projection. Nothing reads grants from the
  policy file beside it.
- **A handoff moves one statement set.** Moving either way exports the statements
  with their sources and the registry's closed marks, imports them and asks both
  evaluators the same questions before the switch; a disagreement refuses the
  switch before anything changes.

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
  name view uses the nearest nickname up the resource tree, then the global name; siblings never borrow each other's. It follows the disclosure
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
- Workspace structure, a unit's workspace and which unit is primary change only at
  a restart. A candidate that touches them is refused in full, because applying it
  partly could send one person's speech or understanding to the wrong tenant.
- Missing, malformed or allow-nothing policy refuses startup. Health reads stale
  while the visible file differs from the applied snapshot.
