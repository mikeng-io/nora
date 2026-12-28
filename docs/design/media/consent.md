---
class: design
subject: whether Nora may recognise somebody in pictures, who decides it, who hears the name, and what is measured of everybody else
owns:
  - consent to recognition: "a person's own yes or no to being recognised, or, where the operator includes members, that they have not said no"
area: media
links:
  - {to: docs/design/media/recognition.md, rel: uses}
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
---

# Consent to recognition

[Recognition](recognition.md) learns, compares and names a face only where this page allows it.

## Whose yes it takes

The operator turning recognition on lets Nora ask. It teaches her nobody's face, unless they also
[include the members](#members-included-until-they-say-no).

- **Only a person's own yes counts, and no answer is a no.** Ignoring the question is enough.
- **The question is asked in the web app and nowhere else**: once after signing in, while
  recognition is on here and the person has not answered, and always under [You](../web/gallery.md).
  It blocks nothing. No conversation carries it, nobody is reminded, and nobody, the operator
  included, is told who has not answered.
- **A yes needs fresh proof** of who they are, and a no needs none. A person may also say no to Nora
  in chat. There it covers only whoever sent the message, never someone they name, and a yes said
  there does not count.
- A yes set by anybody else is none, the operator included.
- **The answer is the person's, across every unit and every id they have had.** A yes under one of
  their ids is theirs under all, and any no among them wins. Learning and matching always ask about
  the unit a picture belongs to.

## Members included until they say no

An operator may decide for a unit's members instead of asking them. The price is theirs to answer for:
**people are learned before they answered**, and before they first sign in and read that they are.

- **A no is always stronger**, under any id of the person and whenever it was given, also before this
  was chosen. It erases and hides as [every no does](recognition.md#boundaries), and only the person
  takes it back. Neither a restart, another id of theirs, a link nor a restore includes them again. A restore
  gives a no to every id its person had by then, and does not run past the no of somebody the dump
  does not know, unless the operator goes back to asking. One that fails leaves the live answers as they were.
  An account that was unlinked stays its person's, so it never comes back as somebody who has not answered.
  Somebody who comes back under an account that nothing links to them is somebody new to her.
- **Only whoever could sign in here**, since nobody is included who has no place to turn it off: they are known
  by an account that [first opens the web app](../web/sign-in.md), by a way that is on. Whoever is known by
  another platform alone is asked like before, and so is whoever is known on Telegram alone, though they
  can sign in there. While no way is on, everybody is, and her start says so.
- **Nobody whose social reading is off**, because their own posts are what she would learn them from.
- **Only active members**, on the list of a place that not just anyone may see or speak in. Whoever is
  only in a room [open to anyone](../identity/access.md), a guest or a stranger is asked like before.
  When she cannot tell any of this of somebody, she neither learns, names nor erases them.
- **The web app tells instead of asking**: once, where the question would stand, that Nora recognises
  them, with the way to turn it off beside it. It comes on a page that is still empty too, for a newcomer
  may have no other. No chat carries it, and nobody is reminded. Whoever is also in a group open to
  anyone is asked there about that one, and can say yes under You.
- Going back to asking erases whoever had not answered.

**[Pictures sent in group rooms](recognition.md#in-pictures-people-send-in-a-group-room) come under the same answer.** Where the operator
switches them on, the question and the notice say so. Whoever had said yes, or was told, before that is
told once more, with the way to turn it off beside it, and is named there meanwhile. In a group that
just anyone may see or speak in nobody is named, not even whoever said yes, nor in a chat
[while a stranger is in it](#who-hears-a-name).

**[The camera of a live call](../voice/live-call.md#who-is-in-the-picture) comes under the same answer**, by the
same rule: where the operator switches it on, the question and the notice say so, and whoever had
said yes, or was told, before that is told once more.

## Who hears a name

What Nora says in a chat is heard by everybody in it, whoever asked. So a name she has from a face,
in a post or in a room's picture, reaches what she reads for a chat only while **everybody there is
registered**. Otherwise a stranger in a closed group could send a photo of somebody and read from
her who they are.

- **The live member list decides**, read for that look, never the list on paper alone. One account she
  does not know, a list that cannot be read or comes too late, or an empty one: no name. A platform
  that lets nobody list a group's members, as Telegram does, has none in its groups.
- **A room that just anyone may see or speak in is told none**, whoever is in it now.
- **A member may be named in a chat of their unit that they are not in**: in one unit everybody knows
  each other.
- **The chat that hears it counts, not the room a picture is from.** A pass over the whole unit speaks in
  no chat, but what it writes of a room's picture is shown in that room, so it reads those names only
  while that room may be told them. It reads the names in posts, and what it concludes from one is a
  claim like any other, under [its own limits](../cognition/boundaries.md#scope).
- **She reads that it is not told in this chat**, the same beside every picture that was looked at. It
  is neither *nobody* nor *could not look*, and says nothing of whether she knows somebody in this one.
- **It holds back what is said, not what is known.** The look and the sighting go on, so the names are
  there once the stranger has left. A direct chat with somebody registered, and the
  [gallery](../web/gallery.md), where one member looks alone, hear them.
- **In a live call the caller hears them**, as in any direct chat of somebody registered. The name is
  said aloud, so others in earshot may hear it too: they are the caller's to mind.

## What is measured of everybody else

To find those she may recognise in the pictures and videos she holds, Nora measures every face in them and compares it with *their* references. Of every other face
nothing is kept, with two exceptions: somebody who said yes marks it as their own, or learning takes
it for theirs, as when their posts keep showing it and seldom them. It is then a reference under
their name, and a no from the person whose face it is does not remove it: Nora cannot tell whose it
is without weighing the face of somebody who has not said yes.

In a [live call](../voice/live-call.md#who-is-in-the-picture) every face in view is measured and
followed, also that of somebody she does not know, to tell it from the others. That is held in memory
while the face is in view and a moment longer, and is never written down. So of somebody she does not
know she cannot say that they were there before. A caller who may be recognised can say that a face is theirs. Any caller can also name
somebody she does not know, but never as a member. Either is held for the call alone and is no reference. She cannot tell that
such a face is a member's who said no, because she knows no face of theirs. A caller could then have it followed under another
name, in their own call and until it ends. Nothing says that it is the member.

Where no unit that holds a post knows anybody's face, she does not look at it by herself; the faces
of a picture that somebody opens are found for them, and forgotten. Whatever anybody answered, the
whole picture still goes to the model that [reads](comprehension.md) it, wherever that model runs.
