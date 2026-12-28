---
class: design
subject: recognition, naming the people and things a held picture shows, learned from pictures Nora already holds
owns:
  - recognition: "comparing the faces and things in a picture with learned references: a held one off the ingest path and beside its reading, a live call's camera as it comes"
  - reference: "the numbers made from one picture of a face or a thing Nora has learned, which later pictures are compared with"
  - sighting: "the claim that a held item shows one person or thing, cited to the item"
  - possible match: "a likeness too weak to be a sighting, worked out when a person opens a picture, shown to them alone and never stored"
  - kept thing: "a pet, vehicle, bag or other object that keeps appearing in a member's pictures, an entity of its unit"
area: media
links:
  - {to: docs/design/media/consent.md, rel: uses}
  - {to: docs/design/media/comprehension.md, rel: uses}
  - {to: docs/design/media/custody.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/claims.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/identity/linking.md, rel: uses}
  - {to: docs/design/identity/identity.md, rel: uses}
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
| **find** | finds each face, and each animal, vehicle, bag or other belonging, in a picture or in frames sampled across a video |
| **crop** | cuts each one out, because a whole busy picture resembles nothing |
| **compare** | measures the crop against the references its unit holds |
| **decide** | code turns the likeness into one of three answers |

| answer | means | what follows |
|---|---|---|
| **sure** | clearly nearest to one person or thing | a sighting |
| **possible** | near one of them, not near enough to say | nothing is claimed or kept |
| **unknown** | near nobody | only that someone unrecognised was there |

- Faces and things take the same steps and differ only in what finds them and what
  measures them. A thing is measured by the embedder that already makes pictures
  searchable.
- One person seen many times in a video is one sighting.
- It runs once when an item's bytes are held, beside the reading and off the ingest path. A
  social item's perception is recorded, and so [raised](../cognition/observation.md#stimuli),
  only once recognition has finished or run out of its bounded time, so the pass that looks at
  the dinner has the names. A story's bytes expire, so a picture not recognised before then
  never is.
- A new reference applies to what arrives next, and to
  [every post still held](#where-references-come-from).
- *Nobody was found*, *somebody unknown was found* and *it could not look* are three
  different results. An outage is never an empty picture.

## Where references come from

**Nora learns a face by herself, and only of somebody who may be recognised.** That is whoever gave
[their own yes](consent.md#whose-yes-it-takes) or, where the operator [includes members](consent.md#members-included-until-they-say-no),
every member until they say no; *who said yes* means both below. Nobody sends a picture or tags
anyone for her to begin. She already holds the evidence:

| evidence | says |
|---|---|
| **whose account** a picture came from | the face that keeps appearing across a person's own posts is probably theirs |
| **a face alone** in the picture | more likely the account's owner than one in a crowd |
| **the same face in the posts of others who said yes** | counts against it being this owner's, so a partner or friend is not mistaken for them |
| **a profile picture** Nora holds | the same as one post of theirs showing a face alone |
| **who the platform says is tagged** | whom to consider first, never which face is whose |

- **She learns everyone who said yes together, not one by one.** A face belongs to at most one person and a
  person to one face, so each face goes to whoever it fits best.
- **Too little evidence learns nothing.** A person needs enough separate occasions, where copies,
  pictures of one occasion and posts made within hours of each other count once, and a clear lead over the next face. Someone who
  posts little stays unknown until there is more.
- **She never learns from her own answers.** Learning weighs the evidence above, never a name
  she gave, so one mistake does not teach the next.
- **It runs again as pictures arrive**, over the pictures still held. A reference counts as the
  post it came from, so it outlives an expired story. It goes when a better one takes its place or
  its person removes it. It also goes, with the sightings that rested on it, when its post is removed
  at the source, forgotten or no longer hers to read, unless the person confirmed it, and when a
  later run gives its face to someone else or to nobody. References are bounded in number and favour recent,
  clear and varied pictures.
- **What she knows now reaches every post still held**, not only what arrives. After learning she
  compares each post that was not compared with what is known of the unit's faces now: first those
  never compared, the newest first, then those compared longest ago. A run that is out of time
  leaves the rest to the next. A post that cannot be compared goes behind the others and is tried
  again; only several in a row end a run. Otherwise a run that finds nothing changed compares
  nothing. What is known is the unit's references, what their people refused or chose, and which
  sightings were hidden or ended, so that somebody who comes back is named again where they were. One
  person's change therefore has every post compared again. The run has just measured the pictures of
  those who said yes; every other post is looked at again.
  Whoever may not be named on arrival may not be named here: it is the same comparison.
- **Whoever has not said yes is no candidate**, whether they said no or did not answer. Their posts
  are not gathered to learn from, and they are not weighed, also not to keep their face from being
  taken for someone else's: against that stand only the evidence asked for, the clear lead and how
  sure a match must be. When she cannot read whether somebody said yes, she learns nothing in that
  run and leaves everything as it was.
- **A person's own word outranks what she learned**, and is optional. *That's me* names them in
  that picture's post and counts as one more post of theirs, which learning never takes away.
- **How far a reference reaches depends on what Nora learned, not on who confirmed it.** What her
  own learning bears out is compared everywhere. A face its person only claimed reaches that same
  picture and their own posts, under any of their ids, and elsewhere can only tell them that a face
  may be theirs. Nobody can check whose face was claimed, and the face of somebody who has not said
  yes, or of a stranger, would otherwise carry the claimer's name wherever it appears.
  - Confirming what she had learned narrows nothing. A claim is borne out when she learns its face
    as that person's, and no longer when a later run, having seen everything, does not; what it
    named in others' posts goes then too.
  - **Claims alone teach nobody's face.** She learns a face as somebody's only when it is also in a
    post of their own, however many pictures of it they claimed. So a face its claimer never posted
    is not learned as theirs, whatever is claimed of it.
  - A claim takes no place from a learned reference, and what she already holds of somebody is
    weighed without what others claimed.
  - **What a false claim leaves.** It keeps the numbers of that face under the claimer's id, and
    names the claimer on that picture. In the claimer's own posts it may name them, or leave the
    face's owner unnamed. Where the claimer did post that face, claims on enough separate occasions
    weigh like as many posts, and can still take it from its owner. Only the claimer takes a claim
    back; a dispute takes the name off that post and leaves the reference.
- ***Not me* takes the name off that picture for good.** A name belongs to a post and a refusal to
  one picture of it, so nobody is shown on a picture they refused, whatever names its post.
  - The post loses the name, unless the person confirmed another picture of it: then the name stays
    on the others. It can be named again from a picture they did not refuse.
  - The reference that the name came nearest to goes too, unless they had confirmed that one, once
    they refused every picture of the post: until then the name may have been right on another.
    Where the name was only possible, no reference goes.
  - A sighting that its own person disputes or forgets is a *not me* for every picture of that post;
    somebody else's dispute is not.
  - When she cannot read what was refused, she names nobody and says that she could not.
- **The later word stands**, picture by picture. Only the person takes back their own *not me*, by
  saying *that's me* of the same picture, and the other way round. What they say while a *that's me*
  is still being worked out is later than it, and refuses it. Learning, naming and the operator, who
  may correct a name at the host, never put back one its person refused. When a *that's me* is erased
  with everything else by turning recognition off, the *not me* it had taken back is not restored; a
  dispute from before it counts again.
- ***That's me* is taken at their word.** It is refused only on a face that everybody is already
  told is somebody else's, to somebody who has not said yes, and where they have said otherwise since. On every other face it succeeds and says
  nothing of what Nora thought, as *not me* says nothing of whether anything had named them.
- **A thing** is learned the same way: a cat that keeps appearing in one person's posts is a
  [kept thing](#in-the-graph). Its name, and whose it is, come only from what people say. Two
  objects of the same make can look identical; a match that fits both is only possible.

## In pictures people send in a group room

An operator may let Nora name people there too, by a switch of its own that is off until then. A
picture sent in a group room is compared like a post, off the ingest path and behind the posts, and
only a sure match is named, beside its reading.

- **Nothing is learned from one**, and that somebody sent it says nothing of who is in it. A face
  somebody only claimed names them in none.
- **Never a picture from a direct room**, and only what the [gallery](../web/gallery.md) still shows of a room.
  Videos and pictures whose message was edited where an edit can take them off are left out.
- **Never a picture from a room that just anyone may [see or speak in](../identity/access.md)**, whatever its people
  answered. Otherwise a stranger could post a photo of somebody there and read from Nora who they are.
  The room is asked before the look, again when a name is written, and on every read, so a room
  that is opened later shows none.
- **A group chat that one person shares with Nora alone is a group like any other.** Its pictures are
  looked at, and that person alone sees the names.
- **Whoever may see the picture sees the name, and nobody else**, where [a chat may be told one](consent.md#who-hears-a-name)
  at all. The name goes with the picture: when its
  message is deleted, hidden, forgotten or expired, and as everywhere by *not me*, turning recognition
  off or leaving the unit. Turning social reading off takes it from every read at once, and so does the
  operator's switch. Who is in a picture wakes nobody.
- **She looks once, soon after it was sent.** What she learns later is not compared with it, but a look that
  could not be finished is tried again for a few days. Until then she says that she could not check
  all of it, also where only one person could not be read, and before the first look that she has not
  looked yet: never that nobody was there.

## On the camera of a live call

A [live call](../voice/live-call.md#who-is-in-the-picture) compares what its camera shows as it
comes, with the references of the primary unit. There a name belongs to a
face that is followed from picture to picture, so *sure* need not be reached in each one. These
pictures are not held: they are no item, so none has a sighting and none is learned from. What was
measured of a face goes when it is no longer followed, or with the call where its caller [says whose
it is](../voice/live-call.md#who-is-in-the-picture). Nora
herself asks the matcher, never the call host, and never a [managed one](#the-matcher-is-replaceable).

## In the graph

- A **sighting** is a [claim](../cognition/graph.md#five-kinds): inferred, citing the item
  and about the person or thing. It is a perception claim like a reading, never
  part of a profile, and needs no edge of its own. *That's me* makes it told by that person, which
  no pass is shown: it reads like any other, so that she cannot tell somebody else who said it.
- A **kept thing** is an entity admitted with a claim citing the pictures it keeps appearing
  in. Appearing in someone's pictures never makes it theirs.
- What a person says of their own face is recorded as theirs, once, with its effect: the reference,
  the refusal and the sighting are written together or not at all. The record keeps what was said
  and of which mark, picture or reference, and never a name or how a face compared.
- References are not graph rows. They are source evidence, like raw position fixes: no pass
  reads, renders or searches them.
- A sighting takes every limit of its item. One from a direct room follows that room's
  [rule](../cognition/boundaries.md#scope), and its pictures are never learned from, whatever is
  said about them.
- The [reading join](comprehension.md#one-join-renders-it) puts the names a room may see
  beside the reading. A sighting is context for a pass and never wakes one. It is reached
  through its item, by search or by id, never by walking from the person: someone pictured often
  would otherwise crowd out everything else known about them.

**What a sighting does not say.** The picture may be old, and being in it is neither liking,
owning nor living there ([claims](../cognition/claims.md#support-and-precedence)). That
someone *was* at a place at a time needs other evidence, and that conclusion has location
exposure.

## Boundaries

- **A face is named or kept only as that of a member who said yes**, but for the name a caller gives
  [somebody who is no member](../voice/live-call.md#who-is-in-the-picture) for one live call. Learning compares the
  faces in their held posts with each other, in memory, for one run. Every face it does not give to
  one of them is discarded with the run: anybody else's numbers are never stored, numbered or followed
  from one run to the next, with [two exceptions](consent.md#what-is-measured-of-everybody-else). So she cannot remember that a stranger was once refused, and one who looks
  like a member may be misnamed again in another picture.
- **Off means off.** Turning recognition off deletes every reference under that person's name at once
  and hides every sighting of them, and they stay off until it is [turned on
  again](consent.md#whose-yes-it-takes), which brings back nothing that was erased. The choice is held
  [with their identity](../identity/identity.md#social-consent) and read on every use, and it is
  complete only once the references are gone. A person who removes all of
  their references under [You](../web/gallery.md) turns it off, recorded with their identity in the same transaction;
  *not me* never does.
- **Leaving the unit does the same**, for that unit.
- **Removing one reference** deletes its numbers at once, not at a retention horizon, and hides the
  sightings that came nearest to it and their name on its own picture, as *not me* does. That
  picture is not learned from again.
- References keep no history. A restore applies again every removal and every choice to be off
  made since, or, where those are lost, takes everybody to be off; both follow a person across [linked](../identity/linking.md) and retired
  identities: linking an identity to one that said no erases every reference under either.
- Hiding a sighting withdraws no claim already drawn from it. Those are disputed or forgotten
  as [any claim](../cognition/claims.md#disputes-deletion-and-decay) is.
- **A possible match is never stored.** It is worked out when a person opens a picture they may
  see, against their own references only, and shown to that person alone. It leaves no trace in a
  message, log, metric or trace, and no outside client receives it: only a person's own session
  reads the marks on a picture.
- **Where it is worked out follows from that.** What passes between Nora and the
  [public door](../api/callers.md#two-doors-one-api) is stored, so she cannot answer this for the
  door. The door asks the matcher itself, about a picture it may already read, and forgets the
  answer with the request.
- **Naming goes first.** The door has at most one picture at the matcher, waits only briefly for
  its turn and never asks twice. When it cannot look, the names already known are the answer, and
  it says that it could not look.
- **What everybody is told of a face depends on nobody who is not named.** The faces in an opened
  picture are compared, for everybody, only with the references of the people its post already
  names. So no answer changes because somebody else is known, only possible, refused or off.
  Being named there is no evidence for a face: only a sure match, or that person's own word, puts
  a name on one, and which of the two it was is told to them alone.
- References belong to one unit. A person in two is learned in each from what that unit may
  read.
- **A likeness is never proof of identity.** It signs nobody in, grants nothing and settles
  no question of who is speaking: a picture can be held up to a camera.
- Crops are not kept. They are cut again from held bytes when shown.

## The matcher is replaceable

Find and compare for faces sit behind one port, which Nora and the public door each hold. The
default runs on the deployment's own hardware, so no face leaves it. Only the
[cloud deployment lane](../../adr/0046-nora-runs-in-two-deployment-lanes-local-and-serverless-aws.md)
may bind a managed face service instead, under these rules:

- every face in a picture goes to that service, those of strangers and of people who did not say
  yes included, so it is bound only where no real person's pictures are held;
- it receives crops, never the whole picture, a name or an identity id, and keeps nothing of
  an unknown face;
- references from two matchers are never compared. A change of matcher learns again
  from the pictures still held.

Where *sure* and *possible* begin is set for each matcher on real pictures of the kind Nora
receives, including the small and turned faces it does badly on. A matcher is judged first
by how rarely it gives a wrong name, then by how many it finds.

## Why this shape

- **A miss is cheap and a wrong name is not.** A missed face leaves the reading as it was; a
  wrong one enters memory about a person. So doubt is silent.
- **Comparison, not training.** Adding a person or a cat is adding a reference. Nothing is
  retrained, and removal really removes.
- **Not the most seen face alone.** In a couple's posts that can be the other person, which is
  why a face in others' posts counts against and everyone who said yes is learned together.
- **Not a vision model asked "who is this?"** It would need everyone's face sent with every
  picture and could not say how sure it was.
- **Asked, unless the operator answers for it.** Whether she may know a face is the person's to say, so
  asking is what an instance begins with. Beyond that one answer nobody feeds her pictures or
  answers more: what she needs is in what she already reads.
- **Not weighed even to protect others.** Measuring the face of somebody who said no, so that it is
  not taken for a friend's, would still use it. The price is a wrong name that this would have
  prevented, so how sure she must be is set with only some of the people learned.

**The reading that would reopen this**: on labelled real pictures, a person is learned as
someone else, or wrong names cannot be kept rare without leaving most clear faces unknown.

## Where it lives in the code

`media/` owns finding, comparing and learning, beside reading. `memory/` admits
sightings and kept things as it admits any claim or entity.
