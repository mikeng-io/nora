---
class: design
subject: "the live call: one person talking with Nora aloud, in one open pass of the engagement loop"
owns:
  - live call: "a spoken conversation with Nora that one signed-in person starts from their portal and either side ends"
  - live pass: "the one engagement pass that lasts as long as a live call and speaks for itself"
  - speech model: "a model that hears sound and answers in sound by itself, with no text step between"
  - call host: "the process that carries a live call's sound between its page and the speech model, for the live pass that the main process holds"
  - followed face: "one face in a live call's camera, held together from picture to picture for as long as it is in view; a name belongs to it and to no single picture"
  - call request: "what a person asks for in a live call that the live pass may not or cannot do itself, answered in writing by a called pass of the same room and then said aloud"
area: voice
links:
  - {to: docs/design/voice/README.md, rel: uses}
  - {to: docs/design/cognition/loop.md, rel: uses}
  - {to: docs/design/cognition/surface.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/identity/direct-messages.md, rel: uses}
  - {to: docs/design/web/chat.md, rel: uses}
  - {to: docs/design/media/recognition.md, rel: uses}
  - {to: docs/design/media/consent.md, rel: uses}
---

# The live call

A live call is a person talking with Nora aloud, as on a telephone. It is **not a
second Nora and not a third loop**: it is one more [pass](../cognition/loop.md#passes) of
the engagement loop, with the same doctrine, the same graph and the same boundaries. Only
its executor differs. A [speech model](#parts) listens, thinks and speaks by itself, so
the pass stays open and holds many exchanges, where a called pass answers once and ends.

It is an experiment. It is off unless an instance turns it on, and then only for the
people it names. Nothing else depends on it.

## Parts

| part | does | never does |
|---|---|---|
| **the call page** | takes the microphone, and the camera when asked; plays her voice; shows what she is doing and whom she sees | hold a credential, or reach the speech model itself |
| **the call host** | a process of its own: holds the line to the speech model, carries sound both ways and marks the camera's pictures as it is told | read the graph, build a context, or decide what she says or who somebody is |
| **the live pass**, in the main process | gives the call its context, runs its looks, follows who is in the picture, guards and records its words, opens its call requests, ends it | carry sound |
| **the speech model** | hears, thinks, asks for a look, speaks | read the graph, or act, by itself |

**How sound and pictures travel.** The page reaches the [public door](../api/callers.md#two-doors-one-api),
which asks who is calling and whether they may, as for everything it serves, and passes
them on to the call host. The call host is [a service](../api/callers.md#her-services) to the
main process and holds one line to its private door for as long as the call lasts. The context
comes over it when the call opens, then each look, every word, and the camera's pictures when
[who is in them](#who-is-in-the-picture) is to be known. So one door still faces the internet,
the public door and the main process still never call each other, and the main process carries no
sound, as with the [audio controller](README.md#parts). When either of the two is gone, the other
notices at once and the call ends.

The host speaks to the model through one port, so that another model can take its place.

## Whose call it is

- **Only the person starts one**, by a press on a button that says so, beside the message box of their own
  [conversation](../web/chat.md) in the portal or with her in the [World](../web/world.md#nora-in-it). Nora never calls anybody, and nothing
  listens before the press or after the end. A client the person let in may not start one.
- **The call page is that conversation, spoken.** It covers the window while the call
  lasts, has no place in the navigation, and ends where it began, with the call's lines
  there to be read.
- It is held in the person's [portal room](../identity/direct-messages.md#the-portal-room),
  under that room's scope and seal. What may be said in it is what may be written there.
- One person has one call at a time. It does not take the room's turn slot, so a message
  typed meanwhile is answered as always. What is said in the call is owed no written answer;
  only a [call request](#call-requests) is.
- **A voice is never recognised as a person.** Whoever speaks near the microphone is
  heard. A line of the call is evidence that it was said in that person's call, and is not
  proof of who said it.
- **A quiet call ends by itself, soon.** Quiet is when neither speaks, she is looking
  nothing up and no [call request](#call-requests) is waiting for its answer, the camera on or off. The page says so shortly before, and a word keeps the
  call. A very long call ends too.

## What she knows

[Context assembly](../agent/assembly.md) builds the live pass's context once, when the call
starts, from an occasion of its own: the doctrine, the person, the room's recent
transcript, the clock and what is on her mind about them. It is the called pass's context
made shorter, never a prompt written beside it. What the call needs later, it
looks up; only [who is in the picture](#who-is-in-the-picture) is it told as it goes.

A call begins without a question to remember by, so its records are what the person may know of all
that is remembered since yesterday began, what others said in their shared rooms included.

**A call sets no tone.** How close, playful or formal she is comes from the profiles: how this
person talks, and the [culture](../cognition/claims.md#parts-of-a-profile) of the conversation and
the unit, which is how people in the rooms of this person talk with one another. The call only
says how anything is said aloud.

If that context cannot be built, there is no call.

### Who is in the picture

While the camera is on she knows whom she is looking at, without being asked, and which face is
whose. A camera gives single pictures, and a face turned away cannot be recognised, so recognising
each picture by itself would lose somebody each time they look aside. Therefore a **name belongs to a
followed face**, never to one picture.

| step | done by | what |
|---|---|---|
| **find** | the live pass | [recognition](../media/recognition.md#on-the-camera-of-a-live-call) finds the faces of the newest picture, one picture at a time, compares them and asks for consent |
| **follow** | the live pass | joins each face to the followed face it continues, or begins a new one |
| **mark** | the call host | draws round each face of that same picture its number and who it is, or that she does not know them |
| **tell** | the call host | gives the speech model the marked picture and, when who is there has changed, one line in words |

The talk never waits for it. A picture that is not marked within a short bound goes on plain, never
with the marks of an earlier one, and a plain picture says nothing of who is there.

**Following a face**

- A face continues a followed one when it is **like** what that was a moment ago. A face too turned or too
  blurred to compare continues the one that was **in its place** in the picture before, and none that was
  out of sight between. A place says nothing once somebody else is not where they were, for then the
  camera may have moved. So somebody who turns their head stays who they are, also before a moving
  camera, and somebody else in the same seat does not become them. In doubt it is a new face.
- **A name needs a *sure* answer that holds over several pictures**, because a name said aloud
  cannot be taken back. After that a face too turned or too blurred to compare says nothing against it.
- **The name goes, and must be won again,** when the face is seen clearly and is not like its person's own
  pictures, or for several clear pictures not surely, when it can no longer be told which of two faces is which, for both of them, and when
  [consent](../media/consent.md) no longer lets that person be recognised, from the next picture on.
- Two faces in one picture never have one name.
- A face out of sight for a moment is still there. After that it has left, and a face that
  appears is a new one. When the camera goes off or is changed for the other one, everybody has left.

**What she is told**

- **The words are what counts, a mark only says which face they mean.** Anybody can hold up a sign with
  a name on it, so a name that the words do not give is only something written in the picture.
- The line says who is there now, from left to right, who came back and who left. Somebody who was
  named before in this call *comes back* and is no news to be greeted. A head turned away is no change.
- Everybody without a name is somebody she does not know, in the mark as in the words, and nothing says why.
  *Nobody is there*, *somebody she does not know* and *she could not look* are three different things to be told.
- **Knowing is not announcing.** She speaks as anybody does who sees somebody they know come in,
  and reads out no list.

**What holds beside it**

- **It has a switch of its own**, off until the operator turns it on, and recognises only
  whom [consent](../media/consent.md) lets it.
- **The caller sees the same marks** on the page, over their own picture, so a mistake shows at once.
  They may also have all that was measured shown there, to see or to show others how it works. Those
  are the real numbers and none is made up, they reach that page alone, and of somebody without a
  name they never say whom they are like.
- **A face settles nothing.** It proves neither who speaks nor whose call it is. That
  somebody else is there never makes her freer. A caller chooses where they take a call, so what the
  call may use is theirs, as in any private chat.
- **The caller may say that a face is theirs**, by a press on the page while one is in view whom
  she does not know, as far as they may be recognised themselves. She then knows them by it until the
  call ends. It is their word and proves nothing, it is never set on a face that may be somebody
  else's she knows, and only their own call hears of it.
- **The caller may say who somebody is that she does not know**, by a press on that face and a name. It holds until the
  call ends, for that followed face and its like. The name is an [acquaintance](../cognition/acquaintances.md)'s: a member's is
  refused, for only [consent](../media/consent.md) lets her recognise one, and it is never set on a face that may be somebody
  else's she knows. Said aloud it names no face, for a voice can be anybody's.
- **Nothing of it is learned or kept**: no reference, no sighting, no mark. What was measured of a face
  is held in memory while the face is followed and goes with it, or with the call where the caller
  said whose it was. A name she says stands in her line like any other word.

## What she can do

| | in the live pass |
|---|---|
| **look** tools that answer quickly | yes, by herself |
| every other tool, a slow look among them | no; a [call request](#call-requests) |
| propose or commit to the graph | no |

- **What she says about people, plans or the world comes from her context or from a
  look.** She looks before she speaks of it. A look that was cut short or could not be made
  is *unavailable*; only a finished look can say that there is *nothing*.
- No look that its platform reports to its subject is made in a call or for a call request:
  a voice near the phone may have asked for it.
- A look that has not answered within the pass's wait window is stopped and is unavailable.
  It never becomes delegated work, which a live pass could not commit.
- **While she looks, the page may show words of it**: some of what she looks for and of what
  she found. They pass the same guards as her speech, and what was found shows only from
  items its person could open in the portal. Anything else, her own notes and working rows
  among it, shows as [a plain step](../web/chat.md#while-she-works) and nothing more.

### Call requests

What needs thought, an act or a promise becomes a **call request**: a **called pass** of the
same room, which takes the room's turn slot, reads the call's lines so far and answers with
`message_send` through the guards, like any answer. The talk goes on meanwhile. The answer is
a line of the portal room, and the call then says it aloud, or it is there to be read.

**Nobody but the caller notices anything without a press on the screen**, because a word can
be misheard and a voice can be anybody's. So code gives this pass less than a typed message
gets:

| it may | it may not, whatever was said |
|---|---|
| look, slowly too, and work on her own computer | touch what a room keeps, or a matter of another room |
| start work that reports to the portal room | send, react, play, post or act where anybody else would notice, now or later |
| commit a promise that is delivered in the portal room | change who somebody is, what is remembered or forgotten, a consent, or who is admitted |
| make a [draft](../web/cards.md#drafts) of words for another room, which its person approves by a press, on the call page too, and never by saying so | count spoken words as the asker's own in the draft's check: they are a reading of sound |

What it may not do she says, and that it can be asked in writing. The live pass promises
nothing itself: it says that she will see to it once the call request is recorded.

## Speaking without a guard before it

Everywhere else the guards read her words before anybody does. In a call the words are
heard as they are made, so protection moves to the two places where it can stand:

- **Before**: what the room may not show is never put into the live pass's context or its
  looks ([enforced at assembly](../cognition/boundaries.md)). No credential is ever there.
- **During**: the words of her speech are read by credential and doctrine leak protection as
  they arrive, and a hit stops the sound. So does speech whose words are late beyond a short
  bound, cannot be read or cannot be checked: sound that nobody can read is not played on.

A beginning may be heard before the stop, by the caller and by whoever is in earshot. That is
the accepted risk of a call. Where [content checks](../cognition/boundaries.md#egress) are
switched on there are no calls, because those promise that nothing unread is said.

A spoken line is a delivery in the portal room and nowhere else. An exact value, such as
an address, a link or a number to copy, is [written, not read
aloud](README.md#speaking).

**Being cut off is normal.** When the person speaks over her, the sound stops at once, and
what she had not yet said was not said.

## What stays

- **The words of both are recorded as lines of the portal room**, marked as said in a live call and with
  whether the camera was on meanwhile. Whoever reads a line later, Nora in either loop or a person, is told
  both in the same few words: without them, what she said of what she saw reads as made up. Where nothing is
  known of the camera, none of them says that it was off.
- **A line is recorded when it begins** and settled when it ends, however it ends, so one that a lost
  line or a crash cut off stands there as cut off. A line of hers holds what was played and
  no more. The talk does not wait for the record: a slow disk is never heard in her voice.
- What the person said is the model's reading of sound, so it may be wrong and is marked as
  a reading, as a voice note's words are.
- However the call ends, it leaves its [deed](../cognition/observation.md#deeds), which says that it was a call
  and whether the camera was on while somebody spoke, and one stimulus. The reflection loop learns from it
  as from any conversation, so what was said aloud is known in writing afterwards.
- **Sound and camera pictures are never kept**, by Nora or in a trace.
- A call whose lines cannot be recorded ends.

## What leaves the house

A live call sends the person's **voice**, and the **camera's pictures** while it is on, to
the speech model's provider, together with the live pass's context and what its looks find.
The voice channel's inbound sound stays on [local speech services](README.md#hearing). A
call is the exception to that, and this narrow:

- It covers only a call its person started, and the page says so before the first one.
- The camera is a press of its own and shows, all the while, what it sends.
- Other people may be in earshot or in the picture. They are the caller's to tell.
- [Who is in the picture](#who-is-in-the-picture) is worked out by Nora's own matcher. The
  provider gets the names as words of the live pass's context and as marks on the picture, which also
  say where each face is. References and what was measured of a face never leave.
- The provider's credential stays with the call host.

## When it fails

| | then |
|---|---|
| the model cannot be reached, or the line is lost | she says nothing more, the page says that the call ended, and the lines so far stay |
| a look fails | she says that she cannot get at it now |
| faces cannot be compared | the call goes on with plain pictures, and she says when asked that she cannot tell who is there |
| a call request fails | it ends as any [answer](../web/chat.md#while-she-works) that will not come |

The written conversation works throughout. A call is never the only way to reach her.

## Why this shape

- **A pass, not a loop.** A voice loop with its own memory, tools or character would be a
  second Nora that drifts from the first.
- **A model that hears and speaks**, not a transcript, a model and a voice in a row: talk
  needs an answer within about a second, and tone and hesitation are lost in text.
- **Looks by herself, call requests for the rest.** Quick answers keep the talk alive. The
  acts keep the one place that guards, records and settles them, at the price of a wait.
- **What others see is never the speech model's to decide.** It is the fastest of her
  models and not her most careful one.
- **A call host of its own**, as voice and every platform have one: a stream of sound stays
  out of the process that thinks, and the main process stays unreachable from the internet.

- **Faces are followed, bodies are not.** Finding bodies needs another model and more pictures a
  second, to help only while somebody has their back turned.
- **The picture is marked and not replaced by a description**, because people hold things up and ask
  what they are.

**The reading that would reopen this**: calls in which she says what no look supports, though
told to look first; in which call requests are so slow that people stop making them; in which a
name stays on somebody who took another's place; or in which people are often lost with their
back turned.
