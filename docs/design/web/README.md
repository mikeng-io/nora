---
class: design
subject: the portal, the signed-in place where people talk with Nora, see what she holds and decide with her
owns:
  - portal: "the signed-in web place where a person talks with Nora, sees the matters they share with her and others, and acts only for themselves"
  - portal pages are laid out by code: "Nora composes only inside her messages and documents; no model runs to draw a page"
  - page fault: "that a page of the portal broke, what kind of error and where in the program, told to Nora in words of the portal's own"
  - page visit: "one opening of a page until it can be used, with the requests it made for that, told to Nora in patterns and numbers"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/api/README.md, rel: uses}
  - {to: docs/design/appearance/README.md, rel: uses}
---

# Portal

Chat is where people meet Nora. The portal is where what she is doing with them
becomes visible and steerable: what is going on, what it rests on, what she will
do next, and what she believes about you. It is an installable web app for phones
and desktops, behind a sign-in.

It does what a message bubble does badly and leaves the rest to chat. It mirrors
no group conversation, and nobody needs it to be answered by her.

It adds no memory, no loop and no model. It reads the
[graph's presentations](../cognition/graph.md#presentations) for one person, and
what a person does in it is that person's own recorded act. Its look is [appearance](../appearance/README.md), desk register.

## Parts

| part | responsibility |
|---|---|
| **the portal app** | the pages and their layout, running wholly in the browser; it holds no secret, decides no access and talks only to its own origin |
| **[Nora's API](../api/README.md)** | Nora's side, shared with every other caller: who is asking, every read and every act, and word that something changed ([below](#how-a-request-reaches-nora)) |
| **the file server** (`deploy/portal/`) | sending the app's files and passing Nora's API on to her [public door](../api/callers.md#two-doors-one-api), so that both are one origin; it keeps other sites from showing a page inside theirs, decides nothing, and writes down nothing of who asked for what |
| **sign-in** | proving which person this is ([sign-in](sign-in.md)) |

## Places

| place | shows |
|---|---|
| **Threads**, the home | what is going on for you and the people you share rooms with, and what Nora will do about it ([threads](threads.md)) |
| **Circle** | the people, rooms and places you share: the [map](map.md) of who is where, how a day went, what is coming and the places you keep; the [gallery](gallery.md); a room's threads, documents and files; Nora among them, with her state, her tools and her skills |
| **World** | the same threads as a [place](world.md), a ground for each room, with Nora at home in it |
| **Graph** | how it all hangs together: what happened, what Nora made of it and what she means to do, as one [picture](graph.md) along time |
| **Music** | what the group is listening to: one device plays it aloud, everyone adds to it ([music](music.md)) |
| **each [app](../api/callers.md#apps) that the instance names** | no page here: its name in the menu leads straight to it, in a new tab |
| **You** | your page in two views. The first is a profile of what Nora believes about you: facts by their [attribute](../cognition/claims.md#the-label), likes and habits, what is going on with its time and each matter's [parts](../cognition/claims.md#one-matter-one-situation) inside it, and guesses apart from them all. Each opens to its summary, her own note, how sure she is, the sources [you may see](../cognition/claims.md#disputes-deletion-and-decay), and what you can do about it. The second is yours to control: where she knows you, which is your accounts, and how the [first](../identity/linking.md#the-first-account) is claimed, one more of yours is [linked](../identity/linking.md#in-the-portal) or one is unlinked; how you get in, which is your signed-in devices, your passkeys, your authenticator app and the outside clients you allowed; and what she may do, which is social reading and [recognition](../media/recognition.md). Above both is your picture, a face worked out from your id until you choose its colour, shape, eyes and mouth. Whoever may see you sees it, and your colour is your line on the map |
| **Control panel** | for those allowed a management action, everything that administers this Nora, in an [area of its own](control-panel.md) |
| **Health** | whether each part of Nora works, for everyone signed in, with more of it for whoever may manage ([health](status.md)) |

A document and a file keep the address Nora gave for them, for as long as they are held: links
to them are already in people's chats. Nora's links name a document by its
[handle](../documents/lifecycle.md#links-and-reads); the page goes on to the one address every list
uses, so what a reader ticks is kept once.

**What belongs to a room is found from the room.** Its page shows the newest of its documents and of its
files, and leads to all of them, which are the lists of Documents narrowed to that room. Its files are those
[people sent there](../media/custody.md#files-people-sent) and those Nora made for it, one list in the order of
time that says of each whose it is. Files that people sent are listed for one room at a time, never for all.
Such a list is read a part at a time, and a part that was read and held nothing is never taken for its end.

**A file has a page of its own** in the frame, whoever it is from: its name, what it is, who made or sent it and
when, and a way to keep it. What its sender called it is shown as text, and stands in no address. A picture,
a sound and a film are shown there. What a browser could run is only ever given as a download, a PDF among
it, because one may hold a script. One that expired, was taken away or is not for this person says so in the same words.

The privacy and terms pages are fixed text that anyone
can read without signing in.

**Nora's own page is about somebody, and is no catalogue.** It shows, in this order, how she is and
what she does next for the one who looks; what she can do, in the few groups that people think in;
what she learned with the people here, under the rooms of the group she learned it in; what was written for her;
and the ways on to You and Health. One thread runs through all of it, from her rosette to those ways.
What she learned is told large, by when she does it, with a knot on the thread for each time it rests on.
A group and a skill that comes with Nora have the portal's own words. What a group is made of, and a
plugin's skill, are told in the words Nora serves, never by the name the code has for them. Nobody
reads her [doctrine](../agent/doctrine.md) here.

What she can do and what she learned are read apart, and each says for itself that it cannot be read or
that there is more than could be shown. What she learned is let go of with the rest of the graph when
less of it may be seen. No [notice](../api/conventions.md#live-changes) tells that she learned something
new, so a page that stays open reads it again now and then.

The [conversation](chat.md) with Nora is not a place. It opens over any of them
and knows which one it was opened from. [Documents](../documents/README.md) are
found from a thread, a room, a search or her message.

## Getting around

- **The menu** names every place the person may go to, and which of their groups is shown. On a phone it is behind one button at the
  thumb, which stands [in a bar](control-panel.md#on-a-phone) in the control panel. A group chosen on one page that shows a single one, Threads or Music, holds for the others as long as they
  are here. The control panel is left out only once Nora has answered that they look after nothing, and an app is there
  only once she has named it. Her name at the top leads to the [other agents](../system/README.md#instances) of the host, for whoever administers her, or for all where that is set.
- **Go to** finds a page, a person, a thread, a place, a room or a document by its name, and of people
  only those whom this person sees elsewhere too, each once. It sends nothing: words that match
  nothing can be put into the message to Nora, which its writer sends.
- **A page that opens takes the focus to its heading**, so a screen reader says where one is, and the
  first stop of the keyboard is a way past the menu. A page that only puts its own address right leaves
  the focus alone.
- **An old address leads on.** One of the portal that stood here before goes to where the thing is
  now, with a language in front or without. One that never was says so inside the frame.

## How a request reaches Nora

The browser calls [Nora's API](../api/README.md) directly, on the portal's own origin,
through its [public door](../api/callers.md#two-doors-one-api). The portal is one caller
among others: it has no route of its own, and a screen puts together what it reads.

- **Nora establishes the person herself**, from the session, on every request: the
  session is live, the identity is active, and what it may view or manage is asked of
  [access](../identity/access.md) then. Nothing in front of her is trusted to say who is
  asking, and an identity the browser names is ignored.
- **Reads go through the [query engine](../cognition/query-engine.md#authority)**
  under the member or subject authority, inside one unit.
- **Each read answers ok, nothing found or unavailable**, and a page shows which. Until it has
  answered, the page shows the shape of what is to come, so waiting is never taken for nothing.
  What cannot be read can be asked for again. A part that Nora has no route for is no fault: the
  page says in one quiet line that it cannot be shown yet, and offers nothing. A card, whose message
  says it all in words, and a search among names leave such a part out without a word.
- **Each act is an [operation](../api/conventions.md#operations)**: sending it twice does
  it once, and it ends in one of the closed outcomes. Tried again after no answer it is the same
  operation, and once it has ended the page reads again what it changed.
- **Live, without a second read path.** An open portal is sent
  [change notices](../api/conventions.md#live-changes): *that* something it may see has
  changed, never *what*. It then reads again, which checks access again.

## An empty page

A page that was read whole and holds nothing says what will stand on it and what brings it
there: a heading, a sentence and [a drawing of its own](../appearance/components.md#data-and-states).
On the first day that is all there is of her, so it is as finished as a full page. It is no
tour: nothing opens over the page, and nothing has to be put away. Threads, as the home, also
leads to the [conversation](chat.md#before-anything-was-said).

- It promises only what can be shown there: what Nora has no route for is not said to come.
- What a search leaves empty says that nothing matches.
- A list of which only a part was read is never called empty.

## Nothing reloads

The portal is one page that changes, never a series of pages that load.

- **Moving between places** keeps the frame, the conversation and each place's
  scroll position. What both views show, such as a thread's title, travels from one
  to the other.
- **A change arrives in place.** Only what changed is redrawn. While a page asks
  again, what it showed stays; it is never blanked, and no loading screen replaces it.
- **Nothing moves under a hand.** A change that would reorder a list, or push what
  the person is reading, is announced and waits until they ask for it or leave. What
  they are typing, their focus and their selection survive every change.
- **A person's own act shows at once** as being sent, and as recorded when it is. A
  refusal returns it to what it was, with the reason.
- **What they may no longer see goes at once.** Continuity never keeps it on screen.
- **The app opens from the device**, without waiting for the network. To whoever was last here the shape of the
  page stands at once, before the app itself has started, and says nothing of anybody. A newer version is taken on by itself in
  the same visit, with the next change of page or on coming back to one: address and place stay, and it waits
  while somebody writes, hears music, has a window open or would lose what only that page has.
- **The page somebody opened comes first.** What stands beside it is asked for once that page
  has what it shows, and a page is asked for as soon as somebody is on their way to it.

How it moves is [desk motion](../appearance/motion.md).

## What language it speaks

The portal's own words are in English, Traditional Chinese as Hong Kong writes it, and
Simplified Chinese. The device's own language decides until somebody chooses another, and that
choice belongs to the device. What people and Nora wrote is shown in the language it was written
in: the portal translates nobody.

## Whose clock it tells

Every hour, date and day in the portal is the group's own: it is told in the zone that
[the instance](../api/contracts.md) names, wherever the device is, so that a thread, a document
and a chat never give two times for one dinner. A list is parted, a day of the map or of Health
begins and an age in days is counted by that same calendar. An hour or a day that somebody
picks is meant there too.

- **Where the device's own clock shows another time**, one quiet line at the head of every page
  says whose times these are. Otherwise nothing is said. It is the instance's, and nobody's own.
- **Until the zone is known**, or when it cannot be read, times are the device's and nothing is
  claimed. Once it is known the page is corrected where it stands, and the device keeps it, so
  that the next visit starts right. It says nothing of anybody, and stays when they sign out.

## What stays on the device

The device keeps the app itself, what the person has typed but not sent, with
which record it is about and which words of hers it answers but never what either says, the names of the files chosen with it, what they
ticked on a [list](../documents/catalog.md) of hers, whether the [conversation](chat.md#where-it-is-open)
is open beside the page, which line of hers they last looked at, by its id alone, which sign-in code a tab waits for, never
the number it went to, which [platform's sign-in](sign-in.md#at-a-platforms-own-sign-in) a tab went to and the page to go back to until it comes back, the address at which [notices](chat.md) reach this browser, who was signed in last, which groups they are in, by their ids alone, so that a group's page is asked for without waiting for the list of rooms, that they were asked about their [face](gallery.md#what-a-person-can-do), and that they are about to write to her from their [first account](../identity/linking.md#the-first-account), by the id of that and until when. A [link code](../identity/linking.md), the code of a first account and an authenticator app's secret are on the page
alone, and never in an address, in the history or on the device. It keeps nothing Nora holds: offline, the portal says so rather than showing an old
copy as if it were current. A message written offline waits and is sent once, and
only by its author: what someone typed is held under their identity, and is neither
shown nor sent while anyone else is signed in. One that never left the device can be
taken back; one that got no answer cannot, because she may have it. One she would not take stays with its
writer, who sends it again or lets it go. Signing out discards all of it, after saying so
when something was not sent.

**The browser's own history holds no name and no words either.** A tab is called after the place
that is open, never after a person, a room or a thread. A document alone is called by its title,
because a saved print takes its name from there. How far down a page they were is there as a number, for
a phone that throws the page away. What a chat shows of a link says that it leads to the
portal, and nothing of what is behind it.

**Settings** hold what belongs to the device alone. How the portal looks on it is the device's and nobody's: its language, light or dark
and which dark, the map flat or standing, and whether the thread behind the pages moves. It says nothing about who chose it, so it
stays when they sign out. Another language, light or dark, or another dark, is taken up by every page that is open.

**Nothing opens before Nora has said who is signed in.** No page is drawn until then, and what she answers one
person is never held where the next could see it. What the page shows is asked for beside that question, for whoever
was last here, and no page gets it before she has said it is them; else it is let go of unread. She is asked again
whenever it may have changed: the network returned, the page was left and is looked at again, another open page
changed it, or a read was refused. Until she has answered, what is on screen stays, and nothing is read, sent or
done. When she cannot be asked, whoever was signed in last on the device finds their own unsent words and nothing of
hers, and nothing is sent until she has said who is there. Signing out and the sign-in page forget who that was, and
a change on one open page reaches the others.

## When a page breaks

The portal tells Nora of a **page fault**, at once and always. She takes it only from somebody signed in and
from the portal's own pages, so what breaks before signing in is not known of. She keeps none. If whoever
runs her has switched that on, she passes it to the error service that her own errors go to, Sentry, and
otherwise lets it go; it is off by default. The browser never meets that service.

- **Why through her.** Sent straight from the browser, a report would show the service where it comes from,
  which names a person better than anything in it. This way the service sees Nora alone, the
  portal keeps talking only to its own origin, and one switch in one place decides.
- **It is put together, never filtered.** It holds the kind of error from a list of the portal's own, how it
  was noticed, the file, line and column in the app's own code, the release, the page as its pattern without
  the record it shows, the browser and its version, the language, and whether the device was online. An
  error's own text is never in it, because it can quote what somebody wrote.
- **It names nobody**: it holds no person and no device. In a small group the browser and the language together
  may still point to somebody.
- **Nora sees the sign-in that comes with it**, as with every request. She uses it only to let the report in, and
  passes none of it on.
- **It costs the person nothing.** The same error is told once for each time the app is opened, and a few in
  all. The portal looks at no answer, one that cannot be sent is dropped, and nothing is kept on the device.
- **Counting and alerting are the service's.** No page shows them.

A vendor's package in the browser (`portal/src/reports.ts` stands in its place) collects widely and is then told
what to leave out, so a later version of it could send more.

## How long a page takes

Of each **page visit** the portal tells Nora afterwards how long the page took and what it asked for. It is told
and let in like a page fault, in patterns, routes, numbers and ids made up for the visit, and is a part of her
[traces](../obs/README.md#what-a-trace-carries) only where that is switched on. The page marks which of its
requests belong together; she alone decides which trace that is, so no page can join another. It loads no tracing package, and what is asked for after the page came to rest is not followed.

## Invariants

- The unit is the read boundary: a page reads one unit, and a person in two units
  sees two independent states ([boundaries](../cognition/boundaries.md)).
- What Nora has learned about a person's character is read by that person only. It
  is never another member's page, a manager's included.
- Another person's direct room is never shown, and neither is anything drawn
  from it.
- What a person changes through the portal is that person's own act, recorded as
  theirs. The portal writes nothing of its own judgement.
- Sign-in, consent, forgetting and management are drawn by code, never composed
  by Nora.
- A read that cannot be made is unavailable on the page, never an empty page that
  looks like nothing is held.

## Why this shape

- **Threads first, not chat.** People already have a chat with Nora. A second
  inbox would compete with it and show nothing new; what she holds open is
  visible nowhere else.
- **Pages from code.** A page that rearranges itself cannot be learned, waits on a
  model and costs a call per visit. Composition belongs where the content is new
  each time: her answer.
- **An app is led to, never framed.** It has a tab of its own, one press from the menu. Inside the portal's page it would
  need the headers that keep other sites out to let one in, and its keys, sound and whole screen would be on loan.
- **No server between the browser and Nora.** Everything but fixed legal text is behind sign-in, so
  there is no page to render for strangers, and a middle server would be a second
  place that decides who is asking. The file server only passes on what it is given.

## Subjects

| file | defines |
|---|---|
| [threads](threads.md) | what a thread is, who sees it, what a person can do to it |
| [chat](chat.md) | the conversation in the portal, asking about what is on screen, progress, notifications |
| [cards](cards.md) | the interactive part of a message: cards, offers, picks and drafts |
| [map](map.md) | where people are now, a past day's stays and trips, what is coming, live movement, who sees whom |
| [gallery](gallery.md) | the pictures a person may see, who and what is named in them, and putting a name right |
| [graph](graph.md) | what Nora holds as one picture along time, how a row is read in it, how one thing is told |
| [control panel](control-panel.md), [manage](manage.md) | administering an instance: its pages and who sees each; what was given to whom in a unit and how that is changed |
| [conventions](conventions.md) | how every page names, addresses and presents things |
| [health](status.md) | whether every part of Nora works, what a fault means for people, who sees how much of it, the last ninety days |
| [music](music.md) | the group's music: the device that plays, the remotes, whose song comes next, how it is drawn |
| [sign-in](sign-in.md), [strong proofs at the host](host-proofs.md) | ways in, the session, fresh proof, what happens when sign-in is down, and what only the host can do |
| [world](world.md) | open threads as a place, with Nora at home in it |
| [venue](venue.md) | singing together, aligned by song position |
| [sample](sample.md) | the web app with invented people and no Nora behind it |
