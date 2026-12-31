---
class: design
subject: "which people are registered as identities without anyone's work, and when, on every platform"
owns:
  - automatic registration: "making an observed account an identity of its own, from a member list or on first speaking, which allows nothing by itself"
  - list limit: "the largest member list registered as a whole, one number for every platform"
  - roster synchronisation
  - bot or agent account: "an account its platform marks as automatic, or that somebody who manages members says is; what it says wakes nobody"
area: identity
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/administration.md, rel: uses}
  - {to: docs/design/identity/identity.md, rel: uses}
---

# Registration

Nobody registers members one by one. The rule is the same on every platform, and it goes
by the kind and size of the collection, never by which platform it is on:

| collection | its people are registered |
|---|---|
| a group nobody can join without being let in, up to the list limit | from its member list, and as they join |
| a server, a group that is public or whose link lets people straight in, or any collection over the limit | each when they first speak in a registered room |
| any collection whose member list cannot be read | each when they first speak in a registered room |

- **An administrator may name one observed account** at any time
  ([administration](administration.md#what-it-may-change)), from a chat or through
  [her API](../api/contracts.md#reading), where only an account on the room's own member list can be named.
- **The list limit is one number for every platform**, no larger than the largest member
  list whose registration has been measured.
- **A group is open when its platform says strangers can walk in**: it is public, or its
  join link is on and needs no approval. Where the platform cannot say whether a link is in
  use, as on WhatsApp, the group counts as closed here, because the limit still holds and
  the administrator is told what whoever joins will see before the
  [room is registered](administration.md#registering-a-room).
- **Speaking is sending a message of one's own**, a voice note included. A join notice, a
  reaction, a vote or an edit is not speaking.
- **First speaking registers the account the platform names as the sender**, on its
  [permanent identifier](identity.md#identifiers). A message that names none, such as one
  sent as a channel or by an anonymous administrator, registers nobody. Neither does a
  private message by itself.
- **A [bot or an agent](#bots-and-agents) is never registered by itself**, neither from a list nor by speaking. An
  administrator may name one, which says who it is and not that it is answered.
- It says who spoke, never who else is present. A member who is not registered still counts
  in a room's audience as somebody unknown.
- **Where the list is not used, no statement is derived from it.** A large server is opened
  with one authored statement that lets *anyone* speak on its space or a channel, never
  with one for each member. Letting *anyone* view as well shows it in the portal to
  everybody Nora knows, so it is a choice of its own.
- **A collection that grows past the limit** keeps everybody already registered and
  registers the rest as they speak. A statement derived earlier still ends when its
  identity leaves.

## Bots and agents

An account is a **bot's or an agent's** when its platform marks it so, or when somebody who manages members in a
room it is in says that it is one. Signal, WhatsApp and Instagram mark none, so there it has to be said.

- **What it says wakes nobody.** It is recorded like any message, and no statement changes that. So two agents
  in one room do not answer each other.
- **A mark that somebody made holds where they manage members and below**, and nowhere else: never in a private
  chat, and never on somebody who holds a management action. Whoever is marked sees it on their own page.
- **Until one is marked, a guard stands in.** It counts every turn that a message called in a group room, over a
  long stretch, whoever wrote and whatever it answered. Past a bound far above what people reach she
  lets the room rest a while, and whoever manages members there is told that an account may be an agent's. So no number of
  unmarked agents makes her answer faster than that bound. A private chat has no such guard.
- Saying it and taking it back are operations, on the page [People](../web/manage.md#what-can-be-changed). What the platform
  marks cannot be taken back.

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
- **A list takes back only what a list gave.** Where members were let in by hand or by an import, a list
  adds its own people beside them; whoever of the first leaves keeps the room until somebody takes it away. A room
  that no list is read for has no count of who is unknown.
- A server roster is not a channel audience: a room's membership and disclosure use
  the channel's own visibility. Leaving a collection retracts only the grants
  derived from that collection.
- Registering an observed account grants no access and claims no other identity's
  account.
- **An account that belongs to nobody stops no list.** It counts as somebody unknown who is there. While a list has one, or
  was not counted, its room and every room of its server are not read as ones where everybody is known: nothing
  from elsewhere, no document and no post is used there. What was said there is still known to whoever is known to be in it,
  in [other places](../system/read-path.md#four-clearances) where only they are. A list that cannot be
  taken over, because an entry does not name one account for certain, still closes the room. The count falls only once a
  whole list without them is in force. A source's newest list of a collection stands for its earlier ones in every room
  that both are of, and never for another source's.
- **Every room's list is read now and then**, also where nobody calls Nora: when she
  starts and some times a day, one room after the other. What the platform
  [calls the room](resources.md#what-a-room-is-called) comes with it.

## What each platform can report

| platform | member list | joins and leaves |
|---|---|---|
| Signal | a group's | seen by reading the list again |
| WhatsApp | a group's | reported |
| Instagram | a group thread's | reported |
| Discord | the server's, never one channel's | reported |
| Telegram | none for a bot | never enough to build a list |

A new platform adds a row here and no rule of its own.
