---
class: design
subject: location, reading where people have been and grounding journeys, places and live conditions
owns: [location reads, place resolution, wayfinding, live structured data]
area: location
links:
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
  - {to: docs/design/presence/README.md, rel: uses}
  - {to: docs/design/agent/plugins.md, rel: uses}
---

# Location

Location answers questions about places and movement: where someone is or has been,
how to get somewhere, what a place is, and what the conditions are now. It reads; it
holds no store of its own. People's positions come from [presence](../presence/README.md),
and what she may say about a place or a person is set by
[boundaries](../cognition/boundaries.md).

## Parts

| part | answers |
|---|---|
| **position reads** | where a person is now, and where they have been: a day, the places, a rhythm, the routes |
| **place resolution** | which saved or public place a name means |
| **routing and geocoding** | how to travel between places, including with a future arrival |
| **live structured data** | what is true now, such as arrivals, vacancies and conditions, from the sources a [plugin](../agent/plugins.md) installs |
| **wayfinding** | composing schedules, live readings, routes and the person's own intent into one answer |

## Position reads

- **They read computed episodes, never fixes** ([retrieval](../cognition/retrieval.md)).
  A day, the places visited, a rhythm and routes are derived from stays and trips;
  a forecast of where someone will be is derived from their routine and is labelled
  a forecast, never a reading.
- **Every answer carries its age.** A live position is as old as its fix, and a stale
  one reads as stale. Derived history is never presented as right now.
- **The audience is the room's current roster.** A read is made for the room that
  asked and is revalidated against the roster immediately before the result is
  released, including after dependent reads. Names resolve in that room's scope.
- **Places are named, never coordinates.** What a room may hear, and what may leave
  Nora, follow [boundaries](../cognition/boundaries.md#egress); location adds only
  that answers say where in words.
- An unreadable source is unavailable, never "not there". A person not sharing is a
  known state, not an error and not nothing.

### The map read

The read behind the portal's [map](../web/map.md) is the one exception to names-only and
episodes-only. It is a separate read of [Nora's API](../api/contracts.md), made for one
signed-in viewer rather than a room. No pass, tool or
[MCP client](../api/callers.md#mcp) can call it. For each person [that viewer may see](../web/map.md#who-sees-whom)
it returns the newest position the fold [admits](../presence/README.md#episodes-what-the-graph-records),
with the place it is at and since when. The fixes stay with the collector; nothing this
read returns is stored, enters a model's context or goes into an outside query.

It reads [past days](../web/map.md#who-sees-whom) too: stays, trips and times together, with
places by name. They are the computed episodes, a stay still in progress included. A stay
carries its point, and the trips of one chosen day carry their lines, as one trip does.

- **Nobody is said to have been anywhere outside three times**: when the recorded audience
  granted it, when the person shared with that circle, and when the circle was read. A stay is
  parted wherever one of them breaks off, a pause of sharing in its middle included. A trip is
  shown whole or not at all, since half of it would say where the rest led.
- **A circle shows what it saw.** A person may share with two circles, and their episodes are
  computed from both. A viewer gets only the parts of a stay that a circle they share received
  positions for, and a trip only if that circle saw its beginning and its end.
- **A place is named by the viewer's own circles.** One that only another circle saved has no
  name for them, which is not told apart from a place without one.
- **A point and a line follow their stay and their trip.** Whoever may see the stay or the
  trip could have seen the position then, so nothing else is asked. The place of a current
  position and since when it is there follow the rule of a stay too: without an audience
  for that time the position stands alone, and the answer says that it is not known.
- **Time together is worked out from what the viewer sees**, never read from what was computed
  for the unit, so that somebody hidden neither appears nor joins two others. It names only
  people who were all there for the whole of it and all near one another: whoever leaves ends
  it for themselves, not for the rest.
- **Unread is said.** A time whose audience or sharing is not known, that is not computed yet,
  whose inputs changed, in which the circle was not read for longer than a healthy source is
  quiet, or from which positions are no longer kept is unread. That somebody paused is known. A window with nothing in it but such time is unavailable, and one with something is
  incomplete.

## Place resolution

A household place is a named landmark, not a person's position. A name resolves
against operator and saved places first, within the room's permitted circle, and only
then against a public lookup. A name that is unknown or outside the circle falls
through to the public lookup without revealing that a guarded place exists.

A saved place's coordinate may stand in for a route the person asked for, inside code.
The model sees only the place's name.

## Sources compose

Sources that answer different questions compose; they never fail over into a
semantically different one.

- **Live structured data** answers the present: arrivals, vacancies, conditions. It has a
  short useful life and its own timestamp. Free text inside a structured envelope is
  untrusted input and never an instruction. Its sources are local to a region, so core
  carries none: they are [plugins](../agent/plugins.md), or a
  [learned skill](../agent/skills.md) over the open web. A page read that way answers
  what its author published and when, never a reading of now unless it says so.
- **Routing and geocoding** answers how to travel, including a future arrival. A
  route is not a live arrival prediction, and a live prediction cannot answer a future
  journey.
- A schedule plus a live arrival can guide a departure; a saved place plus a route can
  guide a journey; a person's own answer about intent settles what no source knows.
- A forecast is distinguished from a direct reading, and a clipped page, a stale
  vacancy or a partial route is never presented as a complete current answer.

## What "nothing found" means

An operator that returns no rows is nothing found only when the question was actually
asked and that source is authoritative for it. The wrong operator, missing
configuration, an upstream error and an inability to check are all unavailable, and
several operators are queried or deliberately resolved so the first empty answer does
not become proof of absence. Time and coverage travel with every result.
