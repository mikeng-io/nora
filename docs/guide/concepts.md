---
class: guide
subject: the words the guide uses, in plain terms, and the design term behind each
owns: []
links:
  - {to: docs/design/cognition/graph.md, rel: derives}
  - {to: docs/design/cognition/claims.md, rel: derives}
  - {to: docs/design/cognition/learning.md, rel: derives}
  - {to: docs/design/identity/README.md, rel: derives}
plain:
  intention: promise
  unit: circle
---

# Concepts

The words this guide uses, in plain terms. The code and the
[design](../design/cognition/README.md) use more precise names for the same
ideas; the table at the end maps one to the other.

## People and places

- **Person.** Someone Nora knows. One person can have accounts on several apps;
  Nora treats them as one person only when the installation says so or the
  person has proved both accounts are theirs, never by guessing.
- **Room.** A place where Nora talks: a group chat, a channel, a private
  conversation. A voice channel is another way into its room, not a separate one.
  Each room has its own rules for what she may hear and say and whether she may
  speak unasked.
- **Circle.** A set of rooms whose people may share what Nora knows, such as
  family or work. A circle is a hard wall: what she learns in one is never read
  in another. It is not a circle in a location-sharing app. Each Nora has a **home circle**, and your private conversations
  with her belong to it.

## What she knows

- **What happened.** Messages, reactions, links, shared locations and the results
  of her own actions. It is never rewritten, though old content can expire.
- **Pattern.** A count or baseline worked out from what happened, such as how
  active a room usually is. Code computes it, so it can always be checked by
  computing it again.
- **Belief.** Something Nora thinks is true about a person, a room or a thing. It
  points at the evidence it rests on. Beliefs about a person come in three kinds:
  - a **fact** still holds and needs no date to make sense, such as a name or a
    birthday;
  - a **trait** is a habit, interest or preference seen on separate occasions;
  - a **guess** is something seen once, or a reason why, with a prediction that
    could prove it wrong.
- **Profile.** What she believes about one person, room or circle, read together.
  Her own profile is how she has come across.
- **Dispute.** Anyone can challenge a belief they can see, which is not every belief
  ([trust and privacy](trust-and-privacy.md#what-she-believes-about-you)). A dispute from the
  person it is about hides it at once.

## What she does

- **Promise.** Something Nora has committed to, for herself or on someone's
  behalf. It names what would close it. It is either **one-off** (send the
  reminder) or **ongoing** (keep an eye on a price while the room cares).
- **Outcome.** How a one-off promise ended: **achieved**; **dropped**, when it was
  no longer wanted; **missed**, when time ran out; or **unknown**, when time ran
  out while a source it depended on was down.
- **Lesson.** Something she has learned about how to act in a circle, such as
  "reminders land better after lunch here". It comes from outcomes or from
  someone correcting her, and is itself judged by what follows from it.
- **Learned skill.** A way of doing a kind of task that has worked for a circle
  several times, which she can use again there.
- **Act.** Anything she does that changes something outside her own memory: a
  message, a reaction, a document, a song. It counts only once its result is
  recorded.
- **Silence.** Deciding not to act. It is a normal outcome, recorded like any
  other.

## How she thinks

- **Cognitive Graph.** The one place that holds all of the above, with the links
  between them.
- **Engagement loop.** Nora in a room. It is the only part of her that speaks.
- **Reflection loop.** Nora between conversations. It never speaks.
- **Turn.** One run of a loop. Every turn starts fresh from the graph; no chat
  session is carried over.
- **Personality.** Her voice and conduct, written by people as plain text. It
  outranks anything she learns.
- **Policy.** The installation's rules: who may talk to her, in which rooms, what
  each room may be told, and which circles exist.

## Public words and design words

| this guide | design and code |
|---|---|
| circle; home circle | unit; primary unit |
| what happened | item (observed) |
| pattern | aggregate (computed) |
| belief | claim (inferred) |
| promise; one-off, ongoing | intention (committed); achieve, maintain |
| outcome; missed | verdict; leaked |
| turn | pass |
| personality | doctrine |
| fact, trait, guess, lesson, learned skill, act, policy | the same words |
