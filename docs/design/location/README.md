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
  - {to: docs/design/api/contracts.md, rel: uses}
---

# Location

Location answers questions about places and movement: where someone is or has been,
how to get somewhere, what a place is, and what the conditions are now. It reads, and
writes one thing: a place a person [saves](#place-resolution). People's positions come from [presence](../presence/README.md),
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
it returns the newest position the fold [admits](../presence/README.md#episodes-what-the-graph-records)
and the line of one chosen trip, and for each circle the viewer shares its saved places,
each with its own point. The fixes stay with the collector; nothing this read
returns is stored, enters a model's context or goes into an outside query.

## Place resolution

A household place is a named landmark, not a person's position. A name resolves
against operator and saved places first, within the room's permitted circle, and only
then against a public lookup. A name that is unknown or outside the circle falls
through to the public lookup without revealing that a guarded place exists.

A **saved place** belongs to one location circle. The provider holds some, which the
[collector](../presence/README.md#the-spatial-collector) refreshes; a person saves others
through [Nora's API](../api/contracts.md). Both are found by the same rule.

- **A person saves into a circle of theirs**, named by a room they are in where location is
  enabled: the circle that holds most of that room. Where two hold it alike, nothing is
  saved, because who would see it is not clear.
- **Only who saved a place may rename or remove it.** One the provider holds is changed at
  the provider. A removed place is gone from her own resolution in the same moment.
- **It names a place and nothing more.** It is never matched with a stay, so nobody renames
  or moves another person's home by saving one beside it, and of two places with one name
  the provider's comes first.
- **A home** is a saved place where the computed stays say a person lives. It is said to be
  somebody's only to a viewer they share with, and only while they share. A home learned
  where no place is saved is not shown as one.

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
