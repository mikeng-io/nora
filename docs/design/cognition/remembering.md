---
class: design
subject: "how Nora gets from what is going on now, and from what she wants and has promised, to what is related: happenings laid side by side, where ways meet and where one is missing"
owns:
  - happening: "something that took place or goes on, read as one point of the graph with its parts: who, where, when, what it was about, what was said and done, and what came before and after"
  - side by side: "happenings that share something, laid next to each other part by part, so that what is the same and what differs can be seen"
  - meeting point: "what several ways lead to, from what is going on, from what was, and from what Nora wants, has promised or expects; the more separate they are, and the less everything else leads there, the more it says"
  - direct, indirect, related: "how something belongs to what is going on: it is named by it, several hints together point to it, or it is linked to what was found in one of these ways"
  - nearness: "how strongly the graph joins a point to where a walk started, worked out by code from the ways between them; it says what is looked at first and never that it matters"
  - missing link: "two that are each joined to a third and were never seen joined to each other; a question, and never a finding about them"
area: cognition
links:
  - {to: docs/design/cognition/cycle.md, rel: uses}
  - {to: docs/design/cognition/story.md, rel: uses}
  - {to: docs/design/cognition/reflection.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
---

# Remembering

A list answers what somebody asks. It cannot say what nobody thought of asking. This page says how Nora gets
from what is going on now to what is related: **the points of the graph hold lists, and she reads what lies
between them**. She walks from two sides at once, from the world and from her own mind. What happened says what is
there; what she wants, has promised and expects says why it matters. The examples are invented.

```mermaid
flowchart LR
    accTitle: The walk from two sides
    accDescr: From the world, tonight leads to two earlier dinners, one of Ben and Ana and one of Ben and Carl, and after both somebody asked for the group photo. From Nora's mind come a want, nobody left out, a promise to Ana to bring everybody together, and an expectation, that the photo will be missing. Where the two sides meet she decides, and what comes of it returns to both.

    subgraph World["what is going on, and what was"]
        Now["Tonight<br>Ben: dinner?"] --> D1["Dinner in May<br>Ben, Ana<br>noodle place"]
        Now --> D2["Dinner in June<br>Ben, Carl<br>the grill"]
        D1 & D2 -- "after it" --> Photo(["who has<br>the photo?"])
        D1 -. "Ana and Carl:<br>never together" .- D2
    end
    subgraph Mind["what is in her mind"]
        Want["wants<br>nobody left out"]
        Promise["promised Ana<br>one evening with everybody"]
        Expects["expects<br>the photo will be missing"]
    end
    D1 & D2 --> Meet{{"the sides meet"}}
    Photo --> Meet
    Want & Promise & Expects --> Meet
    Meet --> Decide["asks Ben for a place<br>that suits all of them"]
    Decide -. "what comes of it" .-> Now
    Decide -. "kept, or still open" .-> Promise
```

## A point holds a list

A **happening** is one point with its parts, and not one line for each thing that was recorded of it.

| it answers | among friends | at work |
|---|---|---|
| **who**, and who else is usually there | Ben, Ana | Tom, the client |
| **what**, and what about | dinner, and Ana's new job | a review, and the first draft |
| **when**, how often, and what was before and after it | a Friday in May, the third this spring; before it Ben asked who was free | the week before the release; the draft came a day late |
| **where** | the noodle place | a call |
| **how** it went | late, loud, Ana could not eat the soup | short, the client asked for examples |
| **why** it took place, and why like this | Ben wanted to hear about the job; perhaps not all of them because of the soup | the client wants no surprises |
| **result**: what came of it, against what was meant | a good evening, and "who has the photo?" | the date holds; "where are the notes?" |
| **still open** | who has the photo | who writes the examples |
| **[commitments](commitments.md)** made, kept or touched in it | Ben pays next time; Nora finds an evening for everybody | Tom sends it by Friday; Nora reminds him |
| **Nora's own part**, and how it landed | she suggested the place, and they liked it | her reminder came too late |

- **Code fills in who, what, when and where, and as much of how as was recorded.** Why, the result and what is still open are Nora's to
  find, in [reflection](reflection.md#think), and are marked as hers.
- **Any kind of thing that goes on is one**: a dinner, a trip, a game night, a release, a repair, a talk.
- **Each part is a point too**, joined by a [link](links.md): the noodle place has other evenings, the draft other readers.
- **Code makes the point where events bound it**, and rebuilds it from them; what people only told of is a
  [situation](claims.md#situations) ([links](links.md#what-can-be-a-point)). Its parts are read through its links. What keeps
  coming back gets a [name](reflection.md#organising-what-she-holds), and each time is part of it.
- **A part nobody recorded says so.** Who shares no place may have been there.

## Side by side

Happenings that share something are laid next to each other, part by part:

| | dinner in May | dinner in June | |
|---|---|---|---|
| **who** | Ben, Ana | Ben, Carl | Ben both times, the other changed |
| **where** | noodle place | the grill | differs |
| **when** | Friday | Friday | the same |
| **after it** | who has the photo? | who has the photo? | the same |

Five things can be seen only in this way:

| she sees | it says | among friends | at work |
|---|---|---|---|
| **what is the same** | what to count on | Fridays, with Ben | Tom writes the draft |
| **where ways meet** | what may come again | each time the photo is asked for afterwards | each time the notes are asked for |
| **what differs** | a question: why? | why two places and not one? | why a call with one, and a document with the other? |
| **what is shared without being together** | a bridge | Ana and Carl never met at a table, and both post a pizza when they are out with Ben | the client and the designer never spoke, and both ask for the same example |
| **what is missing** | a question: why never? | Ana and Carl were never at one table | the client and the designer were never in one review |

**Code lays them out; what it means is Nora's to find.** Why there were two dinners could be many things: Ana and Carl
hardly know each other, the days did not suit both, Ana does not eat meat, Ben likes to see people one by one,
or there is something between them. She holds the ones that fit as [guesses](claims.md#parts-of-a-profile), and looks
for [what would tell them apart](story.md#what-the-graph-adds): were both ever asked for the same evening?

**A bridge and a missing link belong together.** Ana and Carl are joined to Ben and to the pizza, and not to each other. The more they
share, the more the missing link says, and what they share is where something could begin: a pizza with all of them. Nobody wrote that. It
stands in two pictures, two evenings and a want of Nora's.

## Direct, indirect, related

Whoever wants to know whom a record is about asks three things: is somebody named in it, do several small hints together point
to one person, and what else hangs on that person. What belongs to the present is told in the same way:

| it is | when | among friends | at work | brought by |
|---|---|---|---|---|
| **direct** | something here names it: the same person, place, thing, matter or day | her promise to Ana, and Ana is coming | the reminder for today | code, always |
| **indirect** | nothing names it, and several hints together point to it | a Friday, Ben, four people, a table booked: an evening like the last two | the draft is out, the client is quiet, it is the last week: a release like the one before | code, where the hints meet |
| **related** | it is linked to what was found directly or indirectly | after those evenings the photo was missing | after those releases the notes were asked for | code for the first steps, then Nora |

- **None of this is a mechanism of its own; it is what a graph is.** Direct is one link away, indirect is where
  several links meet, related lies further along them.
- **One hint alone says next to nothing.** It is Friday every week. The fewer other things the same hints fit
  together, the more they say.
- **Indirect is a likeness and never a certainty**, and it is shown with its hints, so that Nora can see that one of them is wrong.
- **Related is only as good as the way that led there**, and the way is shown. Each further step says less.
- **It holds for her mind as for the world**: a promise can name tonight, fit it without naming it, or be linked to somebody who is there.
- **It works against people as well.** Hints that together tell what a room may not know are as closed to it as the thing itself
  ([boundaries](boundaries.md)).

## From her own mind

What only happened matters to nobody yet. So the walk starts from what is **in her mind** as well, and what she
is looking for is where the two sides meet:

| from her mind | asks of what is there | among friends | at work |
|---|---|---|---|
| a **want** | what here touches it? | nobody left out: Ana and Carl were never both there | no surprise on the last day: the review has no name |
| a **[commitment](commitments.md) of hers** | is this its moment? is it kept, or overtaken? | she told Ana she would bring everybody together, and Ben asks who comes tonight | she told Tom she would remind him, and the draft is due |
| a **commitment between others** | does this bear on it? | Ben owes the next dinner | the client owes an answer |
| what somebody **else wants** | could something here help? | Carl wants to try the new grill | Mia wants fewer meetings |
| what she **expects** | is it about to happen, or not happening? | the photo will be missing | the notes will be asked for |
| what she **tried before** | how did it land? | Ben liked being asked first | Tom wants to hear it before the meeting |

- **No promise of hers waits for a lucky walk.** Every open one that is direct is brought by code. The walk adds those
  that are indirect or related.
- **Her own wants are always there**; what others want comes when it is near.
- **Where nothing from her mind is met**, what was found is only known. She need do nothing with it.
- **Where a want is met and nothing is promised**, that is where an [initiative](cycle.md#initiative) begins: what
  could I do here?
- **What she decides is joined to what led to it**: the want it is for, the happenings and beliefs it rests on, and
  whom it was promised. That is how it comes back: from any of these the next walk reaches it.
- **How it ends goes back the same way**: kept, given up, or welcome or not, it stands with the want, the promise and
  the people, so that the next time begins with it.

## The walk

| step | who | does |
|---|---|---|
| **start** | code | from everything in the [story](story.md) at once: who, where, what about, what day it is, what is planned; and from what is in her mind |
| **take what is direct** | code | what the present names |
| **find what is indirect** | code | the happenings that several hints lead to; what is alike in meaning is one hint among them |
| **go on to what is related** | code | along links in either direction, and in time as well: what came before, what came after |
| **lay side by side** | code | the happenings it reached that share something |
| **show** | code | a small piece of the graph: the happenings, what is the same, what differs, where ways meet, what is missing, and which want, promise or expectation it touches, each with the way that led there |
| **go on** | Nora | from any point of it, in any direction, or from a want: what else is there that could serve it? |

- **What counts most is where ways meet**: several weak ways to one point say more than a single strong one.
- **It is held against every day.** What everything leads to, such as a greeting or the person who writes most, is no
  meeting point.
- **Code shows that they meet, and never that it matters.** A want is no link by itself: that this touches it is Nora's
  to see, and once she has seen it she writes the link.
- **The way is shown with what it leads to.** "Photo" alone is a word; "asked for after both dinners" is a reason.
- **What only its meaning brought is marked as such**, because likeness is no link.
- **A walk that finds nothing says so**, and so does one that stopped at its bound.

## How near something is

Everything is joined to everything in the end: the dinner to Ana, Ana to her birthday, the birthday to a hundred other
things. Three decide what comes of that, each about something else:

| who | decides | by |
|---|---|---|
| **[Clearance](../system/read-path.md)** | what is there at all for this place | the principles, before the first step |
| **code** | what is **near**, and so what is shown first | the form of the ways, by one rule for everything |
| **Nora** | what **matters**, and whether to go further | the story and what she wants |

**Nearness is not the number of steps.** Two steps through the dinner say more than two steps through Ana, who is joined to
everything:

| | nearer | farther | among friends | at work |
|---|---|---|---|---|
| **how busy a point on the way is** | few links | many links | through "the Friday dinners" to the photo; through Ana to anything at all | through the release to the notes; through the project lead to anything at all |
| **how many ways lead there**, from separate starts | several | one | the photo, by two dinners | the notes, by two releases |
| **what kind of link it is** | says something particular: part of, came of, owed to, serves | says little: about a person, took part | her promise to Ana | the reminder for Tom |
| **how sure the link is** | seen, or worked out | guessed | was at the dinner; perhaps the same dinner | the same |
| **how many steps** | few | many | | |

- **Each step uses up some of the nearness, and a busy point shares it out among all its links.** So a walk fades by itself where it says
  nothing any more. It ends when nothing near enough is left or at its bound, never at a fixed number of steps or days.
- **What is long ago is not far because of that.** Of two that are equally near, the later comes first.
- **Other matters are there and stay far, until something joins them.** Ana's birthday is far from tonight's dinner. When it is
  tomorrow, the day joins them; when Nora promised a cake, the promise does.
- **A want moves no distance.** It is one more place to start from, so what lies between it and tonight is near to both.
- **Nora sees how near and by which way, and is not bound by it.** She may take up the last one shown, or walk on from any point,
  and then that point is the start.
- **It is worked out in what this place may know, and in nothing else**: how busy a point is, how many ways lead there and what is
  missing. So no nearness and no gap tells of something that is kept back.
- **The rule is one for every kind of point and every caller**, is set by measuring on past moments, and is not changed for one of them.
  Nora does not set it: what she liked to find would come nearer each time, and she would see less and less of the rest.

## What comes back

A walk brings back **one small piece of the graph**, in the same form for whoever asked. It is no list of hits, and no text that code
wrote about them:

| part | holds | among friends |
|---|---|---|
| **where it started** | the points of the present, and of her mind | the next dinner; Ben; "nobody left out" |
| **what is hers** | promises, wants, what she meant to come back to, what she expects and guesses, each with what it touches here | promised Ana an evening with everybody |
| **what is open** | requests, commitments of others, open matters, with who, by when and what is at stake | Ben books by Thursday; which place? |
| **what is known** | the facts and [traits](claims.md#parts-of-a-profile) of whom and what it is about, as far as they bear on it; [what is between them](relations.md); the [lessons](learning.md) for something like this | Carl eats no meat; Ben and Carl are old friends; Ben says yes when asked early |
| **what is alike** | the happenings side by side, by their parts | two dinners |
| **what stands out** | the same, what differs, where ways meet, a bridge, a missing link | the photo after both; Ana and Carl never together, a pizza with each |
| **the ways** | from start to end, by the kinds of their links | next dinner, part of the Friday dinners, last dinner, what came of it |
| **the edge of it** | what was near and left out, where it stopped, what could not be read | twelve more by way of Ben |

- **Hers and what is open come first and are never left out for want of room.** What is only alike gives way before them.
- **Each point says what it is in one line and has a handle**, so that whoever reads can open it or walk on from it. The whole of it
  comes only when it is opened.
- **One answer, and each reader shows of it what it needs**, by the [one renderer of each kind](context.md#presentation-blocks):

| reader | is shown | goes on |
|---|---|---|
| **reflection** | all of it, for one gathering | as far as something new connects |
| **a reply** | hers, what is open, what is known, what stands out | once or twice, while the answer can wait |
| **a call** | what is hers and open, in a few lines | hardly ever |
| **a page for people** | the points and ways, as a picture or a list | by a tap |

- **It is told in the order of a thought**: where am I, what do I owe, what is open, whom and what do I know here, when was it like this, what is strange about it. A
  row of a table for what is alike, a short line for each way, and never a list of links.

## Where the ways come from

A walk goes no further than the links. Where every link ends at a person or a room, the graph is a star: everything is
close to everybody, and nothing leads from one matter to the next. So the links that count are those between
happenings, things, places and matters. [Reflection](reflection.md) makes them, in two ways:

| | what she does | among friends | at work |
|---|---|---|---|
| **joins a talk to what it is about** | to [any point](links.md#what-can-be-a-point), and not only to who spoke | the talk about the photo to the dinner | the question about the notes to the release |
| **looks back** | when something comes again, she asks what came before it each time, and gives that a name | after our dinners the photo is missing | after our releases the notes are missing |

What she learned in this way is there at the start of the next one, before anybody has to ask.

## Rules

- **A difference and a missing link are questions, never findings.** That two were never seen together does not say that
  they do not get on. What nobody recorded is [unknown](cycle.md#rules).
- **It may guide what she does and is hardly ever said.** She asks Ben which place would suit everybody. She does not
  say that Ana and Carl avoid each other.
- **What [this room may not know](boundaries.md) is taken out before the walk**, the ways through it too. A link carries
  the sources it was made from. Whoever may not know that two have met sees them as never seen together, and that is
  one more reason why a gap is only a question.
- **Any kind of thing can be the start, the way or the end.** Which parts matter is never listed.
- **A conclusion of hers may lead the way and is no support**: two ways that rest on one event are one way.

## Why this shape

- **A list for each start** ends each way alone, and what two of them share is never seen.
- **Remembering first and wanting afterwards** would search without knowing what for, and what did not look important
  would be gone before a want could ask for it.
- **A graph of single lines** shows that Ben is joined to two evenings and not in what they differ.
- **One score for everything** lets what is always there cover what is there only after dinners.
- **A pattern found by code and handed over as true** would be a conclusion nobody made.

**The reading that would reopen this**: what Nora takes up lies again and again far down in what she was shown; with the links made, separate lists bring what was needed as often; the
happenings laid side by side make Nora see causes that are not there; starting from her wants makes her find only what
suits them; or what she needed lies again and again
where no way leads.
