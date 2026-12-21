---
class: design
subject: "the conversation with Nora in the portal: one direct room, asking about what is on screen, progress and notifications"
owns:
  - asked about: "the thread, person, place, document or row a portal message was opened from, carried with the message as a reference and never as text"
  - progress: "which step a running pass is at, named in plain words and never with its content"
area: web
links:
  - {to: docs/design/identity/direct-messages.md, rel: uses}
  - {to: docs/design/conversation/README.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
---

# The conversation

## One conversation

Talking with Nora in the portal is talking in the person's
[direct room](../identity/direct-messages.md). The portal is one more surface of
it, beside the person's chat accounts: the history shows every line of the room,
marked with where it was said, and something begun on a phone's messenger
continues in the portal.

- The portal needs no bridge, because Nora owns both ends. [Nora's
  API](../api/contracts.md#telling-nora-something) is the intake: a `message` operation
  becomes the same [normalized message](../conversation/README.md#the-normalized-message)
  as any other, and takes the room's one turn slot.
- **It is said on Nora's own surface.** No platform stands between, so Nora states what
  a platform would. The surface is her API, one for every client of it: a message from
  the [command line](../api/callers.md#the-command-line) is said there too. There is no
  account to resolve or link. The sender is the signed-in person and the room is their
  direct room; Nora stamps both, and neither is taken from the request. The message's
  handle on this surface is its operation's identity, so sending it twice records it
  once.
- **It is durable before it is acknowledged.** The message and the turn it is owed are
  recorded in one write, with the operation. The operation is *complete* when that write
  is, whether or not she has answered: her reply is a line of the room, read like any
  other, and [progress](#while-she-works) covers the wait. A person not allowed `direct`
  is *denied* and no message is recorded. When that cannot be asked the answer is
  *unavailable*, nothing is recorded, and the message stays with its sender to send
  again.
- **An owed turn outlives the process that took it.** A recorded message whose turn has
  no recorded reply outcome, and whose owner has died, is found and run, as
  [execution](../cognition/execution.md#settlement-and-failure) recovers any other work.
  It is owned as a queued platform event is,
  [until its work is durable](../platform/README.md#inbound): admission is asked again,
  and the scope's slot is taken. The operation is never sent again for it, and a reply
  already recorded is never written twice.
- A reply goes to the surface the message came from. A reply to the portal is
  delivered once it is recorded where the person can read it, so its outcome is
  never uncertain. It is not also sent to their chat account.
- Something due later is not a reply. When it was begun in the portal it goes to the
  chat account the person last wrote from, where they will see it, and to the portal
  only when they have none.
- The portal opens no group conversation. Nora reaches a group from here only by a
  relay or an approved [draft](cards.md#drafts).

## Asking about what is on screen

The conversation can be opened from a thread, a person, a place, a document or a
single row. The message then carries what it was **asked about**, as a reference.
Code resolves the reference under what that person may see, and it anchors the
pass the way a quoted message does. So *why?* and *move it an hour* have a subject,
and Nora is never asked to guess what the screen showed.

In the message box, typing `@` names a thread, a person, a place or a document out of
what the person may see, and sets the same reference. The words themselves carry no
code for it.

A message may also **answer one of her lines**, whole or in part. It carries the line as
its reference and the part that was picked; code keeps the part only if that line says
it. So her own words can be put back to her and never words she did not write.

A reference that no longer resolves is shown to her as unavailable. Asking is
offered only where the direct room can read: what belongs to an affiliate unit is
shown there but cannot be asked about, because a direct room
[reads no affiliate unit](../cognition/boundaries.md#scope).

## While she works

The portal shows **progress**: that she is reading, looking something up or
writing, each step in plain words. It carries no query, result or draft. A message
appears whole.

Her words are not streamed as she writes them. A reply is
[guarded](../cognition/boundaries.md#egress) as a whole before anyone sees it, and
words already shown cannot be taken back. Progress is what makes the wait
legible instead. It is operational state, not an item.

## Notifications

A person may let a device be notified when Nora writes to the portal and they are
not looking. The notice says that she wrote, never what. It leads to the message,
which is read through the ordinary path. A notice is not a delivery and settles
nothing; a device that cannot be notified loses no message.
