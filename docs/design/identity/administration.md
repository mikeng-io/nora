---
class: design
subject: "administering Nora from a chat: the marked request, what it may change and how a room joins"
owns:
  - administration request: "a fresh message whose sender marks it with `!!!` as an instruction to change who is admitted, which rooms Nora is in or a room itself"
  - administration pass: "the called pass a marked request opens, holding the administration tool class and the reply and nothing else"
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
   resolved to its identity. For someone who holds no management action no model runs:
   where they may speak they are refused in the same words whatever they asked, and
   elsewhere they get silence.
2. **The called pass the tag opens is an administration pass.** It is shown the request,
   the accounts it mentions, what the sender may administer [from
   there](#where-it-is-asked) and a question she left open with that sender. It is shown
   no transcript and nothing from the graph, and it reads nothing: a question about a room
   or a server is an ordinary message.
3. **The model names one operation, its target and its values.** The actor is never
   among them.
4. **The management boundary carries it out**, checking the sender's authority on that
   target when the effect applies.
5. **She answers where she was asked**, with the outcome that was read back.

- **Code holds the change to the request.** The unit, room or person it concerns is the
  room it was sent from, one the message mentions, or one whose name stands in the
  sender's own words; a new name for a room stands there too. Anything else is asked back,
  so text in somebody's display name cannot choose for the administrator.
- **Allowing *anyone* is not a change a chat can ask for.** It comes only with registering
  a room.
- Taking access away and removing a room are asked back once before they happen, and so
  is a registration that [brings new people into a unit](#registering-a-room). The answer
  is itself a marked request from the same sender, such as `!!! yes`, and stands for the
  target and values of the question it answers. Everything else is done and reported.

## Where it is asked

- **From a group room** a request reaches only that room's own unit. The pass is shown
  nothing of another unit, so no answer can tell one group about another.
- **From the sender's direct room** on a chat account it reaches everything they may
  administer, because nobody else reads the answer.
- **Never from the [portal room](direct-messages.md#the-portal-room).** Neither the browser
  (which has the [control panel](../web/control-panel.md) with
  [fresh proof](../web/sign-in.md#fresh-proof)) nor a
  [client sign-in](../api/callers.md#client-sign-in) has a platform authenticating an account
  for that message. A marked request sent there is refused and directs the person to the
  control panel; a message from a client sign-in records its origin so Nora enforces this when
  she takes it up.
- **From a room she is not registered in** it can only register that room. A unit the
  sender may not administer is answered like one that does not exist, and no unit is
  listed.

## What it may change

| change | needs, on the target |
|---|---|
| register an observed account | manage members |
| give a person speak, view or direct, or [take it away](#taking-access-away) | manage grants |
| register a room, or remove one | manage rooms |
| change a room on its platform, such as its name | manage rooms, through a [platform operation](../platform/administration.md) |

**A marked message is its own proof, and a limited one.** The platform has just
authenticated exactly that account, which is what [fresh
proof](../web/sign-in.md#fresh-proof) by signing in again shows. It cannot show whose hand
holds the phone. So what a chat can change is bounded:

- **Who administers is never changed from a chat**, nor is a suspension, a
  [connection](../system/connections.md) or a [setting](../system/settings.md).
- **No account joins an administrator's identity from a chat**
  ([linking](linking.md#carrying-a-code)).

A phone in the wrong hands can therefore do what its owner may do from a chat, and no
more. What it changed is answered where it was asked, recorded under its owner, and can be
taken back by any administrator.

### Taking access away

Taking an action away retracts the person's own allow of it there and always writes a deny,
because another statement, such as an allow for *anyone*, may still let them in. Giving it
back retracts that deny, and restores an allow of their own only if taking it away had
retracted one, so what came from a member list still ends when they leave. For somebody
with no deny there, giving writes the allow.

She answers with what was changed and any deny within the asker's
[reach](access.md#reading-access) that still stands against it. She adds in every answer
that a statement elsewhere may still decide, and never a computed verdict, which could
tell of statements above that reach.

## Registering a room

Nora can be added to a group by anyone in it. That places her in the group and in nothing
else: until the group is a registered room she records nothing there and answers nobody.

- **An administrator registers it from inside it**, naming the unit. They need manage
  rooms on that unit, and the unit must already exist.
- From an unregistered room the bridge lets through marked requests from an administrator
  and nothing else ([admission](../platform/README.md#inbound)), and the app refuses any
  that is not a registration. Anyone else gets silence.
- Nothing said before the registration is fetched. She says in the room that she is now
  part of it, and in which unit.
- **She asks back when others would come in.** When everyone in the group is already known
  in the unit, and nobody can join without being let in, it is done at once. Otherwise she
  asks once: how many people are new to the unit, whether a link lets others in, what the
  platform cannot tell her, that all of them will share the unit, and, where the member list
  is used, that they and whoever joins later can see the room in the portal.
- **A group chat's members may speak there**: the registration also allows *anyone* to
  speak, because only the group's members can write in it. That is a grant, so it needs
  manage grants as well; without it the room is registered without one, and she says so.
- **It never allows *anyone* to view.** *Anyone* is everybody Nora meets, not the group, so
  the portal would show the room to people who were never in it. Where the
  [member list is used](registration.md), each member is allowed view
  from it, under the same manage grants, and loses it on leaving. Elsewhere view is given
  to a person by name.
- **A channel of a server, and a group its platform marks as public, get no such
  statement**, because strangers can walk in. Only those already allowed on the unit or
  the server may speak there. A group that later becomes public, or whose link is opened
  after it was registered without one, loses the statement, and she says so.
- A private chat, a private thread and an excluded channel are never registered.
- **Registering starts from a clean room.** It first ends any allow for *anyone* and any
  statement derived from a member list that the room still holds from before, however it was
  held then. Denies and administrators stay.
- **Removing a room retires it**: capture stops and its history stays where it was. The
  allow for *anyone* ends with it. Every other statement on it stays, inert, so removing a
  room and registering it again lifts nobody's deny and unseats no administrator.

How such a room sits beside discovered ones is in
[resources](resources.md#added-and-discovered).

## Registering the people in it

Registering a group room approves it as a [collection](registration.md#roster-synchronisation).
Its people become identities without anyone being asked to do anything: a small closed
group from its member list, and a server, an open group or a large one as each person
first speaks ([who is registered, and when](registration.md)). Being
registered allows nothing by itself and joins nobody to an identity that already exists;
only the member list also gives [view](#registering-a-room) of that room.

## Why this shape

- **A mark and not a grammar**, because people remember one sign and not a list of
  commands, and because code can turn strangers away before a model runs.
- **A pass of its own**, because a tool that is never offered in conversation cannot be
  reached by something said, quoted or read there, and because a pass that reads nothing
  cannot be steered by what it reads.
- **Registration from inside the room**, because it proves together that Nora is there and
  that an administrator wants her there. A room added on a page [waits for the same
  proof](resources.md#added-and-discovered). Placing her in a unit when somebody adds her would
  share that unit's memory with whoever is in the group.
