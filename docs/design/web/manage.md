---
class: design
subject: Manage, the place where somebody who looks after a unit sees what was given to whom in it, and changes it
owns:
  - Manage: "the place in the portal that shows the people and rooms of a unit with every access statement that stands there, and where whoever may write one does so"
  - This Nora: "the part of Manage that tells whoever looks after the primary unit how this installation is connected, which models it uses and what is switched on, and where they switch a feature of the web app"
  - feature: "a part of everybody's web app that is off until whoever looks after the primary unit switches it on"
area: web
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/identity/administration.md, rel: uses}
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/identity/linking.md, rel: uses}
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/platform/whatsapp.md, rel: uses}
  - {to: docs/design/web/README.md, rel: uses}
---

# Manage

Manage shows what was given to whom, and where. What can be changed is changed where it
stands.

It is open to a person who is allowed a [management action](../identity/access.md#the-access-model).
They see the resource they hold it on and what lies below it, one unit at a time. Its top is
the top of what they manage, and the page never hints at more. It adds no rule of its own: every
change is an operation of her [one management boundary](../identity/access.md#one-management-boundary),
the same one that a request in a room goes through.

## Statements, never a verdict

The page shows the [statements](../identity/access.md#the-access-model) that stand on the
resources in the viewer's reach. It does not say whether somebody may speak in a place, and
works none out: that also rests on what stands above the viewer's reach, and a verdict would
give it away.

What stands on a place and on each place it is in is drawn together, so what follows can be seen:

| drawn | is |
|---|---|
| a knot | what was given in that room |
| a line through the rooms | what was given for all of the server or unit they are in, taken together |
| a cross, or a cut line | a deny there, or for all of it; a deny [always wins](../identity/access.md#evaluation) |
| half a cross | a deny of one of the two, talking or seeing, which is no shut-out |
| a faint knot | what was given there and is denied for all of a place around it |
| a dashed ring or line | what is written and not in force yet |

Talking and seeing are two statements, and most people think of one thing. So a place says
**talk** for speak with view, **look** for view alone, **talks, but sees nothing** for
speak alone, and **shut out** for a deny of both. What is stored and sent stays the single
statements.

- **Where it comes from is said beside it**: given by somebody or held by a member list, and
  since when. One that is written but not in force yet says so.
- **What a member list holds cannot be taken back.** The page says so and offers a deny in its
  place. It never shows an access as ended that still stands.
- **Taking something back does not always end it.** Where something else still allows it, Nora
  answers so, and the page says what is still allowed, and not by what or where.
- **What cannot be read is said to be so**, and never shown as nothing. Who may read what is
  [access](../identity/access.md)'s to say: whoever may only add people sees who is there and
  that the rest is not theirs to read.
- **Nobody is shown as having nothing before all that stands there is read.** A large unit is read some
  people at a time, and somebody further on is found by asking Nora for the name. Who is there and
  what stands for them are two reads in one order, so a person is drawn once both have come to them.
  Who looks after the unit is named from the start.
- **What others changed meanwhile is seen when the page is looked at again.** Whoever no longer looks
  after a place is told so.
- **That it is not known whether somebody has a proof is never a no**, and who changed something is
  named only where Nora knows it.

## Who is there

Being allowed in a room and being in it are two things. For each person and room Nora tells what
the room's last whole [member list](../identity/registration.md#roster-synchronisation) says:

| is | when |
|---|---|
| **there** | an account of theirs is on the list |
| **not there** | the list was read whole, and everybody on it is somebody else for certain |
| **not known** | the list could not be read, or was only pieced together; or somebody on it, whom Nora does not know, may be them |

- What is said of somebody speaks of the rooms they are in. Rooms they would only be let in to are
  one quiet line of their own, and where it is not known, that is said and never taken for *not there*.
- A room opened shows who is there and, apart, who would be let in and is not there.
- Of a Discord channel it is the server's list that is told, for Discord gives no channel's own.
- *Not there* can tell that Nora knows an account of theirs on that platform, though not which. Only
  whoever may read who is known in the place is told it.
- It changes nothing that anybody may do.

## What it shows

| part | shows |
|---|---|
| **people** | everyone in reach whom Nora knows, which need not be all the members of a server, and *anyone*, against every room. One opened in their row begins with what they were given and are shut out of, in a sentence each, and shows each place with what stands there, the accounts they are known by in this unit, whether private messages were allowed, and what they look after, in the unit and further in |
| **changes** | what was given and taken back in a place, newest first, and by whom where that is recorded |
| **rooms** | each room and server, whether it was [declared or discovered](../identity/resources.md#declared-registered-from-a-chat-and-discovered), its [settings](../identity/resources.md#settings) to read, [who is there](#who-is-there), and rooms that are gone |
| **this Nora** | [how she is set up](#this-nora) |

## What can be changed

| act | needs | says besides, when |
|---|---|---|
| give talking or looking in a place, or take it back | manage grants | what ends it instead, when a member list holds it |
| let *anyone* look in a place, or no longer | manage grants | what everybody will see, when it is allowed |
| shut somebody out of a place, or let them back in | manage grants | what Nora stops doing, when it is a whole unit or server |
| allow or end private messages, in the primary unit | manage grants | |
| give or take a management action | delegate | what it lets them do, when it is given; that others must give it back, when it is one's own |

- **Nothing is done by choosing it.** What was chosen is first said as the statements it writes and
  takes back: who gets or loses what, and where, with whatever goes along with it. It is done by
  the press after that. Until Nora has answered the page shows what stood before.
- A control stands only where Nora says that the viewer holds the action it needs. Whoever may
  read it and not change it has the same in words. What stands on a place around the unit is in
  words for everyone, for it is not changed here.
- Moving along the choices with the keyboard chooses nothing.
- On the way to what was chosen nothing is allowed that was not before and will not be after:
  denies are written first and lifted last.
- What is chosen is changed only if it still stands as the page showed it when it was chosen. Where
  somebody else changed it meanwhile, the page says so, shows how it is now, and it has to be chosen anew.
- [Nobody is locked out](../identity/access.md#nobody-is-locked-out): the page says why it cannot be
  done, and asks again before somebody gives up their own last management action.
- Where somebody cannot be given a management action yet, because they have no
  [proof](sign-in.md#fresh-proof) strong enough for one, the page says what they lack. What they
  already hold can still be taken back.
- *Anyone* can be given talking, in a room or for a whole server, and is never shut out. That is
  how a large server is opened, and not person by person.
- To let *anyone* look is a choice of its own and never comes with talking: it shows a room's
  pictures, documents and threads to everybody Nora knows, and the page says so first.
- What *anyone* may do in a place is said in the row of each person it holds for, and not of
  somebody it is denied or who is suspended.
- To let somebody look and no more leaves a deny of talking, and of private messages, as it is:
  something around the place may allow what the deny holds back.
- Letting somebody back in brings back what was given before, for that was never removed.
- A shut-out from the primary unit ends private messages too. They come back when it is ended with
  *Talk* or *Not set*. After *Look* they stay denied, and their own switch gives them back.
- Every act needs [fresh proof](sign-in.md#fresh-proof). The page asks when the proof is missing
  or too old, and then goes on with the act.
- An act of several steps that stops on the way says that part of it was done.
- After every answer the page reads again what stands, whatever the answer was. While something is
  not in force yet it goes on asking, until it is.
- Where Nora refuses, the page says why: somebody else was first, nobody else could choose who looks
  after it, or a proof that is missing. What she has begun and finishes by herself is not sent again,
  and nothing more is offered for that person in that place until they are opened anew.
- Nobody gives themselves a management action, not even one they gave up a moment ago.
- To somebody who has no proof strong enough for a change the page says so once, at the end of an opened
  person, and draws no control. It leads to the words that do it in a room, and those stand once on the page.

How a new person and a new room join is [administration](../identity/administration.md)'s to say; the
page shows the words that Nora acts on, and only those the viewer may use. She keeps an account
nobody registered as a [count, never a list](../identity/identity.md), and nothing at all of a room
she was not given.

## This Nora

Whoever holds a management action on the [primary unit](../identity/resources.md) also sees how the
installation is set up. To anybody else the part is not there, and nothing hints at it.

| shows | as |
|---|---|
| each connection | connected, needs you, not working or switched off, since when, and when somebody last wrote there. *Needs you* is an account the platform signed out, which only a person can bring back |
| the models | which one talks, remembers, looks at pictures, listens and speaks, by its name |
| the parts | which optional ones are on |
| the web app's [features](#features) | on or off, since when and by whom |
| the version | which one runs, and since when |

All of it is to read, but for two things. A feature is switched here, and a WhatsApp that was signed
out can be [linked again](../platform/whatsapp.md#linking-again), both with fresh proof. For the link
the page shows the code to scan and says how it ended. What is shown is told from the settings Nora
runs with and from what was [recorded](status.md), so the public door asks no bridge. No credential, address, number
or account id is ever in it, and a private message is never what "last wrote" is taken from.

### Features

A feature is a part of everybody's web app that is switched while Nora runs, without a release or a
restart. The [gallery](gallery.md) is the only one.

- **It is one switch for the whole installation**, never for a person or a unit, and off until somebody
  switches it on.
- Each change is recorded under the feature's name with who made it and when, and the newest is how
  it stands. The next feature adds a name and nothing else.
- Everybody's app learns it from [what the installation offers](../api/contracts.md#reading), and one that
  is open follows within a minute or so.
- **Where the record cannot be read the feature is not shown**, and this page says that it cannot tell,
  never that it is off.
- **It hides a page and is no access rule.** Who may read what the page is made of is the same either
  way.

## What it never shows

- Another unit's people, rooms or statements, or that a person is in one.
- Whether somebody has a private room with Nora, only whether private messages were allowed.
- That two accounts were linked, or a link that is waiting. That is between their holder and
  Nora ([linking](../identity/linking.md)).
- A full phone number or handle of somebody else, or an account they are seen by only elsewhere:
  an account is [shown where it is seen](../identity/access.md#reading-access), by its label, else
  by the last four digits of its phone, else by its platform alone.
- The record of an operation somebody else made: it is
  [read by whoever made it](../api/conventions.md#operations). What was given and taken back is
  read from the statements themselves, by whoever [may read them](../identity/access.md#reading-access).
- Why somebody was suspended, what a person chose about social reading or recognition, and
  what was said in a room.

Suspending a person, the first administrator, workspaces, units and the operator's settings
are not here: they belong to [the installation](../identity/access.md#scoped-authority).

## Why this shape

- **People against rooms, not a list of statements.** A list leaves the reader to find what
  belongs together. Drawn in one row, what was given for a whole server and the one room that is
  shut stand side by side.
- **No verdict, though it is what one would like to read.** A page that is sometimes wrong for
  reasons it may not name is worse than one that says exactly what stands.
- **One person opened at a time.** Changing somebody's access is rare and has consequences, so
  the controls come with one person and not with every cell. What changed for them stands there
  too, for it is looked up from the person it is about.
