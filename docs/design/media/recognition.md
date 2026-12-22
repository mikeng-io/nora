---
class: design
subject: recognition, naming the people and things a held picture shows from examples their owners confirmed
owns:
  - recognition: "comparing the faces and things in a held picture with confirmed references, off the ingest path and beside its reading"
  - reference: "the numbers made from one confirmed picture of a face or a thing, which later pictures are compared with"
  - sighting: "the claim that a held item shows one person or thing, cited to the item"
  - possible match: "a likeness too weak to be a sighting, held only as a question for the person it may show"
  - kept thing: "a pet, vehicle, bag or other object a member named as theirs, an entity of its unit"
area: media
links:
  - {to: docs/design/media/comprehension.md, rel: uses}
  - {to: docs/design/media/custody.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/claims.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/identity/direct-messages.md, rel: uses}
---

# Recognition

## The gap it closes

Friends go to dinner and nobody posts in the room. One of them puts up a story. The
[reading](comprehension.md) says *four people at a hotpot*; recognition says which of
them Nora knows. Everything after that, such as remembering who went, is the graph's
ordinary work.

A reading and a sighting answer different questions and never mix. A reading says what
the bytes show, names nobody and is the same in every room. A sighting depends on whose
references a unit holds, so it belongs to that unit.

## How a picture is recognised

| step | does |
|---|---|
| **find** | finds each face and each thing of a kind the unit keeps, in a picture or in frames sampled across a video |
| **crop** | cuts each one out, because a whole busy picture resembles nothing |
| **compare** | measures the crop against the references its unit holds |
| **decide** | code turns the likeness into one of three answers |

| answer | means | what follows |
|---|---|---|
| **sure** | clearly nearest to one person or thing | a sighting |
| **possible** | near one of them, not near enough to say | a [question](#asking) to that person, and nothing else |
| **unknown** | near nobody | only that someone unrecognised was there |

- Faces and things take the same steps and differ only in what finds them and what
  measures them. A thing is measured by the embedder that already makes pictures
  searchable.
- One person seen many times in a video is one sighting.
- It runs once when an item's bytes are held, beside the reading and off the ingest path.
  A story's bytes expire, so a picture not recognised before then never is.
- A new reference applies to what arrives next, and to a bounded number of recent items
  whose bytes are still held.
- *Nobody was found*, *somebody unknown was found* and *it could not look* are three
  different results. An outage is never an empty picture.

## Where references come from

**Only a member who agreed to be recognised is ever named**, by their own yes or by the
operator. Nobody else names another member, and Nora never names one from who else was there,
who posted or who was tagged. Those may order her questions; they never turn a possible match
into a sighting.

**Joining.** Nora asks each member once whether she may recognise them,
delivered as a [question](#asking) is. They send a few pictures of themselves or, if they opted
in to social reading, tap the ones that are them among their own posts that show a single
face. Nora does not work out for herself which face is theirs. Until they say yes they are
unknown. No answer is a no, and they can start later from the portal.

**Continuing.** Each yes to a question adds that picture as a reference, so a person who
began with a few gains more without a tagging session. References are bounded in number and
favour recent, clear and varied pictures.

- **She never learns from her own answer.** A sure match adds no reference; otherwise one
  mistake would teach the next.
- **No is remembered** for that face in that item, and removes a sighting that named them.
- A face offered as one person that is clearly another enrolled person is refused and left
  to the operator.
- **A thing** is named by the member whose it is, or the operator, by marking it in a
  picture. That makes it a [kept thing](#in-the-graph). Two objects of the same make can
  look identical; when a match fits more than one, it is a question.

## Asking

A question shows one picture and asks *is this you?*, or *is this yours?* of a kept thing. It
is a [deterministic notification](../cognition/acts.md), not a message Nora composes, and it
is answered with a tap.

- It goes only to the person it may be, or the thing's owner, about an item they may already
  see. Nobody else learns that a possible match exists, and no pass reads it.
- It is delivered in their [portal room](../identity/direct-messages.md#the-portal-room) while
  they are allowed `direct`, never to a chat account. Otherwise it waits in the
  [gallery](../web/gallery.md).
- A direct room belongs to the primary unit, so an affiliate unit's questions, joining
  included, are only ever in that unit's gallery.
- Questions are gathered and capped, so a full album is not a flood. One left unanswered
  lapses and is not repeated.

## In the graph

- A **sighting** is a [claim](../cognition/graph.md#five-kinds): inferred, citing the item
  and about the person or thing. It is a perception claim like a reading, never
  part of a profile, and needs no edge of its own. A yes makes it told by that person.
- A **kept thing** is an entity admitted with the claim its owner's naming supports. Whose
  it is comes from that naming, never from who holds it in a picture.
- Naming, a yes, a no and a removal are items of the person who did them.
- References are not graph rows. They are source evidence, like raw position fixes: no pass
  reads, renders or searches them.
- A sighting takes every limit of its item. One from a direct room follows that room's
  [rule](../cognition/boundaries.md#scope), and its picture asks nobody but the holder.
- The [reading join](comprehension.md#one-join-renders-it) puts the names a room may see
  beside the reading. A sighting is context for a pass and never wakes one.

**What a sighting does not say.** The picture may be old, and being in it is neither liking,
owning nor living there ([claims](../cognition/claims.md#support-and-precedence)). That
someone *was* at a place at a time needs other evidence, and that conclusion has location
exposure.

## Boundaries

- **No reference, no name.** Everyone without one is unknown, members included. An unknown
  face's numbers exist only while it is compared: they are never stored, and unknown faces
  are never matched with each other across pictures.
- **Removing is immediate and complete.** A person may remove one reference or all of them.
  The numbers are deleted then, not at a retention horizon. Each question and unconfirmed
  sighting keeps which reference it came nearest to, and goes with it. Removing all of them,
  or leaving the unit, hides every sighting of that person.
- References belong to one unit. A person in two is asked in each.
- **A likeness is never proof of identity.** It signs nobody in, grants nothing and settles
  no question of who is speaking: a picture can be held up to a camera.
- Crops are not kept. They are cut again from held bytes when shown.

## The matcher is replaceable

Find and compare for faces sit behind one port. The default runs on the deployment's own
hardware, so no face leaves it. Only the
[cloud deployment lane](../../adr/0046-nora-runs-in-two-deployment-lanes-local-and-serverless-aws.md)
may bind a managed face service instead, under these rules:

- people are told that before they are asked to enrol, and an existing member is asked again
  before their face is first sent;
- it receives crops, never the whole picture, a name or an identity id, and keeps nothing of
  an unknown face;
- references from two matchers are never compared. A change of matcher rebuilds them from
  confirmed pictures still held, and asks again for the rest.

Where *sure* and *possible* begin is set for each matcher on real pictures of the kind Nora
receives, including the small and turned faces it does badly on. A matcher is judged first
by how rarely it gives a wrong name, then by how many it finds.

## Why this shape

- **A miss is cheap and a wrong name is not.** A missed face leaves the reading as it was; a
  wrong one enters memory about a person. So there is a middle answer that asks, and doubt
  is silent.
- **Comparison, not training.** Adding a person or a cat is adding a reference. Nothing is
  retrained, and removal really removes.
- **Not a vision model asked "who is this?"** It would need everyone's face sent with every
  picture and could not say how sure it was.
- **People confirm themselves** because it is their face, and because no one else should have
  to keep a tagging job going.

**The reading that would reopen this**: on labelled real pictures, wrong names cannot be kept
rare without leaving most clear faces unknown. Then the matcher changes, not the rules.

## Where it lives in the code

`media/` owns finding, comparing, references and questions, beside reading. `memory/` admits
sightings and kept things as it admits any claim or entity.
