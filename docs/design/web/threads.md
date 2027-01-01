---
class: design
subject: "a thread: one matter that is going on, read from what Nora holds, and what a person can do to it"
owns:
  - thread: "one matter between people that still wants something or is still to come, or one thing Nora owes or follows, presented from the rows connected to it, which nothing writes"
  - stop: "a person's own act that ends an intention owed to them, effective when it is recorded"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/agenda/README.md, rel: uses}
  - {to: docs/design/web/cards.md, rel: uses}
---

# Threads

A thread is one matter between people that still wants something or is still to come: a
dinner without a place yet, a release that waits for the client, a move. Or it is one
thing Nora owes or follows. What was merely seen or said, such as a share, a
recommendation, news or a mood, is never a thread: it stays in her memory and is found
on the person, the room and the graph. A thread is a [presentation](../cognition/graph.md#presentations),
assembled when it is read. Nothing stores a thread or decides that two
rows belong together beyond the edges they already have.

## What a thread is made of

**The anchor** is one row, and which kind it is says whose matter the thread is:

| whose | anchor |
|---|---|
| **ours**, the people's | an open [situation](../cognition/claims.md#situations) that is a plan, a question or ongoing and hangs under no other open one; or an open intention that holds an [event](../agenda/README.md#an-event) and rests on no such situation |
| **Nora's** | any other open intention that serves no open intention and rests on no such situation: what she promised, prepares or watches |

- An intention that rests on a matter of ours is that matter's **next step**, not a row
  beside it. It keeps an address of its own, because a person can stop only what they can
  find. So does a child that an ended parent leaves open until it is dropped
  ([loop](../cognition/loop.md#following-up-across-passes)).
- A situation that [hangs under another](../cognition/claims.md#one-matter-one-situation)
  is shown inside it: who is coming, what is still open. One step deep: what hangs under a
  row that itself hangs under another stands alone, so nothing is hidden in a ring. Of several
  parts of one sort the newest says how the matter stands; the others, and those that are over or
  quiet, are told as earlier ones.
- **What leaves the list** is a matter that has [ended](../cognition/claims.md#how-a-claim-ends) or is
  [quiet](../cognition/claims.md#how-a-claim-ends). Its address goes on to lead to it, and a new word
  takes a quiet one up again.
- A situation that was only noticed anchors nothing. What one without a sort is, its
  [sorts](../cognition/claims.md#situations) say.

The thread is the anchor and what its edges reach, within the read's bounds.

| part | read from |
|---|---|
| **what it is** | a situation's [title and summary](../cognition/claims.md#the-label), with the whole note one tap away. An anchor without a title is called by the first clause of its own sentence |
| **where it is** | the room the anchor came from, by name, and only for someone who may view that room now |
| **when and where it takes place** | the anchor's [event](../agenda/README.md#an-event) or that of its next step, with who asked for it; without one, a plan's own [day](../cognition/claims.md#situations) and [place](../cognition/claims.md#the-label), or the day it is due by, said as due or overdue, else the one day its open parts agree on, and else the span the situation is valid for. Parts settle a day and never an hour: an errand of that day has its own. A plan that says an hour gone by when it was told of, and no end, says only when it was noted, and takes the day of its step or its parts |
| **who is in it** | the people the anchor concerns, and who [owes it to whom](../cognition/claims.md#situations) |
| **its parts** | the open situations that hang under it, each by its name |
| **where it comes from** | the rows it rests on, draws on or cites, [as something to read](#where-it-comes-from) |
| **what is open** | an unanswered [offer](cards.md#offers); whose answer it waits for. A wait on the viewer that is not an offer orders the thread but is not shown here, because only an offer is answered by a pick; the rest is answered by telling Nora |
| **what comes next** | the intentions that rest on it or serve it and the anchor's own delivery, in the order they are due. What is overdue is still to be done, but its time is not shown as one to come |
| **who changed it** | the person who called the pass that wrote the anchor's current revision, where the revision cites that message; when is the revision's own time. Nobody is named otherwise, nor once the anchor has closed: a close records what closed it, not who asked. Where they asked is not told: a request made in a direct room is not among the rows it rests on |
| **what happened** | closed children, with how they ended, and what closed them where that link may be read; and the [deeds](../cognition/observation.md#deeds) of the passes that worked on it: each deed's sentence, outcome and time, never its handoff note or anything a model wrote. One in which she said nothing is told as that, at its time: that she looked at this again and said nothing. Why is never told, nor that something said elsewhere brought it about, and one that failed is never told as silence |

- **Its address** is an opaque id holding its unit and its anchor. A thread is
  listed under the id of its anchor's current revision; the id of an earlier
  revision still reaches it, so the address holds when the anchor is revised. The thread also
  gives its anchor's own id, which the graph opens to show how it came about. An
  address that reaches no thread the viewer may see is
  [nothing found](../api/conventions.md#answers).
- **Of one room.** The list may be asked for the threads whose anchor came from one shared room
  the viewer may view. For any other room, their own direct one included, it is nothing found.
- A thread whose anchor's current revision the viewer may not see does not exist for
  them: an earlier revision is never shown as the current one
  ([boundaries](../cognition/boundaries.md#scope)).
- **Settled.** When a row that is an anchor ends, an intention by its outcome or a
  situation by being closed, its thread is settled: it leaves the list and stays
  readable at its address. A row that was no anchor when it ended is no thread.
- **Order.** Code computes it from the rows the viewer may see, at the time of the
  read; no model scores it. Each key only breaks ties of the one before:
  1. owed soonest: the earliest, among the thread's open intentions, of a scheduled
     delivery's due time and a deadline that ends an intention's window (a deadline
     that only drops it owes nothing). A time already past counts, because a due
     intention is never left unresolved
     ([loop](../cognition/loop.md#following-up-across-passes)); a thread with
     neither follows every thread with one;
  2. waits on the viewer: first, a thread with an offer put to them that they have
     not answered, or an open intention whose done-when is [a named item of
     theirs](../cognition/graph.md#intentions) not yet answered by them;
  3. the latest change: the newest time a row of the thread was asserted, newest first;
  4. the thread's address, so the order is total.
- **What is coming.** The list may be asked for the open threads whose event lies in a span
  of time, in the order the events begin. From now on, that is what is coming; a plan is in it by
  its day or the day it is due by, and a thread that says no time is not. One matter is one event: its steps and its parts
  of the same day are told with it, under its name and with the people of all of them. A part on
  another day is told by itself, and so is one whose matter the reader may not see. The
  [map](map.md) and what is coming for a person or a room leave out what is only due by a day, for
  that takes place nowhere.
- A list of threads is paged by [cursor](../api/conventions.md#paging) in that order.
  The order is computed again for each page and nothing is held for the caller
  between pages, because [nothing stores a thread](#threads). So a thread whose
  place moved between pages may be missed or seen twice; the next read places it,
  and a partial walk never proves a thread absent.
- A belief reads as a belief. A guess is marked as one, and each row shows its age
  and how many items have arrived since.

## The list

The page opens with what Nora does next, across every thread, on one line: the first step large, with
its time, its words and whom it concerns, and the others after it. Below it the threads stand in two
parts under their own headings, **Ours** and **Nora's**, for they are two questions: what is going on
between us, and what she does for us.

Each thread is a row that says enough to be left unopened: what it is called, what holds now, whom it concerns,
when and where it takes place or else what is still open, which room it is from where there is more than one, when it
last changed and how much was said since. A time that has passed is never shown as one to come.

A long list is parted by when its threads last changed, after those that have a time to come, and what has been quiet
for long is set smaller. It can be read for one person. Parting and choosing are the page's own, over the order
[the read gives](#what-a-thread-is-made-of), and the address keeps who was chosen.

## Its own page

- **First what holds now**, under its name, with who, where and how old that is, and beside it what can be done: ask
  Nora, see [how it came about](graph.md#ways-through-it), see its place in the graph, and stop it.
- **Its course** is one length of thread from the first message to the next step: what people said in their own colours,
  what Nora noted, what was done, and in copper what is still to come. The knots stand at even steps under their days,
  for a matter is told in an evening and then rests for weeks. Each says what it is under a hand and leads to its row in the graph,
  and the same row further down the page answers.
- **Then its parts, what it comes from and what was done**, each once. A part of the page that would say nothing is not there.
- **Last what else goes on in the same room**, the newest first, for that is the next thing one looks for.

## Where it comes from

Evidence is read, not listed: whoever asks where Nora has this from sees what she saw. The same
drawing serves a thread, a belief under You and the graph.

- Something said is a small bubble: who, where with the platform's mark, when, and the words. What one
  person said in a row is one group.
- A picture or a film is its thumbnail with who sent it, a link its title and its site, a place or a trip
  a line with a pin, and what Nora counted or worked out one plain sentence with her mark.
- What a message was sent with stands beside its words: a picture as itself, a film as a still with its length.
  Opened, each is what the [gallery](gallery.md#what-it-shows) opens. The list of threads shows the newest one of a thread at most.
- The gallery alone says who may see a picture, and is asked again as its bytes are read. One that somebody may not see is not
  hinted at, here or in the graph, and one that is held no more leaves its words. This goes on while the gallery is switched off.
- The newest first, a few of them, and the rest one step deeper.
- What cannot be shown is left out: no id, no internal kind and no empty row.

## Who sees a thread

**Disclosure comes first.** Who changed it aside, everything about a thread is computed
from the rows and edges its viewer may see: which row is the anchor, what
hangs from it, counts, whose answer is awaited, the order, and whether something
changed. Two people may therefore see one matter under different anchors, and a
private plan never removes or moves a shared one, except that an anchor revised from
evidence a viewer may not see ends its thread for them, a request in a portal room
[aside](../cognition/boundaries.md#scope).

A row is shown to a person only when the
[member authority](../cognition/query-engine.md#authority) admits it; the query
engine owns that rule. A thread adds these:

- The test is made for each row, not for the thread. A thread whose anchor the
  viewer may not see does not exist for them; a connected row they may not see is
  left out, and the thread does not say so: that more was said elsewhere is itself
  something said elsewhere.
- The words of a message are shown only in a thread seen by someone who may view
  the room it was said in, now. A direct room's words stay in it: a thread shows
  none, even to its holder ([boundaries](../cognition/boundaries.md#scope)).
- **An event is shown with its thread**, to the same people. A place in it is told by the
  name it was given; which saved place it is, only to a viewer who may see that place
  now ([map](map.md#who-sees-whom)), and never of a place shown to them as a home. The answer does not say that there was more.
  A place that Nora [looked up](../location/README.md#place-resolution) has a small map there, which says that she found it
  and whose data that is. One that a map would know has a way to it on a map elsewhere, which is told its name only when pressed.
- Someone else's facts, traits and guesses, which the member authority refuses,
  are read under You by the people they are about.
- **An ended intention shows its account.** Its close keeps the stricter exposure
  and every room of the intention and of what closed it, so the ended row carries
  its own limits; the link to what closed it stays internal. Its account, its own
  sentence and event, who it concerned, how it ended and when, and never anything else a
  model wrote, is shown by those limits like any row: to people who may view its room, a
  direct room's to its holder alone, and none to an [MCP client](../api/clients.md#mcp).
  One internal while open or closed by something internal stays hidden, and one ended by words
  said in another room is shown only to who may view both. Nora's own delivery into its room closes it at its own
  exposure: that room heard nothing new. A person's stop is recorded at the intention's own
  limits, because it says no more than that this was stopped, so the thread can say it was.
- **The thread decides what a tombstone shows.** The engine answers a source deleted
  by [retention](../cognition/storage.md#retention-and-forgetting) to every
  authority; a thread leaves it out and counts nothing from it, like a row the
  viewer may not see, because its tombstone no longer says where it was said.

## What a person can do

| act | who may | effect |
|---|---|---|
| **pick** | whoever the offer is put to | answers it ([cards](cards.md#offers)) |
| **stop** | the one person the intention is owed to, or the person an [alert](../agenda/README.md#delivery-triggers) is about, whoever asked for it | ends it: its deliveries are withdrawn and its watches end when the act is recorded, and the intention ends dropped with that act as its witness |
| **ask to change** | anyone among the people of the matter's room who may speak in it | a message to Nora about this thread; she revises the intention, citing it, and it [stays in its room](../cognition/boundaries.md#scope) |
| **dispute**, **forget** | as [claims](../cognition/claims.md#disputes-deletion-and-decay) rules | the claim is hidden or marked at once |

Stopping needs no judgement, so code does it: a person need not wait for a model
to be left alone. What is owed to several people is not one person's to end, nor is
what Nora owes nobody in particular or a situation; they ask to change it. A thread says
whether its viewer may stop it, and a stop that applies nothing says why.

**A stop holds every step below the matter.** An ended parent
[takes its children with it](../cognition/loop.md#following-up-across-passes) to
reconsideration, and after a stop that reaches the steps of its steps too. Nothing is sent
for a held step and nothing it watches is polled, unless Nora, reconsidering it, keeps it for
a reason of its own; a kept step keeps what serves it. She is shown that a person stopped the parent.

**Over one and the same intention, a stop and a delivery never both win.** Both take one lock
of the unit's deliveries, and a revision of the intention does not escape it. A stop that is
first withholds what was about to be sent, even when Nora's runner had already taken it up;
she is told that it was stopped, and it counts as no failed send. A delivery that is first
goes out: the stop answers that it is being delivered, changes nothing, and may be asked
again. What that delivery fulfilled then ends as achieved, never as stopped. A step already on
its way in another room went first for that step alone: the stop still ends the matter, and
its answer does not tell of the other room.

**A stop from the portal sends no message.** Whoever else waited for the matter sees on its
thread that it was stopped. Stopping an alert ends that alert, not what else was asked for.

Anything that needs meaning, such as *a bit later* or *only if
Theo comes*, is said to Nora. The portal shows it as asked, never as done, until
she has revised the intention.

Stopping cannot be undone, so the page says what it does and asks once more.

## Why this shape

- **A view, not a project.** A stored thread would need someone to open, title and
  tidy it, and would disagree with what she holds.
- **Only existing edges.** Grouping by likeness would be a judgement made outside
  the two loops. When two threads are one matter, reflection connects them, and
  the view follows.

**The reading that would reopen this**: real threads that split one matter in
several, or join unrelated ones, because reflection leaves the edges out.
