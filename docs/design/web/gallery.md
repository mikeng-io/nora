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
---

# The gallery

The gallery is where [recognition](../media/recognition.md) can be seen and put right. It
shows the pictures and videos Nora holds, newest first, with names already on them. Nobody
has to tag, confirm or answer anything, here or anywhere, for it to work.

## What it shows

A person sees the pictures of the rooms they may view now, the recorded posts the unit may
read, and their own direct rooms' pictures, which nobody else sees. They narrow it by person,
thing, room, time or words. A picture whose bytes have expired leaves it.

Opening a picture shows its reading and a mark on each person or thing named:

| the mark says | when | who sees it |
|---|---|---|
| **confirmed** | that person said so | anyone who may see the picture |
| **recognised** | Nora is sure and nobody has confirmed it | anyone who may see the picture |
| **maybe you** | a possible match | only that person |

- **How sure is said in words, never as a percentage.** A likeness is a distance between
  numbers, not a chance of being right, and a figure would be read as one.
- A face with no name is not marked. The person looking may mark it as their own,
  under the same [rules](../media/recognition.md#where-references-come-from).
- One person's possible match looks to everyone else like any unnamed face.

## What a person can do

| act | who may | effect |
|---|---|---|
| **that's me** | a person, for their own face | confirms it and adds a reference |
| **not me** | the person named, or shown *maybe you* | the name goes at once and is not offered there again |
| **name a thing** | a member, for a thing of theirs | gives it its name and says whose it is |
| **dispute** | anyone who sees a wrong name | as [claims](../cognition/claims.md#disputes-deletion-and-decay) rules |

Each is an [operation](../api/contracts.md#telling-nora-something) recorded as that person's.
Nobody corrects another person's face here; the operator does that
[at the host](../api/callers.md).

Under **You**, a person sees what Nora learned their face and their things from, removes any or
all of it, and turns recognition on or off. A reference whose picture has expired is still
listed, by its date, and can still be removed.

## Why this shape

- **Correcting where the mistake is seen.** A wrong name is noticed while looking at a
  picture, so the fix is on the picture.
- **It never asks.** A possible match waits here in silence. No message, badge or list of things
  to confirm is made from it.
- **Not an album.** It uploads, edits and shares nothing. Pictures come from rooms and posts,
  and leave with them.
