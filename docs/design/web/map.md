---
class: design
subject: "the map: where the people you share with are now, where a day went, where what is coming will be, and the places you keep"
owns:
  - map time: "the one moment the whole map shows: now, a minute of a past day, or a day ahead"
  - train ride on the map: "a ride worked out from stations, drawn along the rail line and never past the next station"
  - live movement: "a moving person drawn from received positions, always between two that arrived and never past the last"
area: web
links:
  - {to: docs/design/location/README.md, rel: uses}
  - {to: docs/design/agenda/README.md, rel: uses}
  - {to: docs/design/presence/README.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/threads.md, rel: uses}
---

# Map

The map opens [Circle](README.md#places). It answers four questions in one place:
where people are, how a day went, where the next thing happens, and which places the
people in it keep. It is drawn by code from the
[map read](../location/README.md#the-map-read) and [threads](threads.md), and holds
nothing of its own.

**Each layer is read by itself.** One that is late, that fails or that Nora does not serve
leaves the others standing, and the ground needs none of them. A layer that is not served
is not drawn, and neither is what would only act on it; one quiet line names what is missing.

## What it shows

| layer | read from | drawn as |
|---|---|---|
| **people now** | the current position of each person sharing with the viewer | their picture, with the age of the position; at the edge of the map, on the side they are on, when they are out of view: there the picture alone, without words |
| **stays** | computed stays | a place, from when to when, and who of those visible was there too |
| **trips** | computed trips | one line in the person's colour; a [train ride](#trains) is dotted along the rail line |
| **together** | [times together](../location/README.md#the-map-read) among those visible | who, where and when; at that moment one outline holds their pictures and one pulse is theirs. Being near each other is not being together, so others only stand side by side |
| **events** | open threads whose [event](../agenda/README.md#an-event) is coming, or a plan's own day | a flag at the place, which opens who asked for it, when, and what each person answered; a place not settled yet has a flag at each candidate. One with no place the viewer may see on the map is in the list alone |
| **places** | homes and other [saved places](../location/README.md#place-resolution) | a mark for what it is. While somebody is there it is lit: their pictures stand on it as one group, and under it are its name, theirs and how long each has been there. It opens who saved it, who may see it and what happens there. Of one that a person saved it says who is there now, and nothing of the days gone by, which do not name it |
| **a guess** | a forecast from the viewer's own routine | words marked as a guess on their own day, never a pin or a line; another person's is never shown |

**It opens on most of the people.** It opens on the area the instance chose, framed on the
people in it inside what the page leaves free. A few who are far off, a third at most, stand at
the edge until everyone is asked for, where the rest can be seen from much nearer then. The
ground a place covers is drawn quietly, and more so the nearer one is.

**Words give way to faces.** No card covers a face or another card, and none is cut off by the
edge. Where there is no room for one the picture stands alone, and a press on it brings its words.

**One time for everything.** The map shows one moment. Moving it through a past day
moves every person at once, and the list says the same in words; a past day can also
be played. A day runs from midnight to midnight, and any day can be opened back to the first
whose positions are all still kept; only the one opened is read. Choosing a day ahead shows only what is planned. The light on the city
follows the same moment.

**The page of a person sums their days**, a week or thirty: at home, at other places, on the way, where
and with whom, over what the viewer may see of it. Where no home is known the time is told as at a
place, never as out.

**What was not observed stays empty.** Before the first record of a day, and between two
that nothing joins, nobody stands anywhere, and the list says that they were not seen. On a
trip a picture goes from one received position to the next; over a longer quiet than is usual
on the way it stands at the last one, and that stretch of the route is not drawn unless one
[train ride](#trains) fits it. Where
somebody is now and since when is told with their position, because the record of a day runs
behind it: it says how long they have been there, counted up by the shared clock, or that it is at least so long where the beginning is not known. An old position counts up no more and says when it was last seen. The stay that the position is in goes on up to it, and any other has ended where the
record ends it. Of one that could not be told the page says only when they were last seen
there. Wherever the portal says where somebody is, it says how old that is.

**One person's route at a time.** Choosing a person follows them while they move and
opens their day, newest first, and under it how they [spent the last days](../location/README.md#the-map-read). Only then is their route drawn, up to the moment shown.
Everyone's routes are never drawn together: that is a rule of the page, which is given
the lines of the whole day.

**The ground is drawn in one of two ways**, chosen on the device: from straight above,
or standing up with its buildings and hills. What lies on it is the same in both. Around
the city an instance chose there are streets, buildings and hills; beyond it only
the outline of the world, and the map says so where streets would be expected.

**Each kind can be hidden.** People, events and places are shown or hidden by the viewer,
for that viewer. A kind hidden from the map is hidden from its list too, and the switch
says so.

**Everything on it has an address.** A person, an event, a place and a moment can each be
opened by a link, so an answer of Nora's can open the map at what it says.

## Who sees whom

- [Clearance](../system/read-path.md#four-clearances) decides it, as in the viewer's private chat
  with Nora: a person who shares where they are is on the map for whoever is in a group with
  them where location is on. It is asked on every read, again immediately before a position is
  released, and for an open map whenever access, the roster or sharing changes.
- A past day follows the people of now too: whoever joined the group since sees it, and whoever
  left does not.
- Where the viewer is and was themselves is always theirs to see.
- Someone not sharing is listed as not sharing, without a last position. Someone
  who stops sharing leaves the open map at once, with their route: losing access is
  [itself a change](../api/conventions.md#live-changes), and it clears before the next read.
- Being together is shown only among people the viewer may see, all of whom one of the viewer's
  groups with location on holds. That someone else was there is not said.
- A coordinate reaches a signed-in viewer's own client, through the
  [map read](../location/README.md#the-map-read): the current position, the point
  of a stay, the line of a trip and the point of a saved place. The portal keeps it only while
  the page is open. Beside that, Nora is given the point of a spot without a name when the viewer
  asks her in [their own web chat](../location/README.md#position-reads), to look its street up.
  Her words name places and never carry one.
- The basemap is served from the portal's own origin, so no map provider learns where
  anyone is or who is looking.
  What was read of it stays on the device, so that it is there at once the next time, and goes when
  somebody signs out, since it shows where they looked.
- A place somebody saved is shown to everybody in its unit. One the provider holds is shown to the
  people of its circle and to whoever is in a group of the unit where location is on. Whose home it
  is [is told to fewer](../location/README.md#place-resolution). None of it is shown to anybody else.
  What an event says of a place outside the viewer's reach is its name alone, as
  [its thread](threads.md#who-sees-a-thread) does.

## Answering and adding

The map is where some things are easiest to say. It adds no way of recording them.

- **An invitation is an [offer](cards.md#offers)** with fixed options: going, maybe,
  can't. The answer is a pick, shown at once wherever the event is.
- **Adding an event is asking Nora.** The person moves the city under a pin, says what
  and when and whom to ask, and that goes to her as their message. She reads words and no
  pin, so a spot without a known place is told by what the person calls it and how far it is
  from a place she knows: one that the unit saved, or one that the circle of the room asked in keeps. Her answer comes in the conversation, and the page promises nothing
  beyond it. She holds the event as an intention and puts the invitation to the people named,
  so it is a thread like any other and she follows it up.
- **Saving a place is the person's own act.** Code records it as a
  [saved place](../location/README.md#place-resolution) with its name, its unit and who
  saved it. The page says that everybody in the unit sees it before they save it. Only they
  can rename it, and only they can remove it, for everyone, while they belong to the unit. Once
  they have left, anybody in the unit can remove it and nobody can rename it. One that no person
  saved is told by the room that keeps it.

## Live movement

When someone is moving, the map moves with them.

- **Each new position is announced and then read**, over the portal's
  [live connection](README.md#how-a-request-reaches-nora). The announcement names no
  person and no place.
- **The picture travels between received positions.** It goes from one to the next as fast
  as the person did, about one usual wait behind the newest, so that the next is there
  before it comes to the last. The usual wait is learned from what arrives, and it is one
  for everyone: people who travel together are shown at the same moment. It is never more
  than a minute and a half behind; a longer wait is played in that time.
- **It moves gently.** It catches up or falls back by a slightly different pace and not by
  a jump, eases to a stand and sets off softly, and cuts a corner by a few metres.
- **It stops where knowledge stops.** With no new position the picture rests at the last
  one, loses its pulse, and says how old it is. That age is always the newest position's,
  not that of the moment drawn. It is never driven on along the road; a
  [train](#trains) is the one exception, and goes no further than the next station.
- **After a gap it goes to the new position at once**, and the stretch nobody observed is
  left undrawn. So it does when the page is opened or looked at again, over a distance that
  nobody can have travelled, and wherever movement is turned off.
- **Only an open map asks for this.** With the page hidden the connection closes.
  Watching does not make the [collector](../presence/README.md#the-spatial-collector)
  read more often: its cadence follows movement, not viewers.
- It says that someone is driving. It does not show how fast.

How often a position arrives is set by the person's phone and its provider. The map
shows that age; it does not hide it.

## Trains

A ride uses the same provider positions as any trip. In a tunnel they arrive further
apart, so a ride is seen at most of its stations and
[worked out](../presence/README.md#how-someone-travelled) between them.

- **It is drawn as a train.** The person moves along the rail line, runs between
  stations and stands at each one, with a train badge, a broken ring and a dotted line.
- **It always says probably**: «Probably on the train, seen at» a station, and how long
  ago. The row of a finished ride says the same.
- **It waits at the next station.** Between two stations the picture is an estimate from
  the line's running time. It goes no further than the next station until the phone is
  seen again, and after the longest normal gap it rests like any other lost position.
- **A silent stretch of a past trip can show the ride it probably was.** The
  [map read](../location/README.md#the-map-read) gives it apart from the positions, once they
  were seen again. It is a broken line in the railway line's own colour, and the list says
  «Probably on» that line, from which station to which where those have a name in the
  reader's language. The picture stays at the last position
  all the while, and nobody counts as together with somebody or at a place on it.
- **It moves on only when there is one next station.** The line and direction come from
  the stations the phone was seen at, never from where the person usually goes. Where
  lines share a track, or before a fork, it rests at the last station seen.
- **A position that may be shown always wins.** The picture goes to it, and if it does
  not fit the ride, the ride and its dotted line are withdrawn. A position too rough to
  show moves nothing by itself: it can only say which station the phone was seen at.

## When it cannot be read

Where people are comes from their positions alone. The record of the day is followed no
further than the newest one, alone or together, so nobody is placed today before a first
position is read or without one. Someone of whom it cannot be told whether they share is
on no day at all.

If positions cannot be read, or stop coming for whatever reason, the people leave the map,
each row says it cannot be checked, and past days and plans stay as far as they can be
read. That nobody is at a place is said only when everyone who shares can be placed at the
moment shown. An
unreadable map is never an empty one, and a day read only in part says so. A link to somebody
or something that is not on the viewer's map says that, alike for what is gone and for what
they may not see.

Everything on the map is also in the list beside it, so nothing needs the map, a
pointer or colour to be understood. With reduced motion a person moves in one step.
