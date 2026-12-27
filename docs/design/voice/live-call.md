---
class: design
subject: "the live call: one person talking with Nora aloud, in one open pass of the engagement loop"
owns:
  - live call: "a spoken conversation with Nora that one signed-in person starts from their portal and either side ends"
  - live pass: "the one engagement pass that lasts as long as a live call and speaks for itself"
  - speech model: "a model that hears sound and answers in sound by itself, with no text step between"
  - handing over: "giving what a live pass may not or cannot do itself to a called pass of the same room, whose written answer the call then speaks"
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

It is an experiment. It is off unless an installation turns it on, and then only for the
people it names. Nothing else depends on it.

## Parts

| part | does | never does |
|---|---|---|
| **the call page** | takes the microphone, and the camera when asked; plays her voice; shows what she is doing | hold a credential, or reach the speech model itself |
| **the call host** | on Nora's side: opens the live pass, carries sound both ways, runs its looks, records its lines, ends it | decide what she says |
| **the speech model** | hears, thinks, asks for a look, speaks | read the graph, or act, by itself |

The host speaks to the model through one port that knows a few events: somebody began or
stopped speaking, she was cut off, a look is wanted, sound and its words are here, the
line is lost. The page is told the same events. Another model takes the place of the first
behind that port.

## Whose call it is

- **Only the person starts one**, by a press beside the message box of their own
  [conversation](../web/chat.md) in the portal. Nora never calls anybody, and nothing
  listens before the press or after the end.
- **The call page is that conversation, spoken.** It covers the window while the call
  lasts, has no place in the navigation, and ends where it began, with the call's lines
  there to be read.
- It is held in the person's [portal room](../identity/direct-messages.md#the-portal-room),
  under that room's scope and seal. What may be said in it is what may be written there.
- One person has one call at a time. It does not take the room's turn slot, so a message
  typed meanwhile is answered as always.
- **A voice is never recognised as a person.** Whoever speaks near the microphone is
  heard. A line of the call is evidence that it was said in that person's call, and is not
  proof of who said it.
- **A quiet call ends by itself, soon.** Quiet is when neither speaks and she is looking
  nothing up, the camera on or off. The page says so shortly before, and a word keeps the
  call. A very long call ends too.

## What she knows

[Context assembly](../agent/assembly.md) builds the live pass's context once, when the call
starts, from an occasion of its own: the doctrine, the person, the room's recent
transcript, the clock and what is on her mind about them. It is the called pass's context
made shorter, never a prompt written beside it. What the call needs later, it
looks up; only [who is in the picture](#who-is-in-the-picture) is it told as it goes.

If that context cannot be built, there is no call.

### Who is in the picture

While the camera is on she knows whom she is looking at, without being asked. The call
host has [recognition](../media/recognition.md) compare the camera's pictures as they
come, one at a time and always the newest, and tells the live pass whenever who is there
has changed. The talk never waits for it.

- **It has a switch of its own**, off until the operator turns it on, and recognises only
  whom [consent](../media/consent.md) lets it. A no counts from the next picture on.
- **A name needs a *sure* answer that holds over several pictures**, because a name said
  aloud cannot be taken back. Everybody else is somebody she does not know, and nothing
  says why.
- *Nobody is there*, *somebody she does not know* and *she could not look* are three
  different things to be told. When the camera goes off, who was there is past.
- **Knowing is not announcing.** She speaks as anybody does who sees a friend come in, and
  reads out no list.
- **A face settles nothing.** It proves neither who speaks nor whose call it is. That
  somebody else is there may make her more careful in what she says, and never freer.
- **Nothing of it is learned or kept**: no reference, no sighting, and what was measured
  goes with the picture. A name she says stands in her line like any other word.

## What she can do

| | in the live pass |
|---|---|
| **look** tools that answer quickly | yes, by herself |
| every other tool, a slow look among them | no; [handed over](#handing-over) |
| propose or commit to the graph | no |

- **What she says about people, plans or the world comes from her context or from a
  look.** She looks before she speaks of it. A look that was cut short or could not be made
  is *unavailable*; only a finished look can say that there is *nothing*.
- While she looks, the page may show the words of that look and of what it found. They
  are the person's own question and rows the portal room may show them.

### Handing over

A request that needs thought, an act or a promise becomes a **called pass** of the same
room. It has the call's lines so far in its transcript, holds the called pass's tools, and
answers with `message_send` through the guards, like any answer.

- Its answer is a line of the portal room. The call then says it aloud. When the call has
  ended, the line is there to be read.
- The talk goes on meanwhile.
- **What other people would notice is a [draft](../web/cards.md#drafts)** that the person
  approves on the screen, because a word can be misheard and a voice can be anybody's.
- A promise is made only by the called pass, which can commit it. The live pass says that
  she will see to it, once it has been handed over.

## Speaking without a guard before it

Everywhere else the guards read her words before anybody does. In a call the words are
heard as they are made, so protection moves to the two places where it can stand:

- **Before**: what the room may not show is never put into the live pass's context or its
  looks ([enforced at assembly](../cognition/boundaries.md)). No credential is ever there.
- **During**: credential and doctrine leak protection read the words of her speech as they
  arrive, and stop the sound at a hit. A beginning may have been heard. This is accepted
  because the only listener is the person whose room it is.

A spoken line is a delivery in the portal room and nowhere else. An exact value, such as
an address, a link or a number to copy, is [written, not read
aloud](README.md#speaking).

**Being cut off is normal.** When the person speaks over her, the sound stops at once, and
what she had not yet said was not said.

## What stays

- **The words of both are recorded as lines of the portal room**, marked as spoken, each
  when it is finished. A line of hers holds what was played and no more.
- What the person said is the model's reading of sound, so it may be wrong and is marked as
  a reading, as a voice note's words are.
- When the call ends, it leaves its [deed](../cognition/observation.md#deeds) and one
  stimulus. The reflection loop learns from it as from any conversation, so what was said
  aloud is known in writing afterwards.
- **Sound and camera pictures are never kept**, by Nora or in a trace.
- A call whose lines cannot be recorded ends.

## What leaves the house

A live call sends the person's **voice**, and the **camera's pictures** while it is on, to
the speech model's provider, together with the live pass's context. Everywhere else inbound
sound stays on local speech services ([hearing](README.md#hearing)). The exception is this
narrow:

- It covers only a call its person started, and the page says so before the first one.
- The camera is a press of its own and shows, all the while, what it sends.
- Other people may be in earshot or in the picture. They are the caller's to tell.
- [Who is in the picture](#who-is-in-the-picture) is worked out by Nora's own matcher. The
  names reach the provider as words of the live pass's context. References and what was
  measured of a face never do.
- The provider's credential stays with the call host.

## When it fails

| | then |
|---|---|
| the model cannot be reached, or the line is lost | she says nothing more, the page says that the call ended, and the lines so far stay |
| a look fails | she says that she cannot get at it now |
| faces cannot be compared | the call goes on, and she says when asked that she cannot tell who is there |
| a handed-over request fails | it ends as any [answer](../web/chat.md#while-she-works) that will not come |

The written conversation works throughout. A call is never the only way to reach her.

## Why this shape

- **A pass, not a loop.** A voice loop with its own memory, tools or character would be a
  second Nora that drifts from the first.
- **A model that hears and speaks**, not a transcript, a model and a voice in a row: talk
  needs an answer within about a second, and tone and hesitation are lost in text.
- **Looks by herself, everything else handed over.** Quick answers keep the talk alive. The
  acts keep the one place that guards, records and settles them, at the price of a wait.
- **No answer chosen by the speech model about what others see.** It is the fastest of her
  models and not her most careful one.

**The reading that would reopen this**: calls in which she says what no look supports, though
told to look first; or in which handing over is so slow that people stop asking for it.
