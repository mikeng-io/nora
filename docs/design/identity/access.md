---
class: design
subject: the access contract, the one evaluator that answers from it and the one management boundary that changes it
owns:
  - admission
  - access model: "the one contract of who may do what: the resource registry and a set of statements, each allowing or denying a subject an action on a resource"
  - access statement: "a subject, an action, a resource and an effect, allow or deny, carrying its source as provenance"
  - access action: "one of the closed set of things a statement allows or denies: the access actions speak, view and direct, and the management actions manage members, manage grants, manage rooms, manage settings, manage credentials and delegate"
  - access evaluator: "the one part that answers whether somebody may do something, from the statements, the registry and who is suspended, as they stand at one moment; it keeps nothing of its own"
  - statement source: "how a statement came to be held: authored by someone with authority over it, or derived from one roster; it decides what a retraction removes and never changes a verdict"
  - who sees whom: "whom one person may be told exists: the active people on the member list of a room that person may view now, and themselves"
  - scoped authority
  - management operation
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
same registry always give the same answer. Access says what somebody may **do**. What they may be **told** is another
question, which [Clearance](../system/read-path.md#two-questions) answers.

| part | is |
|---|---|
| **subject** | an identity, or *anyone*: every sender, resolved or not |
| **action** | one of the closed set below |
| **resource** | the instance, or a registered unit, space or group room; never a direct room |
| **effect** | allow or deny |

Each statement also carries its **source**: **authored**, by the operator or a
management operation, or **derived** from one roster. The source is provenance, not
meaning: it decides what a retraction removes and it never changes a verdict.

| action | allows the subject to | allowed on | denied on |
|---|---|---|---|
| **speak** | be answered by Nora there | any resource | any resource |
| **view** | see the resource and what is shared in it, and count among its audience | any resource | any resource |
| **direct** | have a [direct room](direct-messages.md) and talk with Nora in it | the primary unit only | the primary unit or the instance |
| **manage members** | register an observed account as a new identity, never onto an existing one ([linking](linking.md)), and keep the resource's rosters | any resource | any resource |
| **manage grants** | write and retract statements of speak, view and direct for an identity, and allows of speak and view for *anyone* | any resource | any resource |
| **manage rooms** | add units, servers and group rooms below it, remove them, change their [settings](resources.md#settings), and change a room on its platform. Tools, location disclosure, adding a server and lifting an exclusion need it on the instance | any resource | any resource |
| **manage settings** | read and change the instance's [settings](../system/settings.md), and read what she did and used | the instance only | the instance only |
| **manage credentials** | make, pause and end [connections](../system/connections.md), give or replace their credentials, and read what was changed of them | the instance only | the instance only |
| **delegate** | write and retract statements of the management actions | any resource | any resource |

### Evaluation

- **Deny by default.** Nothing is allowed until a statement allows it. Where nothing is
  yet, Nora runs and answers nobody; where the contract cannot be read she answers nobody either.
- **Allows and denies reach down the tree.** A statement on the instance, a unit or a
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
- **What a [bot or an agent](registration.md#bots-and-agents) says wakes nobody**, whatever is allowed.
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
  the members and the accounts seen there, the resources, and statements as
  [reading access](#reading-access) says. It never admits an account seen only elsewhere,
  another unit, a direct room, a choice that is its holder's own, or anything anyone said.

### Only statements

- **Membership is an observation, not access.** A roster says who is in a room; it
  allows nothing by itself and is held with the account bindings, never among the
  statements. Onboarding a collection writes ordinary statements derived from that
  roster, and leaving it ends only those.
- **Several sources may hold one statement.** It stays in force while any source
  holds it. Whoever holds the management action for it, within reach, retracts the
  authored hold, whoever authored it. A derived hold ends only when its roster no
  longer reports the identity or its room is [registered
  again](administration.md#registering-a-room) from a chat; until then a deny overrides it.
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
  the contract, in the record and the evaluator at once.

### What a statement gates

- **Nora records wherever she is registered; speak admits answering.** Registering
  a room, or a server whose channels are discovered, is what gives Nora access to
  it, and she captures and records every registered group room, whoever writes
  there, once it is [no longer waiting](resources.md#added-and-discovered). Recording is wider than answering: she answers a sender only when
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

### Who sees whom

A person sees themselves, and the active people on the member list of a room they may view
now. Two people who share no such room do not exist for each other, in a list, by id or among
a room's members.

- **Only the room's own member list counts.** A server's or a unit's says nothing of one room.
- **A room open to *anyone*** shows its people only to somebody on its own list: that anyone may
  look opens what is shared there, not who is there.
- **A face is the one exception.** In one unit everybody knows each other, so a chat of it may be
  told the name of a member whom Nora recognises in a picture though they are not in that chat, where
  [everybody in it is registered](../media/consent.md#who-hears-a-name).
- **Losing the room is losing its people**, at the next read, and open pages are told that
  access changed.
- **A new name or look** is told to whoever sees the person, and a room's new name to whoever may
  view the room.
- **Whoever is suspended is seen by nobody**, and one that was linked is seen as the identity it
  became.

### Reading access

A holder of a management action reads access within their **reach**: the resources
where they are allowed any management action, which reaches down the tree like any
allow.

- **Statements, never verdicts.** A read of access shows the statements that stand on
  resources within reach. It never shows a computed verdict, because a verdict also
  tells of statements above the reach, such as an *anyone* allow on an ancestor.
- **Who reads which.** Statements of speak and view are read by holders of manage
  grants or delegate there; of the management actions, by holders of delegate there;
  of `direct`, by holders of manage grants on the primary unit or the instance.
- **People.** Whoever is allowed a management action on a resource reads who is within it:
  its members, and those with a statement there that the reader may read. Somebody known only
  by a statement the reader may not read is not among them. A suspended person is, and is
  said to be suspended, never why.
- **An account is shown where it is seen.** Of a person's accounts those are shown whose
  platform a member list or a room within the resource sees them on, by the label and never
  by an identifier; without a label, by the last four digits of its phone. When they hold
  several on one platform, nothing says which was seen, so only the platform is told. So a
  missing label can hint at a second account there; no answer says that there is one.
- **Whether somebody could be given a management action** is one yes or no about their
  [proof](../web/sign-in.md#fresh-proof). A holder of delegate anywhere within the resource is
  told it of the people there, and everyone of themselves.
- **What changed is read as what stands.** Whoever reads the statements of an action on a
  resource reads when one was given and taken back there, through which source, and by whom
  where that is recorded; what one operation gave or took back reads as one act. That two
  identities became one is never such a change: what each was given reads as given to the
  one they are. Where a room belongs is configuration
  and keeps no history, so whoever manages a room today also reads what changed on it
  while it belonged to another unit.
- **A source, not its roster.** A derived statement says that it came from a member
  list; it names the list's resource only when that is within reach.
- **Nothing outside the reach shows**, nor that there is any: it reads as nothing
  found, exactly as what does not exist. A merged identity appears as the one it
  became, and suspension belongs to the read of people, not of statements.
- A retired resource under a live parent within reach is read with its statements,
  inert.

## One record, one answer

Nora's database holds every statement with its sources, and the [registry](resources.md) holds the tree. The
**access evaluator** answers every access question from them. It is code of Nora's own, with no store and no copy.

- **An answer belongs to one moment.** Who somebody is, the statements and the tree are read as they stood together,
  so no answer joins an old allow with a new deny, or one tree's rooms with another one's statements.
- **A change is in force when it is recorded.** Nothing is published after it. What was taken away is refused at the
  next question, in every process.
- **All of a change is recorded, or none of it**: statements, member lists, tree, suspension and the operation's own
  entry. What it owes elsewhere, such as ending sign-ins, is recorded as owed with it. So is taking somebody off a member
  list where not every room is known: only a process that knows them all can tell whether they left the unit.
- **Everything that decides asks the evaluator**: admission, tools, delivery, the portal, presence, the bridges'
  admission projection and every management operation. A page may show statements; it judges none. A stricter question,
  such as whether somebody holds any management action even where it is denied, is a question of the evaluator too.
- **An answer may be kept only while the record stands as it was.** Each change of a statement, the tree or a suspension
  moves a revision, and an answer from before it is asked again.
- **A server whose channels cannot be told closes only itself.** Questions about its rooms are unavailable; those about
  everything else are answered.
- **One conformance set fixes the meaning.** Unresolved senders, *anyone*, denies,
  direct rooms and unregistered addresses, each with its expected verdict, run against
  the evaluator. An evaluator that answers differently fails the build.
- **The first administrator is made out of band**, by the
  [set-up link](../system/connections.md#set-up-from-nothing) the host prints: ordinary
  statements for every management action, on the instance. They carry no speak or view;
  those are separate statements, given through the [management
  boundary](#one-management-boundary) like everyone else's. Later the operator at the host can
  do the same for a person they name.
- An instance that held people and grants in files is converted once into
  identities, bindings and statements. The same questions are asked before and after,
  and a different answer stops the conversion. There is no compatibility layer.

**Why no permission engine beside it**, such as Ory Keto, OpenFGA or SpiceDB: each answers from relations in a store of its
own. Nora's statements hang on her people, rooms and member lists and need a source and a history, so her record is needed in
any case and the engine's store is a copy of it and of the tree. A copy needs publishing, a block until that is done, and proof that
no answer came from two versions. As the only store it could not change together with a member list. A policy language inside
Nora, such as Cedar, earns its place when others write policies; this contract is one closed table. **The reading that would reopen
this**: several applications that must share these permissions, or an evaluator too slow at the size an instance has.

## Scoped authority

Authority is scoped by the resource tree; the reading boundary stays the unit
([boundaries](../cognition/boundaries.md)).

- Registering, granting access and delegating power are separate operations.
  Adding a member does not permit appointing an operator or editing the operator's
  own authority.
- Holders approve their own links and ownership changes
  ([linking](linking.md)); room and unit administration cannot.
- The operator's authority at the host sets the first management authority and the
  identity lifecycle. It is established out of band, never by the first
  identity to issue a command in a room.

## One management boundary

Platform adapters, in-room requests and every client of [Nora's API](../api/README.md)
change identities, accounts, membership and grants through the same operations. None of them writes a
store on its own.

- Every operation carries a **typed actor** resolved once from the authenticated
  invocation: a service acting within its approved sources, a holder, a scoped
  operator or the operator at the host. A model argument or a quoted message never names
  the actor or widens a service's scope.
- In a chat, only a marked [administration request](administration.md) changes
  anything; the mark confers no authority. An ambiguous target or an unstated
  consequential scope asks first; a quoted or forwarded request is not a fresh
  instruction from its author.
- Operations carry an idempotency identity and the revisions they observed. Authority
  is checked again when the effect applies, so a revoked operator cannot act on an
  earlier interpretation, and a revocation invalidates cached decisions. One that a person
  asks for keeps who asked.
- **A signed-in person's change names what they saw**: the revision of everything they may read
  that stands for that subject on that resource. Another one there now refuses it. It tells
  them nothing of a statement they may not read. Every earlier change is in the record first.
- **Whoever is out of the caller's sight is nobody.** They can name somebody who is a member of a
  resource within their reach or holds a statement there that they may read. Anyone else
  gets the answer that an unknown id gets, and a resource beyond their reach the one
  that an unknown resource gets.
- A signed-in person's actor is who their [session](../web/sign-in.md) or
  [client sign-in](../api/callers.md#client-sign-in) proves, resolved
  by Nora for that request. Authentication supplies neither consent nor the host's
  authority, and each data path still checks its own unit audience.

### Nobody is locked out

- **The instance and each unit keep somebody who may delegate there.** A signed-in person's grant or
  retraction that would leave one without an active identity allowed `delegate` is refused, whether or not that
  identity has a passkey or a second factor. Nothing else is held to it: a suspension, a link or its undoing, or the host may still leave
  one with nobody.
- **One's own last management action on a resource is given up only by saying so again.**
- **Nobody writes a management action for themselves**, neither an allow nor a deny, nor lifts a
  deny of one. They may take back their own.

### Outcomes

Every management operation ends in one of the API's [operation
outcomes](../api/conventions.md#operations). It is *complete* only when the effect
committed and was read back, *incomplete* when part committed and reconciliation is
owed, and *unavailable* when a store could not be reached and nothing committed.

An explicit refusal and an inability to check are different, and neither
authorises. An unreachable authority is unavailable, never an implicit grant.
What Nora holds changes in one transaction: people, accounts, member lists, statements, the tree and suspension together,
or none of them. The sign-in service and the issuer are not in it. What they have to do, such as ending a session
that an unlinked account opened, is written down in that transaction as owed, and tried until it is read back. Nothing
waits for it: every door already goes by Nora's record, which refuses. Two things wait until the sign-in service
answers. [Letting somebody in again](identity.md#lifecycle) does, because from then on that record refuses no more. An
approved [link](linking.md) does, because both people are on hold from its first step to its last.
