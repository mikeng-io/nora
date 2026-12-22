---
class: design
subject: "the graph place: what Nora holds for one person, drawn as cloth and thread along time, and how one thing in it is told"
owns:
  - graph place: "the portal's picture of the rows and edges one person may see: what happened stitched on the ground, and what Nora made of it standing over it on threads"
  - graph moment: "the one moment the graph place shows, from the first day it holds to now; what came later is not drawn"
  - telling: "one matter shown row by row in the order it came about, from the words somebody said to what Nora will do next"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/claims.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/threads.md, rel: uses}
  - {to: docs/design/appearance/motion.md, rel: uses}
---

# Graph

Everything else in the portal shows one matter, one person or one day. The graph place shows
how they hang together: what was said, what Nora made of it, what she means to do, and what
rests on what. A person sees at a glance how much stands on how little, and can follow any
belief of hers down to somebody's words.

It is drawn by code from [the graph's rows and edges](../cognition/graph.md) and holds nothing
of its own. Every mark is a row and every line is an edge.

## What the picture says

It is a piece of cloth. The ground is what happened, and threads rise from it to what came of it.

| in the picture | is | told apart by |
|---|---|---|
| a stitch on the ground | an item: something said, sent, seen or looked up | its strip and colour, whose it is |
| a bead just above it | an aggregate: what code counted or put together | an open ring |
| a knot higher up | a claim: what Nora believes | how it is tied: whole when she is sure, with a hole when fairly sure, an open loop when she guesses |
| a button at the top | an intention: what she means to do | a ring around a dot |
| a thread between two of them | an edge: the higher rests on the lower | taut where she is sure, slack where she guesses |
| an arch coming down | what ended an intention, or when an open one is due | landed on the ground, or still in the air |

Where a row stands is never chance:

- **Along** the cloth is time. The present is nearest and the past recedes.
- **Up** is how far a row is from what was said: she can only stand on what is under it.
- **Across** is whose it is. Each person has a strip, the viewer's the nearest and Nora's the
  farthest, with one before hers for what came from outside; across one strip runs the hour of
  the day. What rests on several people stands over the middle of them.

**A belief is shown as it stands.** One she holds is worded in the present. One about something
that is over, as most [situations](../cognition/claims.md#situations) come to be, is worded as
what she held then, with when it ended. One that somebody other than its subject disputes is
worded as questioned, never as sure, and is tied and hung like a guess until she has weighed it.

Copper is only what has not landed yet. Shape, height and place carry every difference, so
colour is never needed to tell two things apart.

Entities are not in the picture: they have no moment. A person, a room, a place or a topic is
read from any row about it, and leads to everything that concerns it.

## Ways through it

- **From afar** the open matters are named, each over its own button: as many as there is room
  for, the soonest due first, while the moment shown is now. They are the same
  [threads](threads.md) as on the home page, by the same names.
- **Coming nearer** turns the cloth to face the reader, days become hours, and rows begin to
  say their own words.
- **Under a hand** a row lights all that led to it and all that came of it; the rest steps back.
- **Opened**, a row is read: its words, when it was, how she came to it and how sure she is. Its
  threads leave the picture and run to the words of what it rests on and what rests on it, and
  each of those opens in turn. A thread, person, room, place or document leads to its own page.
- **The moment** can be drawn back. What came later is undone, what was open then is open
  again, and the cloth can be watched being woven from its first day.
- **A telling** is the same picture with a camera and a voice: one matter, a row at a time, in
  the order it came about. The words stand still while the picture moves. The rows and their
  order are chosen by code, and the words are the rows' own, so nothing is told that is not
  held. It can be stopped, stepped and left at any point. What has no time did not come about,
  so it is read and not told.

Every row and every telling has an address, so a thread's page leads to how it came about.

## Who sees what

The graph place follows [who sees a thread](threads.md#who-sees-a-thread) for every row: its
rules decide which rows are there, and whose words. Four things follow for a picture:

- **An edge to a row the viewer may not see is not there.** No stub, count, gap or blurred
  mark says that there was one, and height, place and order are worked out from the visible
  rows alone. Where a row that is read rests on nothing visible, or nothing visible came of it,
  the place is silent, because it cannot tell nothing from nothing to be shown.
- **A belief its subject disputes, and one that is retired, never reach the page.** Disputing one
  under You takes it out of the picture at once; what had been said stays.
- **A row from a direct room is there for its holder without its words**, so that a belief can
  be seen to rest on something said in private.
- What Nora believes about someone's character is in that person's picture and in nobody else's.

## The read

The place reads one unit's rows newest first, in pages, each row with the edges that leave it.
How far back it goes, the rows of a page and the edges of a row are all bounded. It is a read
of Nora's API under the [member authority](../cognition/query-engine.md#authority), like every
other, and it writes nothing.

A picture is drawn once all of what was asked for has arrived, since half a graph would show
beliefs that rest on nothing. When Nora answers that part of it could not be read, the place
draws what came and says that some of it is missing.

## Without the picture

The same rows are a list that can be searched and narrowed to one kind, and a row opens there as
it does in the picture. Where nothing can be drawn, the list is the place. The keyboard walks the
picture along its threads, among what is there at the moment shown, and hears each row in words;
what is closed gives the keyboard back to where it was opened from. With reduced motion the picture is still,
the moment changes in one step, and a telling waits to be stepped.

If the rows cannot be read, the place says so and draws nothing.

## Why this shape

- **Time as the ground, not a cloud.** Rows pushed about by the forces between them look alike
  in every graph and lie somewhere else each time. A place that means something can be learned.
- **Cloth and thread, not nodes and links.** It is what the rest of the portal is made of, and
  it says the thing that matters most about a belief: what it hangs on, and how firmly.
- **Told by code.** A model asked to tell how something came about would tell a good story. The
  edges already are the story.
- **A picture beside the [world](world.md), not instead of it.** The world is a place people
  share and visit; this is one person's reading of what is held.
