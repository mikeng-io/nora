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
  API](../api/contracts.md#telling-nora-something) is the intake: a message is durable before it is acknowledged, becomes the same
  [normalized message](../conversation/README.md#the-normalized-message) as any
  other, and takes the room's one turn slot.
- A message sent by the same person from another client of Nora's API, such as the
  [command line](../api/callers.md#the-command-line), is said on this same surface.
- The sender is the signed-in person. There is no portal account to resolve or
  link.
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
