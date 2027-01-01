---
class: design
subject: identity, platform accounts and identifiers, and where each fact about them is held
owns:
  - one identity
  - many accounts
  - a display name never authenticates
  - identifier kind
  - where each identity fact is held
  - identity suspension
  - Nora's own accounts
  - identity: "the stable registered subject Nora recognises across every platform, room and unit, to which admitted accounts resolve; humans, agents and bots share one model"
  - canonical person id: "the permanent identifier assigned to a registered identity at creation"
  - identity resolution: "mapping a platform account to its registered identity through a verified platform identifier"
  - platform account: "one provider-side registration with one or more typed identifiers, held by one identity"
  - display name: "descriptive text reported by a platform for a person, room or space"
  - display name cache: "the current platform-reported names of accounts, rooms and spaces, keyed by stable id and source scope"
  - conversational nicknames: "names used to recognise references to a person in conversation, kept by whoever may manage members or learned as scoped claims"
  - unmapped sender: "an account no identity holds, reported as a count and never an id, so its item stays unresolved with no person behind it"
area: identity
links:
  - {to: docs/design/identity/README.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/context.md, rel: uses}
  - {to: docs/design/cognition/claims.md, rel: uses}
  - {to: docs/design/platform/observations.md, rel: uses}
---

# Identity

## One identity, many accounts

An **identity** is the stable registered subject Nora recognises across every
platform, room and unit of an instance. Humans, agents and bots share one
model: registration, resolution and authority never classify the subject or how
its accounts are operated. A platform's bot flag describes an account; it neither
makes a second kind of identity nor decides permissions. It decides one thing: such an account
[wakes nobody](registration.md#bots-and-agents).

| term | meaning |
|---|---|
| **identity** | the canonical subject to which admitted accounts resolve |
| **platform account** | one provider-side registration, with one or more typed identifiers |
| **identifier** | a matchable value inside its platform and kind |
| **binding** | the verified association of an account with an identity |
| **account control** | what authentication evidence proves about one account |
| **principal** | the authenticated security identity kept for a request |

- An identity holds any number of accounts on one platform: a second phone, a
  second Discord. Many accounts per platform is the baseline, not an edge case.
- A grant to an identity covers every account it holds. Allowing an identity
  allows all its accounts.
- A controller who operates an agent's account and their own does not make those
  one identity; delegation never merges.
- Rooms and units refer to the same identity. Joining one allocates nothing.
- Each identity receives one **canonical person id**, assigned at registration. The
  id is immutable and never reused, including after retirement.
  Bindings attach platform accounts to that id.
- `former_person_ids` records only [linking redirects](linking.md#after-a-link)
  from retired ids to their approved survivor. A canonical person id is never
  renamed.
- A sender that code cannot resolve stays unresolved on the item; she may still
  record and, where the room admits it, reply, without a person behind it.

## A display name never authenticates

Names, nicknames and handles are descriptive text. People can rename
themselves and another account can take a freed handle. Nora resolves
identities and rooms by id, and checks ownership, admission and delivery by id.

## Conversational nicknames

Whoever may manage members keeps a list of well-known nicknames, each for one
person in one place, on the page [People](../web/manage.md#what-can-be-changed). This list seeds Nora's
recognition of conversational references within the current audience.
Nicknames Nora learns from conversation supplement the list as scoped
[Cognitive Graph claims](../cognition/claims.md).

## Display name cache

`SqlObservationStore` projects current names from
[platform observations](../platform/observations.md#display-name-capture) into
`platform_object_state`. Each name belongs to the stable id of its account,
room or space and carries its source scope.

The directory and member roster supply ids and any readable current name to
[context](../cognition/context.md), which owns their presentation. Reads apply
the current audience rules. A guild nickname remains scoped to its guild, and
an account name reaches a person entry through its verified binding.

## Identifiers

- An identifier's **kind** is fixed per platform, so a value of an unknown kind is
  refused: a phone or an account uuid on Signal and WhatsApp
  (alongside the WhatsApp linked id), a numeric user id on Discord and Telegram.
- A kind carries its issuer scope. Two different numbers for one account on one
  provider are two kinds, not interchangeable values.
- An identifier has exactly one owner, enforced where the binding is written.
  Repeated and concurrent discovery returns the existing registration.
- **An account's permanent identifier decides.** A platform may give some identifiers,
  such as a phone number, to somebody else later, so a binding also records the permanent
  one. It comes from the platform: its own listing of the account, or the sender it
  authenticated on a message where that is already the permanent identifier, as on Discord
  and Telegram. It never comes from what a message says. A sender known only by another
  identifier is looked up on the platform first. A binding made without a permanent one
  resolves nobody until that is done, by code or by the operator.
  A sender whose permanent identifier is not the recorded one is unresolved, whatever else
  the message carries.
- **The same holds for what Nora sends in private.** It goes to the recorded permanent
  identifier. Where a platform is addressed by another one, such as a phone number, it is
  sent only once the platform confirms that this still names the same account; otherwise it
  is refused.
- Resolving an identifier returns the exact account it names, never a preferred
  account of the identity, because that account is what a proof binds to.
- The identifier Nora receives and the one an operator can read are often
  different values. Nora therefore surfaces discovered identifiers; the operator
  or the holder confirms them against something they recognise. Discovery
  suggests and never binds.

## Where each fact is held

| fact | held in |
|---|---|
| that an identity exists, its name, whether it is suspended, and what its holder chose | Nora's identity record |
| which accounts it holds | Nora's verified binding store, in the same database |
| what it may do | [access](access.md#one-record-one-answer) statements, in the same database |
| its passkeys, second factor and sessions | the sign-in service, Ory Kratos, which knows the person only by canonical person id |
| consent to a link | Nora's [bilateral link service](linking.md) |
| a [client sign-in](../api/callers.md#client-sign-in): the client, the person's approval and its tokens | the issuer, Ory Hydra, which knows the person only by canonical person id |
| the rooms and units themselves | the [resource registry](resources.md), from what administrators added and the platforms reported |

- Each fact has that one writer. A store that cannot answer is unavailable: nothing
  falls back to a file, an earlier answer or a wider rule.
- **Ory and Nora share an id and nothing else.** No fact about a person is held on both sides, so none can differ. The
  sign-in service is told a label to show beside a passkey when one is made, and which Discord account
  [signs whom in](../web/sign-in.md#at-a-platforms-own-sign-in); neither is ever read back as a fact about the person.
- **Nora asks the sign-in service only who is signed in and how they proved it.** Taking in a message, remembering and
  reaching a decision about access go on while it is away.
- An identity record keeps the name given for the person and their consent, such as the social opt-out. Account bindings
  store ids, never names. Platform names come from the
  cache and curated nicknames from that [list](#conversational-nicknames).
- Each admitted identity is protected from its first durable publication; it is
  unavailable to dependent access until its registration is complete.
- **One way for every instance.** Each runs these stores for itself, a household
  of two included, and none reads another's. A second, file-held way of saying who people are would need its own
  sign-in, its own management and a proof that both answer alike.

## Social consent

The social opt-out is a consent decision. It is set explicitly at registration
and read across the identity and every retired identity it absorbed, so an
opt-out recorded on either applies after linking. An identity with none recorded is unavailable
to the reader, never a yes, and a changed preference stops later
input from reaching a model. Only the holder may clear their preference: they turn it off or
on under You, on with [fresh proof](../web/sign-in.md#fresh-proof), and nobody else is told.
On is written under every identity they hold or held, since any one that is off or
unrecorded withholds it.

The answer to [recognition](../media/consent.md#whose-yes-it-takes) is held and read across the
same identities, but there no answer is a no, unless the operator [includes
members](../media/consent.md#members-included-until-they-say-no). Its holder says yes with fresh proof, and may say no from
any room by asking Nora.

## Lifecycle

Leaving a room or unit ends that membership, not the identity. Revoking a binding
removes that account's ability to act as the identity. Suspending an identity is a
separate authorised operation enforced at every entry point, including existing
web sessions. It is held in Nora's identity record alone, because a sign-in service cannot stop messages that
arrive on a platform, and stands in front
of every [access](access.md#evaluation) check. A session or client sign-in is nobody's from that moment, whatever its
own service still says. Somebody is let in again only once every session they had is ended at the sign-in service,
so none from before comes back with them; while that service is away they stay suspended. An id that was linked into
another identity signs nobody in. Suspension refuses and takes nothing away: what
the identity was given stands, and is in force again when the suspension ends. A member
list that no longer names it takes back its own, as from anybody; one that names it
gives it nothing new meanwhile.

## Nora's own accounts

Nora's accounts follow the same typed-identifier model, so her own identifiers and
a person's are one concept with one matching rule. Her accounts come from the live
adapter identity, not a copy kept in prose. A degraded discovery is counted, never
silently reduced to one account. Her public handles are display text: they answer
questions about her accounts, never join sender matching or her own aliases, and a
missing handle is omitted rather than invented.

A member list is recorded without her account, by any form it has there, and not at all
while her account on that platform is unknown. So registering from a recorded list finds no
such account for her. Registering from a chat refuses her account too, and waits while it
cannot be told whether the named account is hers.
