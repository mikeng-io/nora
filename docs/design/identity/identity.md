---
class: design
subject: identity, platform accounts and identifiers, and the two backends that hold them
owns:
  - one identity
  - many accounts
  - a display name never authenticates
  - identifier kind
  - identity backend
  - identity suspension
  - Nora's own accounts
  - identity: "the stable registered subject Nora recognises across every platform, room and unit, to which admitted accounts resolve; humans, agents and bots share one model"
  - canonical person id: "the permanent identifier assigned to a registered identity at creation"
  - identity resolution: "mapping a platform account to its registered identity through a verified platform identifier"
  - platform account: "one provider-side registration with one or more typed identifiers, held by one identity"
  - display name: "descriptive text reported by a platform for a person, room or space"
  - display name cache
  - conversational nicknames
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
platform, room and unit of an installation. Humans, agents and bots share one
model: registration, resolution and authority never classify the subject or how
its accounts are operated. A platform's bot flag describes an account; it neither
makes a second kind of identity nor decides permissions.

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
- Each identity receives one **canonical person id**, assigned at registration in
  managed mode or declared statically in `identity.toml` in file mode. The id
  is immutable and never reused, including after retirement or a backend handoff.
  Bindings attach platform accounts to that id.
- A sender that code cannot resolve stays unresolved on the item; she may still
  record and, where the room admits it, reply, without a person behind it.

## A display name never authenticates

Names, nicknames and handles are descriptive text. People can rename
themselves and another account can take a freed handle. Nora resolves
identities and rooms by id, and checks ownership, admission and delivery by id.

## Conversational nicknames

The operator maintains a reference list of well-known nicknames in
`identity.toml`, keyed by canonical person id. This list seeds Nora's
recognition of conversational references within the current audience.
Nicknames Nora learns from conversation supplement the list as scoped
[Cognitive Graph claims](../cognition/claims.md).

## Display name cache

Each bridge records available names on first sight from its platform's API or
events and refreshes them when the platform reports a change. Reads from the
platform can fill gaps and reconcile missed changes.

| platform | observations |
|---|---|
| Signal | group name and profile name from group and profile updates |
| WhatsApp | group subject and sender pushname |
| Discord | display names and nicknames from member updates, and room and space names from channel and guild updates |
| Instagram | thread title and account username |

`SqlObservationStore` folds these observations into `platform_object_state`,
the one cache of current platform object state. Each name belongs to the
stable id of the account, room or space and carries its source scope. The
Discord scheduled-event parser's `channel_name` is evidence about that event.
Room names need their own channel observations so a rename refreshes the
channel's name even if no scheduled event changes.

A newer observation supersedes the previous value it covers, and an explicit
clear makes the name absent. See [native observations](../platform/observations.md)
for ordering and coverage.

The directory and member roster supply ids and any readable current name to
[context](../cognition/context.md), which owns their presentation. Reads apply
the current audience rules. A guild nickname remains scoped to its guild, and
an account name reaches a person entry through its verified binding.

A cutover to this contract seeds the cache from authorized platform reads and
name observations before removing platform display fields from identity and
policy files.

## Identifiers

- An identifier's **kind** is fixed per platform, so a typo is a startup error and
  not a silently ignored key: a phone or an account uuid on Signal and WhatsApp
  (alongside the WhatsApp linked id), a numeric user id on Discord and Telegram.
- A kind carries its issuer scope. Two different numbers for one account on one
  provider are two kinds, not interchangeable values.
- An identifier has exactly one owner, enforced where the binding is written.
  Repeated and concurrent discovery returns the existing registration.
- Resolving an identifier returns the exact account it names, never a preferred
  account of the identity, because that account is what a proof binds to.
- The identifier Nora receives and the one an operator can read are often
  different values. Nora therefore surfaces discovered identifiers; the operator
  or the holder confirms them against something they recognise. Discovery
  suggests and never binds.

## Two backends, one writer

| responsibility | file backend | managed backend |
|---|---|---|
| identity roster | canonical person ids declared in the identity file | Ory identity records created with the canonical person id as their fixed correlation key |
| account ownership | the validated identity file | Nora's verified binding store |
| [access](access.md) | simple access control: two roles in the authored policy file | fine-grained statements in a scoped grant store |
| link consent | operator-maintained bindings | Nora's [bilateral link service](linking.md) |
| [resources](resources.md) and topology | the resource registry, declared in Nora configuration | the same resource registry |

- The file backend suits one person or a small group on any number of platforms.
  Its writes are operator edits; management in a room reports that management is
  operator-maintained and edits nothing.
- A deployment selects one backend at startup. Managed grants are never merged
  with file allowlists, and a failed managed service never falls back to a
  permissive or stale file. Moving either way is an explicit validated handoff
  ([access](access.md#one-contract-two-stores)).
- Each admitted identity is protected from its first durable publication; it is
  unavailable to dependent access until its registration is complete.

## Configuration ownership

- `identity.toml` holds each person's canonical id, platform account ids and
  operator-curated nicknames.
- `policy.toml` holds room ids, unit membership, admission and trust, plus at
  most one [short purpose note](resources.md#settings) per room. Policy
  refers to people solely by canonical person id.
- The [display name cache](#display-name-cache) holds current platform names.

## Social consent

The social opt-out is a consent decision. It is set explicitly at registration
and read across the identity and every retired identity it absorbed, so an
opt-out recorded on either applies after linking. A missing or malformed
preference is unavailable to the reader, and a changed preference stops later
input from reaching a model. Only the holder may clear their preference.

## Lifecycle

Leaving a room or unit ends that membership, not the identity. Revoking a binding
removes that account's ability to act as the identity. Suspending an identity is a
separate authorised operation enforced at every entry point, including existing
web sessions; a login-state change alone is not assumed to stop messages that
arrive on another platform. Suspension is held with the identity under either
backend, stands in front of every [access](access.md#evaluation) check and travels
with the identity in a handoff.

## Nora's own accounts

Nora's accounts follow the same typed-identifier model, so her own identifiers and
a person's are one concept with one matching rule. Her accounts come from the live
adapter identity, not a copy kept in prose. A degraded discovery is counted, never
silently reduced to one account. Her public handles are display text: they answer
questions about her accounts, never join sender matching or her own aliases, and a
missing handle is omitted rather than invented.
