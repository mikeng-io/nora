---
class: design
subject: "what the points of the graph are joined by: the kinds of links, what each says, who may make it and what it carries"
owns:
  - point: "anything the graph can join: a person, a group, a place, a thing, a matter, a happening, a talk, a belief, a want, a promise"
  - link: "an edge between two points that says how they belong together, on what it rests, since when and until when, and who may know it"
  - thing: "an entity that is no person, room or unit: a place, a game, a song, a page, a product, a project; code makes it where a source names it for certain, and Nora where people do"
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

- **A thing is a point from the first time a source names it for certain.** A game, a song, a page, an account or a saved
  place has a key of its own, so code makes the point and nobody has to think of it. What only people name, such as "that
  noodle place", Nora makes when she links to it.
- **A [happening](remembering.md#a-point-holds-a-list) is a point.** Code makes it where events bound it: an outing, a
  game night, a call. Where people only told of it, the [situation](claims.md#situations) that holds it is the
  point; when both exist, the one is part of the other.
- **What names another point is a link.** Where somebody was, whom a promise was made to, which game was played: a
  field or a word in a sentence can be read, but nothing can be reached through it.

## The kinds of links

The list is closed and reviewed, because code checks each one. What they join is open.

| link | from → to | says | made by |
|---|---|---|---|
| **took part** | a person → a happening, a talk | was there, played, wrote | code |
| **at** | a happening, a stay, a picture → a place | where it was | code; Nora where people told it |
| **part of** | anything → what it belongs to | the talk to the evening, the question to the matter, the evening to the Friday dinners | code by form; Nora by meaning |
| **came of** | anything → what it came from | it followed from that, and not only after it | Nora, as a guess with its reason |
| **about** | anything → any point | what it concerns: a person, a thing, a happening, a matter | code from what a row names; Nora by meaning |
| **owed by, owed to** | a [commitment](commitments.md) → a person, a group | who took it on, and for whom | whoever writes the promise |
| **serves** | an intention, a commitment → a want, or a larger intention | what it is for | Nora |
| **rests on** | an intention → a belief | why it makes sense | Nora |
| **draws on** | a belief, an intention → a belief, an intention | the premise it was built on | Nora |
| **cites** | anything Nora made → what happened | what shows it; the only support | whoever writes the row |
| **speaks against** | what happened → a belief | what does not fit it | Nora |
| **maybe the same** | a point → a point of its kind | perhaps one and the same, kept apart until it is settled | Nora, as a guess |
| **merged into, grades, closed by, watches, carries** | as [the graph](graph.md) says of the kind they belong to | how a row stands to another in its own life | code, and the judge for grades |

- **Before and after are no links.** Everything has its time, so a [walk](remembering.md#the-walk) can go from an evening to
  what came after it without one. *Came of* is what Nora adds when she sees that it was no accident.
- **There is no link "friends".** What people are to each other is [understood](relations.md), in words, from both sides,
  and changes.
- **A new meaning is a new reviewed kind of link**, never a new store, and never a word hidden in the text of another.

## Three that never stand in for each other

| | is evidence |
|---|---|
| **cites** | yes, the only evidence: it must lead to observed or computed rows |
| **draws on** | no: it says what a belief was built on, so that a change can follow it |
| **all others** | no: they say how things belong together, and help to find them |

When a row is revised, retired or spoken against, every claim that draws on it and every intention that rests on it is due for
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
- **The same link is there once.** Seen again, it is held better and not twice.

## Why this shape

- **Links only to people and rooms** make a star: everything is one step from everybody, and no matter leads to another.
- **One link "related to"** would join everything and say nothing; whoever reads could not tell the place from the reason.
- **Any word as a kind of link** would leave a thousand of them, no two alike, and no walk could follow one.

**The reading that would reopen this**: links of one kind are read in two meanings; Nora keeps writing in words what no kind
of link can say; or most links are never walked.
