---
class: adr
subject: People administer Nora by a marked message in ordinary language, and each platform's own operations are forwarded from a closed table
owns: []
---

# 0049 · People administer Nora by a marked message, and platform operations are forwarded from a table

- **Status:** accepted (operator, 2026-12-22)
- **Date:** 2026-12-22
- **Index:** none until it is built

## Context

An administrator wants to register a room, admit people or rename a group by telling Nora, where
they already talk to her. The first form of this was a fixed command for members alone, beside a
tool that any ordinary turn was offered.

Each platform also has a large interface of its own. Discord publishes 250 operations and Telegram
about 190, and both include calls that delete rooms or change who administers them. A tool for
every operation is a second interface to write for each platform.

A room joined Nora only when the operator edited a file on the host.

## Decision

1. **A message is an administration request only when it is marked `!!!`**, after tagging Nora in a
   group. The rest is ordinary language. Without the mark no tool that administers is offered.
2. **Code refuses a sender with no management action before a model runs**, holds the change to
   what the request itself names, and checks the target again when it applies. From a group, a
   request reaches only that group's own unit.
3. **A room can be registered from inside it** by an administrator of the unit. The registry keeps
   it; the operator's configuration is never written, and wins when it declares the same room.
4. **A new management action, manage rooms**, covers registering, removing and changing a room.
5. **Accounts are linked by a code the person carries** from one to the other, and both still
   approve. An administrator's side is approved in the portal.
6. **An administrator always has a passkey or a second factor.** A code sent to a chat account is
   never an administrator's proof and never adds one.
7. **Each platform has one tool, offered only to a marked request, which forwards the platform's
   own calls from a closed table** of operations and parameters. It changes and never only reads,
   and it answers a request for help from that table.
8. **People are registered from the member list only in a small closed group.** In a server, a
   group anyone can join, a large group, or where the platform gives no list, each is registered on first
   speaking. The rule is the same on every platform.

The design is in [administration](../design/identity/administration.md),
[platform operations](../design/platform/administration.md) and
[linking](../design/identity/linking.md).

## Consequences

- One way to administer from a chat, and nothing to memorise beyond the mark.
- A new platform operation is a row in a table.

**Worse**

- **The configuration alone no longer names every room.** A backup needs the database as well, and
  whatever publishes the bridges' admission must read both.
- **A bridge has something to let through from a room and a sender it does not know**: one marked
  form and one code form, text only.
- **Nobody can be made an administrator before setting up a passkey or a second factor**, and one
  who loses every one needs the operator at the host.
- **The model must know several platforms' vocabularies.** Asking for help costs one more call.
- **In a large server Nora knows only who has spoken.** Somebody silent has no identity to link,
  deny or name in the portal until they speak or an administrator names them.
- **Whoever can add members to a registered group decides who may talk with Nora there.**
- **Somebody holding an administrator's unlocked phone can do from a chat what its owner may.**
  Its changes are recorded and can be taken back; making administrators and joining their identity
  stay out of reach.

## Rejected

- **A second form of each platform's tool that only reads, in ordinary turns.** Up to five more
  tools on every message, for much that the room directory and the existing reads already answer.
- **A command grammar.** Precise, but people do not remember one, and the model already
  understands the sentence.
- **Administration tools in every turn, guarded by permission alone.** Conversation about an
  administrator's plans could then carry them out.
- **One vocabulary of Nora's own across platforms.** It has to be written, mapped and kept level
  with each platform, and still fits none of them.
- **The whole platform interface behind the tool.** The harmful calls are in it.
- **The operations listed in the tool's description or in a skill.** The first is paid for on every
  turn, and the second is a copy that goes stale.
- **Registering a room when Nora is added to it.** Anyone can add her, and a unit's rooms share
  what she knows.
- **Writing the registration into the configuration file.** The operator edits it by hand, and a
  process that reads chats would be rewriting its own admission.
- **Registering every member of a large server.** Most never speak to her. Each costs an identity,
  and the whole list is worked through again at every reconciliation while other access changes
  wait. The largest list measured is 240 members: 8 seconds to register, 6 to reconcile.
- **Linking accounts by a matching phone number or an administrator's word.** Numbers pass to other
  people, and a wrong link joins two people's private conversations.

Reopen the seventh decision if most operations turn out to need code of their own. Raise the limit
in the eighth when a larger list has been measured.
