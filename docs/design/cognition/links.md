---
class: design
subject: "what the points of the graph are joined by: the kinds of links, what each says, who may make it and what it carries"
owns:
  - point: "the word for a row where it is joined to others; anything the graph can join: a person, a group, a place, a thing, a matter, a happening, a talk, a belief, a want, a promise"
  - link: "the word for an edge where it is read: an edge between two points that says how they belong together, on what it rests, since when and until when, and who may know it"
  - thing: "an entity that is nobody and no room or unit: a place, a game, a song, a page, a product, a project; code makes it where a source names it for certain, and Nora where people do"
area: cognition
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/remembering.md, rel: uses}
  - {to: docs/design/cognition/write-engine.md, rel: uses}
---

# Points and links

A graph can only be walked where it is joined. This page says what can be a point, which links there are, and what each
says. The examples are invented.

```mermaid
flowchart LR
    accTitle: One evening and its links
    accDescr: The dinner in May has links to Ben and Ana who took part, to the noodle place where it was, and to the Friday dinners it is part of. The talk about the group photo came of it. Nora's promise to Ana serves her want that nobody is left out and is about the Friday dinners.

    Ben(("Ben")) -- took part --> D["dinner in May"]
    Ana(("Ana")) -- took part --> D
    D -- at --> P["noodle place"]
    D -- part of --> F["the Friday dinners"]
    T["who has the photo?"] -- came of --> D
    I["Nora: one evening<br>with everybody"] -- owed to --> Ana
    I -- about --> F
    I -- serves --> W["nobody left out"]
```

## What can be a point

Every [row](graph.md#five-kinds) is one, whatever it is about. Three things make the graph more than a list of what
people said:

- **A thing is a point from the first time a source names it for certain.** A game, a song, a page or a saved
  place has a key of its own, so code makes the point and nobody has to think of it. What only people name, such as "that
  noodle place", Nora makes when she links to it.
- **A [happening](remembering.md#a-point-holds-a-list) is a point, and no new kind of row.** Where events bound it, it is the
  [computed episode](observation.md#aggregates): an outing, a game night, a call. Where people only told of it, it is the
  [situation](claims.md#situations) that holds it; when both exist, the situation is about the episode.
- **Each of Nora's [first wants](cycle.md#where-her-wants-come-from) is a point in each unit.** Code makes it, as it does for a person or
  a room, and it points to the doctrine. It is no belief and rests on nothing, but it can be served, and a walk can start from it.
- **What names another point is a link.** Where somebody was, whom a promise was made to, which game was played: a
  field or a word in a sentence can be read, but nothing can be reached through it.

## Everything is joined in the same way

What people write is one source among many. A picture of a pizza joins the evening to the pizza as well as a sentence does, and what is in
Nora's own mind hangs in the same graph:

| comes from | becomes | is joined to | among friends | at work |
|---|---|---|---|---|
| **what is written or said**, in a chat or a call | a talk | who spoke, what it is about, the happening it belongs to | "who has the photo?" to the dinner | "where are the notes?" to the release |
| **a picture, a video, a story, a post** | an item, with what is seen in it | what and whom it shows, where and when it was taken, who shared it, what it is part of | Ana's story to the pizza, the grill and the dinner | a photo of the whiteboard to the plan drawn on it |
| **where people are** | a stay, an outing | who, the place, the happening | Ben and Ana to the grill | the team to the client's office |
| **what people do**: play, listen, react, answer a poll | a session, an item | who, the game or the song, what it answers | Carl to the game, and to who played with him | Mia's yes to the date |
| **what is made**: a document, a list, a page that was read | an item | who made it, what it is about, where it is used | the packing list to the trip | the draft to the release |
| **what Nora did** | a [deed](observation.md#deeds) | what it was for, for whom, what came of it | her suggestion to the grill | her reminder to the draft |
| **what somebody took on** | a [commitment](commitments.md) | who, for whom, what, which day, why | Ben to the table | Tom to the draft |
| **what is still open** | a [situation](claims.md#situations) that asks for something | what it hangs on, who could answer it | who has the photo | who reviews |
| **what Nora means to come back to** | an [intention](graph.md#intentions) with its moment | what was left open, and when to look again | asks about the photo on Sunday | looks on Friday whether the draft is there |
| **what Nora makes of it**: a belief, a guess, a want, an expectation, a lesson | a [claim](claims.md) | what it rests on, what it is about, what speaks against it | perhaps the soup was why | perhaps nobody asked Tom |

- **What a picture shows is joined to it by [reflection](reflection.md)**, from what the [reading](../media/comprehension.md) says. The reading
  itself names nobody and is the same in every room; the link belongs to that picture in that room and is known where the picture is.
- **Whom a picture shows is only for [recognition](../media/recognition.md) to say.** A place seen in a picture tells where somebody was, and is
  known only where [that may be](../principles.md).
- **A thing gets a point from a picture when it is particular or comes again**: this grill, the third pizza. A table or a street stays in the
  words of the reading, where a search finds it.
- **Seen once is seen once.** That a pizza is in Ana's picture does not say that Ana likes pizza. Three pizzas on three evenings may.
- **No source is joined less than another because it has no words.** One that brings points and no links is not finished.

## The kinds of links

The list is closed and reviewed, because code checks each one. What they join is open.

| link | from → to | says | made by |
|---|---|---|---|
| **took part** | a person → a happening, a talk | was there, played, wrote | code |
| **at** | a happening, a stay, a picture → a place | where it was | code; Nora where people told it |
| **part of** | a talk, a picture, a happening → the larger one it lies in | the talk to the evening, the evening to the Friday dinners | code by form; Nora by meaning, each its own |
| **came of** | anything → what it came from | it followed from that, and not only after it | Nora, citing what shows it, with how sure she is |
| **about** | anything → any point | what it concerns: a person, a thing, a happening, a matter | code from what a row names; Nora by meaning |
| **shows** | a picture, a video, a story, a post → a thing, a place, a happening; never a person | what can be seen in it, which is not what it is about | Nora, with how sure she is |
| **owed by, owed to** | a [commitment](commitments.md) → a person, a group | who took it on, and for whom | whoever writes the promise |
| **asked by, asked of** | a [request](commitments.md#asked-taken-on-decided) → a person, a group | who asked, and whose answer is waited for | whoever writes the request |
| **serves** | an intention, a commitment → a want, or a larger intention | what it is for | Nora |
| **rests on** | an intention → a belief | why it makes sense | Nora |
| **draws on** | a belief, an intention → a belief, an intention | the premise it was built on; a question of a matter [hangs on it](claims.md#one-matter-one-situation) this way | Nora |
| **cites** | anything made → what happened | what shows it, or speaks against it, and which of the two; the only evidence | whoever writes the row |
| **merged into, grades, closed by, watches, carries** | as [the graph](graph.md) says of the kind they belong to | how a row stands to another in its own life | code, and the judge for grades |

- **Before and after are no links.** Everything has its time, so a [walk](remembering.md#the-walk) can go from an evening to
  what came after it without one. *Came of* is what Nora adds when she sees that it was no accident.
- **"Maybe the same" is a belief about both and no link**: it can be wrong, and what happens settles it. So is anything else that
  says what will be seen next.
- **There is no link "friends".** What people are to each other is [understood](relations.md), in words, from both sides,
  and changes.
- **A new meaning is a new reviewed kind of link**, never a new store, and never a word hidden in the text of another.

## Three that never stand in for each other

| | is evidence |
|---|---|
| **cites** | yes, the only evidence: it must lead to observed or computed rows |
| **draws on** | no: it says what a belief was built on, so that a change can follow it |
| **all others** | no: they say how things belong together, and help to find them |

When a row is revised, retired or contradicted, every claim that draws on it and every intention that rests on it is due for
reconsideration.

## What a link carries

| | why |
|---|---|
| **how it is known**: observed, computed, inferred or committed, by the [rule for every row](graph.md#basis) | a link Nora guessed is never read as one that was seen |
| **its own sources** | the two ends may be known to everybody while what joins them was said in private |
| **since when and until when** | Ben worked there until June; the link is over and not wrong |
| **a reason**, where Nora judged it | so that she can see later why she thought so |

- **A link is shown only to whoever may know the link and both its ends.**
- **Nora can end what she joined**, and says why. What code joined is put right where it was read, and joined afresh.
- **The same link of one maker is there once.** What code joined and what Nora joined stand beside each other, so rebuilding the one
  never touches the other.
- **What is said in links is read from them.** Who owes a matter and to whom is the link; the [label](claims.md#the-label) shows it.

## What is still said in words

**What the points and links already say is never written again as a note.** That Ana and Ben ate at the grill on Friday is a happening
with its links; a sentence about it adds nothing, gets old, and hides that nothing was understood. Words are for what no link can
say, and they stand on a point as one short sentence:

| in links alone | in a few words, and linked |
|---|---|
| who was where, when, with whom | what somebody is like, or cannot stand |
| what a talk is about, what a picture shows | why something may be so, as a [guess](claims.md#parts-of-a-profile) |
| what is part of what, what came of what | what Nora wants, and what she means to do |
| who took something on or asked for it, for whom or of whom, and by when | what was taken on, asked or decided, and why |
| what a thought is about, and what it rests on | what a [lesson](learning.md) says |

- **A sentence with no link is not finished**, and one that only repeats its links is not written.
- **When links come to say what it says, it is retired**, like any row that is over: its earlier versions and what it rested on stay.

## Why this shape

- **Links only to people and rooms** make a star: everything is one step from everybody, and no matter leads to another.
- **One link "related to"** would join everything and say nothing; whoever reads could not tell the place from the reason.
- **Any word as a kind of link** would leave a thousand of them, no two alike, and no walk could follow one.

**The reading that would reopen this**: links of one kind are read in two meanings; Nora keeps writing in words what no kind
of link can say; or most links are never walked.
