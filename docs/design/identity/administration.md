---
class: design
subject: "administering Nora from a chat: the marked request, what it may change and how a room joins"
owns:
  - administration request: "a fresh message whose sender marks it with `!!!` as an instruction to change who is admitted, which rooms Nora is in or a room itself"
  - administration pass: "the pass that carries out one administration request, the only one offered tools that administer"
  - registering a room from a chat
area: identity
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/platform/administration.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
---

# Administration from a chat

People who may administer Nora do it where they already talk with her:

> @nora !!! register this room to the friends unit
>
> @nora !!! change the room name to Sunday hikers

The message is a client of the [one management
boundary](access.md#one-management-boundary), like the portal. It adds a way to ask,
never a second way to change something.

## The mark

- **In a group**, an administration request tags Nora and its own text then begins with
  `!!!`. Tagging everyone does not count as tagging her. **In a direct room** the mark is
  enough: she is already the one addressed.
- What follows the mark is ordinary language, short or long. There is no command grammar.
- The mark says *this is an instruction, not conversation*. It gives no authority.
- **Without the mark, no tool that administers is offered**, to an administrator or to
  anyone else, so talk about registering a room never registers one.
- Only a fresh message counts. An edit, a reaction, and quoted or forwarded text do not.
  A request that waited longer than [fresh proof](../web/sign-in.md#fresh-proof) lasts is
  not carried out; she asks for it again.

`!!!link` in a private chat is not an administration request: it is a holder's own act,
read by code ([linking](linking.md#carrying-a-code)).

## How one is carried out

1. **Code decides whether it runs.** The sender is the platform-authenticated account,
   resolved to its identity. Someone who holds no management action anywhere is refused
   in the same words whatever they asked, and no model runs.
2. **One administration pass reads the request.** It is shown the request and the
   accounts it mentions, the room it came from, the resources within the sender's reach
   and a question she left open with that sender. It is shown no transcript and nothing
   from the graph, and it is offered only the tools that administer, the platforms' own
   reads and the reply.
3. **The model names one operation and its values.** Code resolves the target, and the
   actor is never a value the model supplies.
4. **The management boundary carries it out**, checking the sender's authority on that
   target when the effect applies.
5. **She answers where she was asked**, with the outcome that was read back.

- A target she cannot settle is asked about. The question offers only choices the room she
  answers in may already see.
- A unit is taken only from the request's own words; one it does not name is asked for.
- Taking access away and removing a room are asked back once before they happen. The
  answer is itself a marked request from the same sender. Everything else is done and
  reported.

## What it may change

| change | needs, on the target |
|---|---|
| register an observed account | manage members |
| give or take back speak, view or direct | manage grants |
| register a room, or remove one registered from a chat | manage rooms |
| change a room on its platform, such as its name | manage rooms, through a [platform operation](../platform/administration.md) |

**Who administers is never changed from a chat**, and neither is a suspension or a setting
the configuration holds. A message proves control of an account and nothing more, so a
phone in the wrong hands must not be able to make itself an administrator.

## Registering a room

Nora can be added to a group by anyone in it. That places her in the group and in nothing
else: until the group is a registered room she records nothing there and answers nobody.

- **An administrator registers it from inside it**, naming the unit. They need manage
  rooms on that unit, and the unit must already exist.
- From an unregistered room the bridge lets through that request and nothing else
  ([admission](../platform/README.md#inbound)). Anyone else gets silence, which is also
  what an unknown room gives.
- Nothing said before the registration is fetched. She says in the room that she is now
  part of it, and in which unit.
- **A group people join by invitation is open to its members**: the registration also
  allows *anyone* to speak and view there, because the group already decides who is in it.
  That is a grant, so it needs manage grants as well; without it the room is registered,
  nobody is allowed yet, and she says so.
- **A channel of a server starts with no statement of its own.** Joining a server is often
  open to strangers.
- A private chat, a private thread and an excluded channel are never registered.
- Removing a room retires it: capture stops and its history stays where it was.

How such a room sits beside the configured ones is in
[resources](resources.md#declared-registered-from-a-chat-and-discovered).

## Registering the people in it

Registering a group room approves it as a [collection](access.md#roster-synchronisation).
Its members become identities without anyone being asked to do anything: from the roster
where the platform gives one, and otherwise when each first speaks. That grants nothing
and joins nobody to an identity that already exists.

## Why this shape

- **A mark and not a grammar**, because people remember one sign and not a list of
  commands, and because code can turn strangers away before a model runs.
- **A pass of its own**, because a tool that is never offered in conversation cannot be
  reached by something said, quoted or read there.
- **Registration from inside the room**, because it proves together that Nora is there and
  that an administrator wants her there. Placing her in a unit when somebody adds her would
  share that unit's memory with whoever is in the group.
