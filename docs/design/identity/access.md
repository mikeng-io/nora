---
class: design
subject: the access contract, the store that evaluates it and the one management boundary that changes it
owns:
  - admission
  - access model: "the one contract of who may do what: the resource registry and a set of statements, each allowing or denying a subject an action on a resource"
  - access statement: "a subject, an action, a resource and an effect, allow or deny, carrying its source as provenance"
  - access action: "one of the closed set of things a statement allows or denies: the access actions speak, view and direct, and the management actions manage members, manage grants, manage rooms and delegate"
  - grant store: "the store that holds the statements in force as grants and evaluates every access question"
  - statement source: "how a statement came to be held: authored by someone with authority over it, or derived from one roster; it decides what a retraction removes and never changes a verdict"
  - scoped authority
  - management operation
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

Access is one contract: the [resource registry](resources.md) and a set of
**statements**, each allowing or denying a subject an action on a resource. A
verdict for an active identity reads nothing else, so the same statements over the
same registry always give the same answer.

| part | is |
|---|---|
| **subject** | an identity, or *anyone*: every sender, resolved or not |
| **action** | one of the closed set below |
| **resource** | a registered workspace, unit, space or group room; never a direct room |
| **effect** | allow or deny |

Each statement also carries its **source**: **authored**, by the operator or a
management operation, or **derived** from one roster. The source is provenance, not
meaning: it decides what a retraction removes and it never changes a verdict.

| action | allows the subject to | allowed on | denied on |
|---|---|---|---|
| **speak** | be answered by Nora there | any resource | any resource |
| **view** | see the resource and what is shared in it, and count among its audience | any resource | any resource |
| **direct** | have a [direct room](direct-messages.md) and talk with Nora in it | the primary unit only | the primary unit or its workspace |
| **manage members** | register an observed account as a new identity, never onto an existing one ([linking](linking.md)), and keep the resource's rosters | any resource | any resource |
| **manage grants** | write and retract statements of speak, view and direct for an identity, and allows of speak and view for *anyone* | any resource | any resource |
| **manage rooms** | register a group room into a unit, remove one [registered from a chat](administration.md#registering-a-room), and change a room on its platform | any resource | any resource |
| **delegate** | write and retract statements of the management actions | any resource | any resource |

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
  before any statement is read, and never falls back to *anyone*
  ([identity](identity.md#lifecycle)).
- **A management action writes only within its reach.** Its holder writes
  statements on the resource where they hold it and below, never above, and
  `manage grants` never writes a management action.
- **A management action is given only to an identity that has a passkey or a second
  factor** ([sign-in](../web/sign-in.md#fresh-proof)), so nobody administers on the
  strength of a phone alone.
- **A management action admits reading what it manages**, on its resource and below:
  the members and the accounts seen there, the statements, the rooms, or who holds the
  management actions. It never admits an account seen only elsewhere, another unit, a
  direct room, a choice that is its holder's own, or anything anyone said.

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
- **There is no role.** The portal may offer a usual set of statements to write
  together; what is stored and judged is the statements.
- **Subjects are identities, never platform ids**, so adding an account to an
  identity covers it everywhere the identity is already allowed. *Anyone* admits
  unresolved senders too, which widens neither what the room reads nor what it
  discloses.
- **A platform's roles and rosters are observations.** Nora allows nothing for being
  a server owner, a platform administrator or the holder of a platform role, and no
  statement names a role.
- **The contract is closed.** A new action, subject or resource kind is a change to
  the contract, in Nora's record and the grant store at once.

### What a statement gates

- **Nora records wherever she is registered; speak admits answering.** Registering
  a room, or a server whose channels are discovered, is what gives Nora access to
  it, and she captures and records every registered group room, whoever writes
  there. Recording is wider than answering: she answers a sender only when
  **speak** reaches them. The one exception is an
  [administration request](administration.md), which rests on its sender's management
  action instead. A channel she must not record is excluded from its space.
- **A direct room** is captured, recorded and answered only for its identity, and
  only while that identity is allowed **direct**.
- Tool use, delivery, background work and web reads check current access, not only
  the inbound gate.
- **Nora holds no identity or statement of her own.** An act nobody asked for
  rests on its pass, the intention it carries out, the destination room's
  audience and settings, and the tool's own permits, never on an impersonated
  person. A tool that needs a person's authority is refused without one.
- Which tools a room may use and whether it may hear where its people are are
  settings of the room ([resources](resources.md#settings)): gates on the room
  itself, not on a subject, and so not statements.

## Two records, one meaning

Nora's record holds every statement with its sources. The **grant store**, Ory Keto,
holds the declared permission model and evaluates it; Nora publishes to it the
statements in force and the registry's containment.

- **The grant store can be rebuilt.** Emptied, it is filled again from Nora's record and
  checked against the conformance set below. So it is never repaired by hand, and a
  restored copy of it never brings back a withdrawn grant.
- **The grant store holds no provenance.** Nora publishes one grant per statement in
  force, and withdraws a grant only when its last source lets go.
- **Every consumer asks the grant store's evaluator**: admission, tools, delivery, the
  portal, presence and the bridges' admission projection. Nothing reads grants from a
  file or from Nora's record beside it.
- **One conformance set fixes the meaning.** Unresolved senders, *anyone*, denies,
  direct rooms and unregistered addresses, each with its expected verdict, run against
  the evaluator. A model that answers differently fails the build.
- **The first administrator is made out of band**, by the operator at the host:
  ordinary statements for the management actions, at the one workspace or unit the
  operator names. They carry no speak, view or `direct`; those are separate
  statements, given through the [management boundary](#one-management-boundary) like
  everyone else's.
- **On a fresh installation the order is fixed.** With the bridge running, the operator
  registers the first person's account and allows them `direct`, which is enough for Nora
  to start. That person signs in and adds a passkey or a second factor. The operator then
  gives them the management actions.
- An installation that held people and grants in files is converted once into
  identities, bindings and statements. The same questions are asked before and after,
  and a different answer stops the conversion. There is no compatibility layer.

## Scoped authority

Authority is scoped by the resource tree; the reading boundary stays the unit
([boundaries](../cognition/boundaries.md)).

- Registering, granting access and delegating power are separate operations.
  Adding a member does not permit appointing an operator or editing the operator's
  own authority.
- Holders approve their own links and ownership changes
  ([linking](linking.md)); room and unit administration cannot.
- Installation authority sets the first management authority and the
  global identity lifecycle. It is established out of band, never by the first
  identity to issue a command in a room.

## One management boundary

Platform adapters, in-room requests and every client of [Nora's API](../api/README.md)
change identities, accounts, membership and grants through the same operations. None of them writes a
store on its own.

- Every operation carries a **typed actor** resolved once from the authenticated
  invocation: a service acting within its approved sources, a holder, a scoped
  operator or the installation. A model argument or a quoted message never names
  the actor or widens a service's scope.
- In a chat, only a marked [administration request](administration.md) changes
  anything; the mark confers no authority. An ambiguous target or an unstated
  consequential scope asks first; a quoted or forwarded request is not a fresh
  instruction from its author.
- Operations carry an idempotency identity and the revisions they observed. Authority
  is checked again when the effect applies, so a revoked operator cannot act on an
  earlier interpretation, and a revocation invalidates cached decisions.
- A signed-in person's actor is who their [session](../web/sign-in.md) or
  [client sign-in](../api/callers.md#client-sign-in) proves, resolved
  by Nora for that request. Authentication supplies neither consent nor installation
  authority, and each data path still checks its own unit audience.

### Outcomes

Every management operation ends in one of the API's [operation
outcomes](../api/conventions.md#operations). It is *complete* only when the effect
committed and was read back, *incomplete* when part committed and reconciliation is
owed, and *unavailable* when a store could not be reached and nothing committed.

An explicit refusal and an inability to check are different, and neither
authorises. An unreachable authority is unavailable, never an implicit grant.
Because the identity store, the binding store and the grant store do not share a
transaction, the management service journals each change and resumes it at startup
and periodically. Dependent access stays blocked until the stores agree, and
success is claimed only on read-back.

## Roster synchronisation

An operator approves which platform collections may be onboarded. Registering a group
room from a chat approves that room for registering its people and, where its member list
is used, derives view on that room from it. A bridge reports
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

### Who is registered, and when

Nobody registers members one by one. The rule is the same on every platform, and it goes
by the kind and size of the collection, never by which platform it is on:

| collection | its people are registered |
|---|---|
| a group nobody can join without being let in, up to the list limit | from its member list, and as they join |
| a server, a group that is public or whose link lets people straight in, or any collection over the limit | each when they first speak in a registered room |
| any collection whose member list cannot be read | each when they first speak in a registered room |

- **An administrator may name one observed account** at any time
  ([administration](administration.md#what-it-may-change)).
- **The list limit is one number for every platform**, no larger than the largest member
  list whose registration has been measured.
- **A group is open when its platform says strangers can walk in**: it is public, or its
  join link is on and needs no approval. Where the platform cannot say whether a link is in
  use, as on WhatsApp, the group counts as closed here, because registering grants nothing
  and the limit still holds. What a link lets others into is asked when the
  [room is registered](administration.md#registering-a-room).
- **Speaking is sending a message of one's own**, a voice note included. A join notice, a
  reaction, a vote or an edit is not speaking.
- **First speaking registers the account the platform names as the sender**, on its
  [permanent identifier](identity.md#identifiers). A message that names none, such as one
  sent as a channel or by an anonymous administrator, registers nobody. Neither does a
  private message by itself.
- It says who spoke, never who else is present. A member who is not registered still counts
  in a room's audience as somebody unknown.
- **Where the list is not used, no statement is derived from it.** A large server is opened
  with one authored statement that lets *anyone* speak on its space or a channel, never
  with one for each member. Letting *anyone* view as well shows it in the portal to
  everybody Nora knows, so it is a choice of its own.
- **A collection that grows past the limit** keeps everybody already registered and
  registers the rest as they speak. A statement derived earlier still ends when its
  identity leaves.

What each platform can report:

| platform | member list | joins and leaves |
|---|---|---|
| Signal | a group's | seen by reading the list again |
| WhatsApp | a group's | reported |
| Instagram | a group thread's | reported |
| Discord | the server's, never one channel's | reported |
| Telegram | none for a bot | never enough to build a list |

A new platform adds a row here and no rule of its own.

## Live policy change

Room registrations, admission, account bindings, tools and trust flags change
without recreating any process. Each resident process keeps its last validated
snapshot. Platform names refresh through the
[display name cache](identity.md#display-name-cache).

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
