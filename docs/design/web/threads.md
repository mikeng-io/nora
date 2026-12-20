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
thread is the anchor and what its edges reach, within the read's bounds.

| part | read from |
|---|---|
| **what it is** | the anchor's own sentence |
| **who is in it** | the people the anchor concerns or is owed to |
| **what it rests on** | the rows it rests on, draws on or cites: what was said, seen or counted, each with who and when |
| **what is open** | an unanswered [offer](cards.md#offers); whose answer it waits for |
| **what comes next** | the child intentions that serve it, and when the next delivery is due |
| **what happened** | closed children, with how they ended and what closed them, and the [deeds](../cognition/observation.md#deeds) of the passes that worked on it, never their handoff notes |

- A thread keeps its address when its anchor is revised; it follows the revision
  chain. When an anchor ends, its thread is settled and stays readable.
- It is ordered by what is owed soonest, then by what waits on the viewer, then by
  the latest change. Code computes the order; no model scores it.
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
comes from their own direct room. This is the
[member authority](../cognition/query-engine.md#authority).

- The test is made for each row, not for the thread. A thread whose anchor the
  viewer may not see does not exist for them; a connected row they may not see is
  left out, and the thread does not say so: that more was said elsewhere is itself
  something said elsewhere.
- The words of a message are shown only in a thread seen by someone who may view
  the room it was said in, now.
- A guess or trait about someone else is never part of a thread. Those are read
  by that person alone, under You.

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
