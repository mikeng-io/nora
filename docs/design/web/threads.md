---
class: design
subject: "a thread: one matter that is going on, read from what Nora holds, and what a person can do to it"
owns:
  - thread: "one matter that is going on, presented from an open intention or situation and the rows connected to it, which nothing writes"
  - stop: "a person's own act that ends an intention owed to them, effective when it is recorded"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/query-engine.md, rel: uses}
  - {to: docs/design/web/cards.md, rel: uses}
---

# Threads

A thread is one matter that is going on: a dinner without a place yet, a trip, a
thing Nora promised. It is a [presentation](../cognition/graph.md#presentations),
assembled when it is read. Nothing stores a thread, names one or decides that two
rows belong together beyond the edges they already have.

## What a thread is made of

**The anchor** is an open intention that serves no other, or an open
[situation](../cognition/claims.md#situations) no such intention rests on. The
thread is the anchor and what its edges reach, within the read's bounds. An open
intention that serves an ended one is no anchor: it is what comes next in that
settled thread.

| part | read from |
|---|---|
| **what it is** | the anchor's own sentence |
| **who is in it** | the people the anchor concerns or is owed to |
| **what it rests on** | the rows it rests on, draws on or cites: what was said, seen or counted, each with who and when |
| **what is open** | an unanswered [offer](cards.md#offers); whose answer it waits for. A wait that is not an offer is not shown as one |
| **what comes next** | the child intentions that serve it, and when the next delivery is due |
| **what happened** | closed children, with how they ended and what closed them, and the [deeds](../cognition/observation.md#deeds) of the passes that worked on it: each deed's sentence, outcome and time, never its handoff note or anything a model wrote |

- **Its address** is an opaque id holding its unit and its anchor. The id of any
  revision of the anchor reaches the thread at its current revision, so the address
  holds when the anchor is revised. An address that reaches no thread the viewer may
  see is [nothing found](../api/conventions.md#answers). When an anchor ends, its
  thread is settled and stays readable.
- A thread whose anchor's current revision the viewer may not see does not exist for
  them: an earlier revision is never shown as the current one.
- **Order.** Code computes it from the rows the viewer may see, at the time of the
  read; no model scores it. Each key only breaks ties of the one before:
  1. owed soonest: the earliest due time of a scheduled delivery or deadline among
     the thread's open intentions, past or future; a thread with neither follows
     every thread with one;
  2. waits on the viewer: first, a thread with an unanswered offer put to them or
     an open intention whose condition waits on something they do;
  3. the latest change: the newest time a row of the thread was asserted, newest first;
  4. the thread's address, so the order is total.
- A list of threads is paged by [cursor](../api/conventions.md#paging) in that order.
  A thread whose place moved between pages may be missed or seen twice, and the next
  read places it.
- A belief reads as a belief. A guess is marked as one, and each row shows its age
  and how many items have arrived since.

## Who sees a thread

**Disclosure comes first.** Everything about a thread is computed from the rows and
edges its viewer may see, and from nothing else: which row is the anchor, what
hangs from it, counts, whose answer is awaited, the order, and whether something
changed. Two people may therefore see one matter under different anchors, and a
private plan never removes or moves a shared one.

A row is shown to a person when one room they may view could be shown it by
itself, under [that room's rules](../cognition/boundaries.md#scope), or when it
comes only from their own direct room. This is the
[member authority](../cognition/query-engine.md#authority).

- The test is made for each row, not for the thread. A thread whose anchor the
  viewer may not see does not exist for them; a connected row they may not see is
  left out, and the thread does not say so: that more was said elsewhere is itself
  something said elsewhere.
- The words of a message are shown only in a thread seen by someone who may view
  the room it was said in, now. A direct room's words stay in it: a thread shows
  none, even to its holder ([boundaries](../cognition/boundaries.md#scope)).
- A fact, trait or guess about anyone but the viewer, alone or with them, is never
  part of a thread. Those are read under You by the people they are about.
- A source deleted by [retention](../cognition/storage.md#retention-and-forgetting)
  is left out like a row the viewer may not see: its tombstone no longer says where
  it was said, and the thread does not say that a source is gone.

## What a person can do

| act | who may | effect |
|---|---|---|
| **pick** | whoever the offer is put to | answers it ([cards](cards.md#offers)) |
| **stop** | the one person the intention is owed to | ends it: its deliveries are withdrawn and its watches end when the act is recorded, and the intention ends dropped with that act as its witness |
| **ask to change** | anyone allowed to speak in the matter's room | a message to Nora about this thread; she revises the intention, citing it |
| **dispute**, **forget** | as [claims](../cognition/claims.md#disputes-deletion-and-decay) rules | the claim is hidden or marked at once |

Stopping needs no judgement, so code does it: a person need not wait for a model
to be left alone. What is owed to several people is not one person's to end; they
ask to change it. Anything that needs meaning, such as *a bit later* or *only if
Theo comes*, is said to Nora. The portal shows it as asked, never as done, until
she has revised the intention.

## Why this shape

- **A view, not a project.** A stored thread would need someone to open, title and
  tidy it, and would disagree with what she holds.
- **Only existing edges.** Grouping by likeness would be a judgement made outside
  the two loops. When two threads are one matter, reflection connects them, and
  the view follows.

**The reading that would reopen this**: real threads that split one matter in
several, or join unrelated ones, because reflection leaves the edges out.
