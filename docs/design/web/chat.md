---
class: design
subject: "the conversation with Nora in the portal: the person's portal room, files sent in it, asking about what is on screen, progress and notifications"
owns:
  - asked about: "the thread, person, place, document or row a portal message was opened from, carried with the message as a reference and never as text"
  - answer: "where the answer a person's portal message is owed stands: waiting, working, answered, ended, or unknown when it cannot be read"
  - progress: "which step a running pass is at, named in plain words and never with its content"
  - notified device: "a browser of one session of a person's that they let be told that Nora wrote to the portal while nobody looks at it"
area: web
links:
  - {to: docs/design/identity/direct-messages.md, rel: uses}
  - {to: docs/design/conversation/README.md, rel: uses}
  - {to: docs/design/media/custody.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
---

# The conversation

## One conversation

Talking with Nora in the portal is talking in the person's
[portal room](../identity/direct-messages.md#the-portal-room): their private conversation
with her on her own surface, apart from the one on their chat accounts. The portal
shows its lines and no others. Nothing said on Signal, WhatsApp or another account
appears in it, and nothing said in it is sent there.

- The portal needs no bridge, because Nora owns both ends. [Nora's
  API](../api/contracts.md#telling-nora-something) is the intake: a `message` operation
  becomes the same [normalized message](../conversation/README.md#the-normalized-message)
  as any other, and takes the room's one turn slot.
- **It is said on Nora's own surface.** No platform stands between, so Nora states what
  a platform would. The surface is her API, one for every client of it: a message from
  the [command line](../api/clients.md#the-command-line) is said there too. There is no
  account to resolve or link. The sender is the signed-in person and the room is their
  portal room; Nora stamps both, and neither is taken from the request. The message's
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
- A reply is delivered once it is recorded in the portal room, where the person reads
  it, so its outcome is never uncertain. It is never sent to a chat account.
- Something due later that was begun in the portal is delivered there too, never to a
  chat account. A device the person lets be [notified](#notifications) is told that she
  wrote.
- The portal opens no group conversation. Nora reaches a group from here only by a
  relay or an approved [draft](cards.md#drafts).

## Pictures, files and voice

A message may carry files: pictures, videos, sounds, documents and voice notes, in the
order they were chosen, with words or without. Each is [sent
in](../media/custody.md#sent-in-through-the-portal) first, under a key its sender makes,
and the message names those keys.

- **One write.** The line, its files and the turn it is owed are recorded together, so a
  line never names a file that did not come. A file goes with one line; its key is then
  spent.
- **A file goes in as soon as it is chosen**, before the message is sent. One that cannot go
  says which it is and why while its sender still has the words, and nothing is sent until it is
  taken off or sent once more. What nobody sends is [let go
  of](../media/custody.md#sent-in-through-the-portal).
- **The device keeps the words and which files stood beside them**, never the bytes. After a
  reload, a file that had not arrived has to be chosen again. A message she would not take can be
  put back to where it was written, and its files go in anew.
- **A voice note is recorded on a press**, which is also when the browser asks for the
  microphone. It stands beside the words to be heard, sent or taken off, and closing the
  conversation ends the recording.
- **A key is its sender's own.** One that somebody else sent is an unknown key, and a
  message that names it is *rejected* and records nothing.
- **She reads them as from any chat.** Once the turn has the room's slot, the files go through the
  one [reading](../media/comprehension.md) every platform's media goes through, and a voice
  note's words are there before she answers. Of a photo she has a [copy without its
  place](../media/custody.md#sent-in-through-the-portal). A turn taken up again reads nothing twice. A
  file she cannot read is a file she says she cannot read: the message keeps its answer.
- **She answers the same way.** A picture or a clip of hers is taken into custody and named
  by her line, which is its delivery. One that cannot be kept is not written.
- **The holder alone sees them.** A line is read with its files, each with its kind, name,
  type, size and measures. The bytes are asked for apart, and whose room it is and whether
  the line is still shown are asked again before they go out. Nobody else learns that there
  is a file.

## Where it is open

- **Beside a wide page** it is open or closed as the person left it on that device. Until they
  choose, it begins open only where there is plenty of room.
- **Over a narrower page** it always begins closed, and Back closes it. So does going
  anywhere else, such as to her own page by her name at its head.
- **Beside [Circle](map.md) it takes a wider window** than beside any other page, because the
  map shares what is left with its list and its days. Where only the page before had room for
  it, it closes on the way to Circle, and on the way back it is as the person left it.
- **A window that changes its shape never opens it.** What was open beside the page and no
  longer fits there is closed, so that it never covers what somebody is reading.
- **That she has written while nobody looked** is one small mark on whatever opens the
  conversation, and on the way to its newest line where the person had gone back in it. It
  has no number and makes no sound. It goes once her newest line is on screen.
- **An address can ask for it**, on any page. It says that the conversation is to be
  open and nothing else, and becomes the page's own address again at once.

A web address in what either of them said is a link, readable as it was written. The portal
fetches nothing from it, and does not tell it where the reader came from.

## Before anything was said

An empty conversation says that its messages are not copied to the person's other chats, and
that Nora still remembers what she is told: what she comes to believe goes where
[boundaries](../cognition/boundaries.md#scope) lets it. It shows a few things to begin with.
They name nobody. One that is chosen goes into the message box and no further, and never
takes the place of what somebody has typed.

## Asking about what is on screen

The conversation can be opened from a thread, a person, a place, a document or a
single row. The message then carries what it was **asked about**, as a reference.
Code resolves the reference under what that person may see, and it anchors the
pass the way a quoted message does. So *why?* and *move it an hour* have a subject,
and Nora is never asked to guess what the screen showed.

- **It resolves when the turn runs, never when it is sent.** A message about something
  its sender may not see is taken like one about something that is not there, so the
  answer tells neither. It resolves only where both the person may see it and the portal room may
  show it; a row revised since is read at its current revision.
- **A document crosses as [boundaries](../cognition/boundaries.md#scope) say**: one of
  the portal room does, and one that belongs to another room does not, though the person
  may read it there.
- The line read back carries the reference with what the thing is called now, for whoever
  reads it. Without that right, there is no name.
- **A later turn still knows what an earlier line was about**, by the name the thing has now.
  The name comes under the same two conditions as the thing itself.

In the message box, typing `@` names a thread, a person, a place or a document out of
what the person may see, and sets the same reference. The words themselves carry no
code for it.

A message may also **answer one of her lines**, whole or in part. It carries the line as
its reference and the part that was picked; code keeps the part only if that line says
it. So her own words can be put back to her and never words she did not write.

A reference that does not resolve is shown to her as unavailable, and why: it could not be
read, or it is gone or not to be shown there, which are never told apart. Asking is
offered only where the portal room can read: what belongs to an affiliate unit is
shown there but cannot be asked about, because a direct room
[reads no affiliate unit](../cognition/boundaries.md#scope).

## While she works

Each of the person's own portal messages says where its **answer** stands: *waiting*
for her, *working* on it, *answered* once a line of hers answers it, or *ended* when
no answer will come. While nobody has given her a model a message waits, says so, and is answered
once she has one. A heads-up leaves it owed. *Ended* never says why: her silence,
a guard's refusal and a failure read alike. Asking again is a new message. The state
is read with the message, where her answer lands, never from the operation; when it
cannot be read, the message is still shown and its state is *unknown*. Her taking
it up, putting it back and ending it are each announced like a line, without the
state, so an open portal does not wait for its next read to learn of it.

While she is *working*, the same answer says her **progress**: the step she is at, in
one of four plain words, or in none.

| step | she is |
|---|---|
| **reading** | taking in the message, what belongs to it, or what she found |
| **looking** | looking something up |
| **writing** | putting a message into words, whichever room it is for |
| **drafting** | saying it in another room, which is known only once it is written |

- It carries no query, result or draft, and no name of a tool or a room. What none of
  the words fits, she does without one. What only readies her for the work, such as
  loading a skill, leaves the step what it was.
- A step shows from its beginning. Something she began that a guard then refuses may
  have shown its word for a moment.
- It belongs to the run that holds the turn and is recorded with it. A step of an
  earlier run is never shown.
- A change of step is announced as a change of the answer is. A step that cannot be
  recorded is left out and the last word stands until the next change: it never holds
  up her turn or ends it.
- The page shows a step long enough to be read; of those that come and go sooner only the
  last is shown. Of several messages that wait, the step is that of the one she is on.
  While her lines cannot be read, no step is shown.
- Where the person has gone back, a notice has only the newest lines read again while an
  answer is owed, so a step does not wait for old lines. No notice tells of an older line
  that was withdrawn, so all that is shown is read again once the answer has come, after
  any loss of access and when the connection returns.

A message appears whole.

Her words are not streamed as she writes them. A reply is
[guarded](../cognition/boundaries.md#egress) as a whole before anyone sees it, and
words already shown cannot be taken back. Progress is what makes the wait
legible instead. It is operational state, not an item.

## Notifications

A person may let a device be notified when Nora writes to the portal and they are
not looking. The notice says that she wrote, never what. It leads to the open
conversation, where the message is read through the ordinary path. A notice is not a delivery and settles
nothing; a device that cannot be notified loses no message.

- **A device is one browser of one session**, and is told only while that session
  lives. Its person alone reads it, adds it with [fresh proof](sign-in.md#fresh-proof)
  and removes it. The same browser added again is the same device. A browser that changes hands
  is told for whoever added it last. Where Nora ends a session she forgets its device with it, and
  a regular look forgets the others.
- **It is chosen in Settings, on the device itself**, and the browser asks only then. Where the
  browser cannot be told, that is said instead, and that an iPhone must have the portal on its
  home screen first. Each device stands with its session under You, where any can be taken off.
- **Signing out takes the device off**: Nora forgets it with the session, and the browser gives
  its address back.
- **A browser may renew its address by itself**, with nobody there to prove anything. It may do so
  only for the device of its own session, which gives nobody more than adding it did.
- **Looking is an open connection.** The portal holds its [live
  connection](../api/conventions.md#live-changes) only while its page is looked at. The
  door stores that a person holds one while notifications are on. A line written meanwhile owes
  their devices nothing, and Nora asks once more before she notifies.
- **Nora sends it, not the door**, as a [deterministic
  notification](../cognition/acts.md): no model takes part. What is owed is found from the
  line she recorded, so a restart in between loses nothing. Several lines at once are one notice,
  and a line older than an hour is not told any more.
- **A line is never told twice on one device.** A try is recorded before it is made. It is
  made again, a few times at most, only when the push service certainly took nothing.
- **What leaves is that a device got a notice** from this portal's address, and when. The maker of the browser runs its push
  service and learns that much. The notice is empty: no word, name, room or count, so
  there is nothing in it to seal. The device shows fixed words of its own, in the language chosen
  on it.
- **She calls only the address a browser registered**, under the rules for any address from
  outside: no private network, and no redirect followed.
- **It is off until the instance turns it on**, with a key pair of its own made at the
  host. What the [instance offers](../api/contracts.md#reading) gives the public half, which
  a browser registers for, and none while it is off.
