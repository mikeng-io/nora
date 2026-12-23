---
class: guide
subject: how Nora works in plain words, from what happened to a reply, a promise and a lesson
owns: []
links:
  - {to: docs/design/cognition/loop.md, rel: derives}
  - {to: docs/design/cognition/learning.md, rel: derives}
  - {to: docs/design/cognition/emergence.md, rel: derives}
---

# How she works

Nora has one understanding of the world, the **Cognitive Graph**, and two loops
that work on it. The words are explained in [concepts](concepts.md); the
architecture is in the [design](../design/cognition/README.md).

```mermaid
flowchart LR
    accTitle: How Nora works
    accDescr: Chats feed what happened into the Cognitive Graph. The engagement loop reads the graph to reply, join in or follow up, and records what it did. The reflection loop works between conversations, revising beliefs and lessons, checking outcomes and scheduling follow-ups. It never speaks.

    Chats["Chats, voice and the portal"] -->|"what happened"| Graph[("Cognitive Graph")]
    Graph --> Engage["Engagement loop<br>in the room"]
    Engage -->|"speaks or stays quiet"| Chats
    Engage -->|"what she did and promised"| Graph
    Graph <--> Reflect["Reflection loop<br>between conversations"]
```

## The Cognitive Graph

The graph holds five kinds of thing, each with its own way of being shown true:

| kind | is | shown by |
|---|---|---|
| **what happened** | messages, reactions, links, results of her own acts | being recorded |
| **patterns** | counts and baselines over what happened | computing them again |
| **beliefs** | what she thinks is true | the evidence they point at, never certain |
| **promises** | what she has committed to | the event that closes them |
| **people, rooms and things** | what everything else is about | the installation's records, or the links that connect them |

Every entry says where it came from and which circle it belongs to. A correction
is a new version, never a silent overwrite, so it stays possible to see why she
believed something at the time.

## The engagement loop: Nora in a room

It runs in three situations:

- **Called.** Someone asks her something. A reply is owed.
- **Joining in.** A conversation she was not called into might want her. The
  room's policy decides whether she may consider it, and silence is the default.
- **Following up.** One of her promises is due, by time or because something she
  was watching happened. She reads the room again first, and may still decide
  that nothing needs saying.

Each turn starts fresh: she reads what the graph holds about this room, these
people and her open promises, and decides from there. When it ends, she notes
what is still open, so the next turn can pick it up. Everything she sends passes
the room's rules first.

## The reflection loop: Nora between conversations

The reflection loop never speaks. It:

- works out what recent events mean;
- revises beliefs about people and rooms, citing the evidence;
- reconsiders promises whose reasons have changed, and checks how closed ones
  turned out;
- turns outcomes and corrections into lessons;
- schedules what to look at next.

When it decides something should be said, it makes a promise. The engagement loop
delivers it later, in the room, after reading the situation again.

## How she learns

1. A promise closes with an **outcome**.
2. The reflection loop turns several outcomes, or one correction from a person,
   into a **lesson**.
3. A later decision that relies on the lesson says so.
4. What follows from that decision counts for or against the lesson. One that
   keeps being contradicted is revised or retired.

Replies, reactions and attention show how something was received, not whether it
was right, so she does not learn to chase them.

## Why there are no special features

Recommendations, follow-through and noticing that someone has gone quiet have no
code of their own. They come from the same loops working on the same graph. A room
keeps sharing links to the same few games; the pattern rises above the room's
usual level; she forms the belief that the room is into them, starts watching
their prices, and when one goes on sale, makes a promise to mention it. Whether
people take her up on it becomes an outcome, and the outcomes become a lesson.

Because the behaviour lives in what she believes and learns, not in code, it can
improve from evidence.
