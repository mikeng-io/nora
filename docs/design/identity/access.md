---
class: design
subject: the access model, its two stores, and the one management boundary that changes it
owns:
  - admission
  - access model: "the one contract of both backends: the resource registry and a set of statements, each allowing or denying a subject an action on a resource"
  - access statement: "a subject, an action, a resource and an effect, allow or deny, carrying its source as provenance"
  - access action: "one of the closed set of things a statement allows or denies: the access actions speak, view and direct, and the management actions manage members, manage grants and delegate"
  - statement source: "how a statement came to be held: authored by someone with authority over it, or derived from one roster; it decides what a retraction removes and never changes a verdict"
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

Access is one contract in both backends: the [resource registry](resources.md) and
a set of **statements**, each allowing or denying a subject an action on a
resource. A verdict for an active identity reads nothing else, so the same
statements over the same registry give the same answer in either store. Each store
is a way of holding this contract; neither has a rule of its own.

| part | is |
|---|---|
| **subject** | an identity, or *anyone*: every sender, resolved or not |
| **action** | one of the closed set below |
| **resource** | a registered workspace, unit, space or group room; never a direct room |
| **effect** | allow or deny |

Each statement also carries its **source**: **authored**, by the operator or a
management operation, or **derived** from one roster. The source is provenance, not
meaning: it decides what a retraction removes and travels with the statement in a
handoff, and it never changes a verdict.

| action | allows the subject to | allowed on | denied on |
|---|---|---|---|
| **speak** | be answered by Nora there | any resource | any resource |
| **view** | see the resource and what is shared in it, and count among its audience | any resource | any resource |
| **direct** | have a [direct room](direct-messages.md) and talk with Nora in it | the primary unit only | the primary unit or its workspace |
| **manage members** | register an observed account as a new identity, never onto an existing one ([linking](linking.md)), and keep the resource's rosters | any resource | any resource |
| **manage grants** | write and retract statements of speak, view and direct for an identity, and allows of speak and view for *anyone* | any resource | any resource |
| **delegate** | write and retract statements of the three management actions | any resource | any resource |

### Evaluation

- **Deny by default.** Nothing is allowed until a statement allows it, and Nora
  refuses to start if the contract allows nothing.
- **Allows and denies reach down the tree.** A statement on a workspace, unit or
  space covers every resource beneath it; a whole Discord server is one statement
  on its space.
- **Deny always wins**, at its resource and below, over any allow from any level.
- **A narrower channel is granted, not carved out.** To give one channel of a
  server its own audience, grant on the channels rather than the server. A deny on
  a channel shuts out the identities it names; it cannot narrow *anyone*.
- **A direct room is sealed.** No statement names one and none on the tree reaches
  one; its identity being allowed `direct` is the whole of its access
  ([direct messages](direct-messages.md#ownership)).
- ***Anyone* is bounded.** It is a reserved subject no identity can hold. It may
  only be allowed speak or view, never denied, and never given `direct` or a
  management action. An identity's own deny overrides an *anyone* allow; an
  unresolved sender matches *anyone* statements and nothing else.
- **Suspension stands in front of the contract.** A suspended identity is refused
  before any statement is read, in both backends, and never falls back to *anyone*
  ([identity](identity.md#lifecycle)).
- **A management action writes only within its reach.** Its holder writes
  statements on the resource where they hold it and below, never above, and
  `manage grants` never writes a management action.

### Only statements

- **Membership is an observation, not access.** A roster says who is in a room; it
  allows nothing by itself and is held with the account bindings, never in a grant
  store. Onboarding a collection writes ordinary statements derived from that
  roster, and leaving it ends only those.
- **Several sources may hold one statement.** It stays in force while any source
  holds it. Whoever holds the management action for it, within reach, retracts the
  authored hold, whoever authored it. A derived hold ends only when its roster no
  longer reports the identity; until then a deny overrides it.
- **An administrator is statements.** Administering a resource is being allowed the
  management actions on it; speaking there is a separate statement.
- **Restricting is statements.** Shutting an identity out of a resource is a deny of
  each action there.
- **A store may write several statements at once** — a list of identities, every
  action — but what it holds is the statements; the contract has no shorthand of its
  own.
- **Subjects are identities, never platform ids**, so adding an account to an
  identity covers it everywhere the identity is already allowed. *Anyone* admits
  unresolved senders too, which widens neither what the room reads nor what it
  discloses.
- **A platform's roles and rosters are observations.** Nora allows nothing for being
  a server owner, a platform administrator or the holder of a platform role, and no
  statement names a role.
- **The contract is closed.** A new action, subject or resource kind is a change to
  the contract in both stores at once, never a rule only one of them knows.

### What a statement gates

- **A room is admitted by a speak allow; speak admits answering.** A registered
  group room is captured and recorded only while at least one **speak** allow
  reaches it, so a discovered channel nobody was granted is never recorded. Once
  admitted, it is recorded whoever writes in it, so recording is wider than
  answering. Nora answers a sender there only when **speak** reaches them.
- **A direct room** is captured, recorded and answered only for its identity, and
  only while that identity is allowed **direct**.
- Tool use, delivery, background work and web reads check current access, not only
  the inbound gate.
- Which tools a room may use and whether it may hear where its people are are
  settings of the room ([resources](resources.md#settings)): gates on the room
  itself, not on a subject, and so not statements.

## One contract, two stores

| | file backend | managed backend |
|---|---|---|
| holds | the policy file: the registry's declarations and the statements with their sources | Nora's record of the statements with their sources, and the registry's containment |
| written by | the operator, editing the file | the management boundary |
| evaluated by | Nora's evaluator | the grant store's declared permission model, to which Nora publishes the statements in force |

- **The policy file is the contract written down**, not a format with rules of its
  own. Whatever the managed store can hold, the file can write, and the reverse; a
  statement with no source written is authored. An installation's earlier policy
  file is converted once into the contract; there is no compatibility layer.
- **In file mode the operator is the only writer.** Management statements are held
  and checked; no in-room or web operation edits the file, and no roster derives a
  statement, so a derived statement a handoff brings to the file is kept as
  authored.
- **The grant store holds no provenance.** Nora keeps which sources hold each
  statement and publishes one grant per statement in force; a grant is withdrawn
  only when its last source lets go.
- **Both evaluators answer alike.** One conformance set of statements, unresolved
  senders, direct rooms and unregistered addresses, with the expected verdicts,
  runs against both, so a store that answers differently fails the build.
- **Every consumer asks the selected backend**: admission, tools, delivery, the web
  app, presence and the bridges' admission projection. Nothing reads grants from the
  policy file beside it.
- **A handoff moves one statement set.** Moving either way exports the statements
  with their sources, imports them and asks both evaluators the same questions
  before the switch; a disagreement refuses the switch before anything changes.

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
