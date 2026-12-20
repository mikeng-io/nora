---
class: design
subject: "the map: where the people you share with are now, where a day went, and where what is coming will be"
owns:
  - map time: "the one moment the whole map shows: now, a minute of a past day, or a day ahead"
  - train ride on the map: "a ride worked out from stations, drawn along the rail line and never past the next station"
  - live movement: "a moving person drawn from received positions, always between two that arrived and never past the last"
area: web
links:
  - {to: docs/design/location/README.md, rel: uses}
  - {to: docs/design/presence/README.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/threads.md, rel: uses}
---

# Map

The map opens [Circle](README.md#places). It answers three questions in one place:
where people are, how a day went, and where the next thing happens. It is drawn by
code from the [map read](../location/README.md#the-map-read) and
[threads](threads.md), and holds nothing of its own.

## What it shows

| layer | read from | drawn as |
|---|---|---|
| **people now** | the current position of each person sharing with the viewer | their picture, with the age of the position |
| **stays** | computed stays | a place, from when to when, and who of those visible was there too |
| **trips** | computed trips | one line in the person's colour; a [train ride](#trains) is dotted along the rail line |
| **together** | computed co-locations and outings | who, where and when |
| **what is coming** | open threads with a place and a time | a pin that opens the thread; a place not settled yet shows each candidate as one |
| **a guess** | a forecast from the viewer's own routine | words marked as a guess on their own day, never a pin or a line; another person's is never shown |

**One time for everything.** The map shows one moment. Moving it through a past day
moves every person at once, and the list beneath says the same in words. Choosing a
day ahead shows only what is planned.

**One person's route at a time.** Choosing a person follows them while they move and
opens their day, newest first. Only then is their route drawn, up to the moment shown.
Everyone's routes are never drawn together.

## Who sees whom

- A person is on the map for a viewer who shares a location circle with them now, if one
  room meets all of this: both belong to it, location is enabled there, and the viewer
  is allowed [`view`](../identity/access.md) on it now. Being in the room is not enough.
  It is checked on every read, immediately before a position is released, and again for
  an open map whenever access, the roster or sharing changes.
- A past day is read through the audience [recorded for that time](../presence/README.md#using-presence)
  as well as the one now. Where no audience was recorded, the day is unavailable.
- Someone not sharing is listed as not sharing, without a last position. Someone
  who stops sharing leaves the open map at once, with their route: losing access is
  [itself a change](../api/conventions.md#live-changes), and it clears before the next read.
- Being together is shown only among people the viewer may see. That someone else was
  there is not said.
- A coordinate reaches only a signed-in viewer's own client, through the
  [map read](../location/README.md#the-map-read): the current position and the line of a
  trip. The portal keeps it only while the page is open. Nora's words and her context
  still name places and never carry one.
- The basemap is served from the portal's own origin, so no map provider learns where
  anyone is or who is looking.

## Live movement

When someone is moving, the map moves with them.

- **Each new position is announced and then read**, over the portal's
  [live connection](README.md#how-a-request-reaches-nora). The announcement names no
  person and no place.
- **The picture travels between received positions.** It runs one position behind the
  newest, so it glides through where the person was and never has to guess or jump back.
- **It stops where knowledge stops.** With no new position the picture rests at the last
  one, loses its pulse, and says how old it is. It is never driven on along the road; a
  [train](#trains) is the one exception, and goes no further than the next station.
- **After a gap it goes to the new position**, and the stretch nobody observed is left
  undrawn.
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
- **It moves on only when there is one next station.** The line and direction come from
  the stations the phone was seen at, never from where the person usually goes. Where
  lines share a track, or before a fork, it rests at the last station seen.
- **A position that may be shown always wins.** The picture goes to it, and if it does
  not fit the ride, the ride and its dotted line are withdrawn. A position too rough to
  show moves nothing by itself: it can only say which station the phone was seen at.

## When it cannot be read

If positions cannot be read, the people leave the map, each row says it cannot be
checked, and past days and plans stay as far as they can be read. An unreadable map is
never an empty one.

Everything on the map is also in the list beneath it, so nothing needs the map, a
pointer or colour to be understood. With reduced motion a person moves in one step.
