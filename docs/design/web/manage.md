---
class: design
subject: Manage, the place where somebody who looks after a unit sees who may do what with Nora there, why, and changes it
owns:
  - Manage: "the place in the portal that shows the people and rooms of a unit with Nora's own verdict on what each person may do and why, and where a management operation is made"
area: web
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/identity/linking.md, rel: uses}
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/web/README.md, rel: uses}
---

# Manage

Manage answers one question first: who may do what with Nora here, and why. What can be
changed is changed where the answer stands.

It is open to a person who is allowed a [management action](../identity/access.md#the-access-model).
They see the resource they hold it on and what lies below it, one unit at a time, and
nothing above or beside it. It adds no rule of its own: every verdict on it is Nora's, and every
change is an operation of her [one management boundary](../identity/access.md#one-management-boundary),
the same one that a request in a room goes through.

## What it shows

| part | shows |
|---|---|
| **people** | everyone Nora knows in the unit against every room of it, and what anyone at all may do; before them, the accounts seen in its rooms that belong to nobody she knows |
| **rooms** | each room, how it was [registered](../identity/resources.md#declared-and-discovered), who talks there, and its [settings](../identity/resources.md#settings) to read |
| **Nora's parts** | which of them work, which do not answer, and which cannot be checked |

A person opened in their row shows the accounts they were seen with in this unit, each place
with what they may do there, whether they may write to Nora privately, and what of the unit
they look after.

## How access is said

Talking and seeing are two statements, and most people think of one thing. So each place says
one of these, in words and by a mark:

| it says | what is allowed there |
|---|---|
| **talks with Nora** | speak and view |
| **only looks** | view |
| **is answered, but sees nothing** | speak without view |
| **not here** | nobody allowed either |
| **shut out** | a deny decides it |

- **Every verdict comes with its reason**: who gave it, when and for which place, or which
  room's list it comes from. The page never works a verdict out from statements. A reason that
  lies outside the viewer's reach still counts and is said without naming its place.
- **A reason from elsewhere cannot be taken back here.** Where a room's list, a wider place or
  *anyone* still allows what somebody wants to end, the page says so and offers a deny in its
  place. It never reports an access as ended that still stands.
- **What cannot be read is said to be so**: a member list the platform does not give is not an
  empty room, and a part of Nora that cannot be checked is not one that works.

## What can be changed

| act | needs | asks first when |
|---|---|---|
| let a seen account in: register it as a new person, then allow them something | manage members, and manage grants for the second step | |
| allow talking or looking in a place, or take it back | manage grants | something else still allows it |
| allow or deny private messages, in the primary unit | manage grants | |
| shut somebody out of the unit, or let them back in | manage grants | always, to shut out |
| give or take a management action | delegate | given to somebody, or one's own |

- A control stands only where Nora says that the viewer holds the action it needs. Everyone
  else who may open the page reads the same in words.
- Every act needs [fresh proof](sign-in.md#fresh-proof). The page asks when the proof is missing
  or too old, and then goes on with the act.
- An act of two steps that stops after the first says that part of it was done.
- An account is never joined to a known person here. Its holder does that
  ([linking](../identity/linking.md)), and the page says so where a new person is registered.
- A room is registered by asking Nora in it. She records nothing of a room before that, so
  Manage lists none that are waiting. A room that the operator's file declares changes there.

## What it never shows

- Another unit's people, rooms or statements, or that a person is in one.
- Whether somebody has a private room with Nora, only whether they are allowed one.
- That two accounts were linked, a link that is waiting, or an account that was not seen in
  this unit. An account of somebody else is shown by its label, not by a full number or handle.
- Why somebody was suspended, only that they are.
- What others changed or took back. An operation's record is
  [read by whoever made it](../api/conventions.md#operations); each reason says who gave what
  still stands.
- What was said in a room, and what a person chose about social reading or recognition.

Suspending a person, the first administrator, workspaces, units and the operator's settings
are not here: they belong to [the installation](../identity/access.md#scoped-authority).

## Why this shape

- **People against rooms, not a list of statements.** A list of what was granted leaves the
  reader to add it up, and the sum is what they came for.
- **The reason beside the control.** Taking one statement back often changes nothing, because
  another still allows it. Said only afterwards, that would read as a fault.
- **One place opened at a time.** Changing somebody's access is rare and has consequences, so
  the controls come with one person and not with every cell.
