---
class: design
subject: the gallery, the pictures a person may see and who and what Nora recognised in them
owns:
  - gallery: "the part of Circle that shows held pictures and videos with the people and things recognised in them, where a person may correct what is said about their own face"
area: web
links:
  - {to: docs/design/media/recognition.md, rel: uses}
  - {to: docs/design/media/custody.md, rel: uses}
  - {to: docs/design/web/README.md, rel: uses}
  - {to: docs/design/web/control-panel.md, rel: uses}
---

# The gallery

The gallery is where [recognition](../media/recognition.md) can be seen and put right. It
shows the pictures and videos Nora holds, newest first, with names already on them. Nobody
has to tag, confirm or answer anything, here or anywhere, for it to work.

It is a [feature](control-panel.md#behaviour): while it is switched off nothing in the web app leads to it and
its address is a page that does not exist. Its reads stay: they also give the pictures beside the words of a
[thread](threads.md#where-it-comes-from).

## What it shows

A person sees what their private chat with Nora may show them, by their [clearance](../system/read-path.md#four-clearances):
the pictures of the rooms they may view now, the unit's recorded posts, and those of their own web
chat, which nobody else sees. They narrow it by person,
thing, room, time or words. A picture whose bytes have expired leaves it.

- **Posts and rooms are one list**, by when each was posted or sent. What Nora sent herself, stickers
  and the cover of a shared link are not in it.
- **Somebody who joined a room later sees its older pictures too**, as they do its
  [files](../media/custody.md#files-people-sent): the room is asked who may view it now, never since when.
- **A direct room's picture is its line's.** It is here as long as the conversation shows its holder
  the line, and the picture itself is opened there.
- **A room's picture says who is in it where it is opened**, if she [names people there](../media/recognition.md#in-pictures-people-send-in-a-group-room). The
  names have no place in it, and *not me* takes one off. The list and its choice of a person leave them out.
  Where she never looks, as in a direct room or one open to anyone, it says that, so that nobody is told of a fault.
- **A shared room's video is a still with its length** and cannot be played here: the file may say
  where it was filmed. What else is held back is in [custody](../media/custody.md#files-people-sent).

The list shows small copies, under the same access as the picture. Opening one shows the
picture and its reading at once. Its marks are a read of their own, because finding the faces
again takes time; if that fails, the names already known still show, without their places, and the
answer says that she could not look, never that nobody was there. Each face found has a mark at its
place, a thin frame, and so does each thing named. Which face somebody picks stays out of the page's address:

| the mark says | when | who sees it |
|---|---|---|
| **recognised** | Nora is sure of who it is | anyone who may see the picture |
| **confirmed** | that person said so | only that person; everybody else sees *recognised* |
| **maybe you** | a possible match, worked out as the picture opens | only that person |
| nothing: it has no name | any other face | anyone who may see the picture |

- **The newest few stand elsewhere too**: beside the map of today, and on the page of somebody they name. Where there are none nothing is said.
- **How sure is said in words, never as a percentage.** A likeness is a distance between
  numbers, not a chance of being right, and a figure would be read as one.
- The person looking may say that a face with no name is their own, under the same
  [rules](../media/recognition.md#where-references-come-from).
- **Nobody is told why a face has no name.** Somebody who has not said yes to recognition, refused the
  name or is only a possible match looks to everyone else like a face never recognised.
- **A name belongs to a post, a refusal to one of its pictures.** Nobody is shown on a picture they
  refused, in its marks, in the list or under a person, though the post still names them.
- Somebody named whose face was not found again has a mark without a place, unless they may be in
  another picture of the same post.
- **A video shows its names without places**, because no video is searched for faces when it is
  opened.
- **Who hears that the gallery changed** follows who may see the picture: a room's picture, those
  who may view the room; a direct room's, its owner; a recorded post, those who may view a room it
  may be shown in. A change to references is told to their person alone.

## What a person can do

| act | who may | effect |
|---|---|---|
| **that's me** | a person, for their own face in a picture they may see | names it in that picture, counts when Nora next learns, and by itself names it further only in [their own posts](../media/recognition.md#where-references-come-from); refused to somebody who has not said yes to recognition, and when they said otherwise meanwhile |
| **not me** | a person, for a picture they may see | the name goes from that picture for good, if there was one; what else goes is under [references](../media/recognition.md#where-references-come-from) |
| **name a thing** | a member, for a thing of theirs | gives it its name and says whose it is |
| **dispute** | anyone who sees a wrong name | as [claims](../cognition/claims.md#disputes-deletion-and-decay) rules |

Each is an [operation](../api/contracts.md#telling-nora-something) recorded as that person's. The
first two, and removing a reference, are taken only from a person's own session, never from an
outside client.
Nobody corrects another person's face here; the operator does that
[at the host](../api/callers.md).

Under **You**, a person sees what Nora learned their face and their things from, removes any of
it, and says whether Nora may recognise them, [which only they can](../media/consent.md#whose-yes-it-takes).
Until they answer, the web app asks it once after they sign in, and blocks nothing: the question stands as
a labelled region at the foot of a page (after its heading and content) and takes no focus. It never comes
into a page that stands already — if the answer is not there before the page shows, it waits for the next
page somebody opens — and counts as asked only once it has been in view. It waits while that page is still being read, is [empty](README.md) and says
what will stand there, or is the map or the graph, while [proof](sign-in.md#fresh-proof) is asked for, and beside words that wait for a yes,
a removal being confirmed or a note on what was not done, so nobody meets two things at once. Closing it is no
answer and sends nothing, and it stays away until they sign in anew. Where members are
[included](../media/consent.md#members-included-until-they-say-no) the same place tells them so
instead, until they closed it once on any device. What they see under You
tells apart that nobody is recognised here, that they have not answered, that they are included, their yes and their no. A no
deletes the face kept under their name. A reference whose picture has expired is still
listed, by its date, and can still be removed.

## Why this shape

- **Correcting where the mistake is seen.** A wrong name is noticed while looking at a
  picture, so the fix is on the picture.
- **It never asks whose face it is.** A possible match is seen only by opening the picture. No message, badge or list of things
  to confirm is made from it.
- **Not an album.** It uploads, edits and shares nothing. Pictures come from rooms and posts,
  and leave with them.
