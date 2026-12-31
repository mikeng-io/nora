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
writes one thing: a place a person [saves](#place-resolution). People's positions come from
[presence](../presence/README.md), and what she may say about a place or a person is set by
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
- **A person's own web chat and their map give one answer.** Their [portal room](../identity/direct-messages.md#the-portal-room)
  has one reader, whose [clearance](../system/read-path.md#four-clearances) is asked anew for each
  answer, as [their map](../web/map.md#who-sees-whom) asks it. Whoever they may not know the place of
  reads as somebody unknown, and the usual places, hours and routes told there are the person's own
  alone: what is usual says where somebody will be when nobody is told. A note that rests on where people were is told there by the
  same [principle](../principles.md#what-may-cross-and-only-when-somebody-asks), so the map, the answer and the note agree
  on everybody else, and where they were themselves is always theirs to hear. What was told stays in it, as
  [everything said there](../cognition/boundaries.md#scope) does.

### The map read

The read behind the portal's [map](../web/map.md) is the one exception to names-only and
episodes-only. It is a separate read of [Nora's API](../api/contracts.md), made for one
signed-in viewer rather than a room. No [MCP client](../api/callers.md#mcp) can call it, and
Nora only for the viewer themself, in [their own web chat](#position-reads). For each person [that viewer may see](../web/map.md#who-sees-whom)
it returns the newest position the fold [admits](../presence/README.md#episodes-what-the-graph-records),
with the place it is at and since when, and the [saved places](#place-resolution) that viewer may
know, each with its own point. The fixes stay with the collector, and
nothing this read returns is stored. In that chat she is told the place by name, and only the
point of one without a name, to look its street up; an answer never carries it.

It reads [past days](../web/map.md#who-sees-whom) too: stays, trips and times together, with
places by name. They are the computed episodes, a stay still in progress included. A stay
carries its point, and the trips of one chosen day carry their lines, as one trip does.

- **Nobody is said to have been anywhere outside two times**: when the person shared with that
  circle, and when the circle was read. Who may see it is asked of now alone. A stay is
  parted wherever one of them breaks off, a pause of sharing in its middle included. A trip is
  shown whole or not at all, since half of it would say where the rest led.
- **Only a gap in Nora's own records leaves a stay whole.** Where up to two hours of them are
  missing, because the circle was not read, whoever stays at one place before and after and is not
  known to have paused is said to have stayed there. The answer is incomplete all the same. A time
  known not to have been shared is never bridged.
- **A circle shows what it saw.** A person may share with two circles, and their episodes are
  computed from both. Only the parts of a stay are told that a circle received positions for while
  the person shared with it, and a trip only if one circle saw its beginning and its end.
- **A place is named by the circles its person shares with.** One that only another circle saved has
  no name there, which is not told apart from a place without one.
- **Which place somebody is at has one rule.** It is the nearest saved place the viewer may
  know, whose radius holds the position, as it is for Nora's own answer to
  where somebody is; or else the place of the stay the position is in. Whoever drives is at none.
  The portal draws what this says and measures nothing itself.
- **Since when is a time or at least a time.** Where the time right before it cannot be told, for
  whatever reason, the answer says that they may have been there already. It is read off what may
  be told alone, so a stay that began while somebody did not share is not given away. The provider
  tells with a position when its person came to that place. Where that is earlier than what Nora
  saw, and she saw them stay nowhere else since, it is the beginning; it too goes back no further
  than the last time that is known not to have been shared.
- **A point and a line follow their stay and their trip.** Whoever may see the stay or the
  trip could have seen the position then, so nothing else is asked. The place of a current
  position and since when it is there follow the rule of a stay too: where it is not known whether
  that time was shared the position stands alone, and the answer says so.
- **A gap is told, and never why.** Where half an hour or more lies between two of somebody's
  stays and trips that a viewer is told, the later one says since when they were not seen. That
  is read off the two alone, whatever lay between: a quiet phone, a pause, a time that was not
  read, or a position that only another circle received.
- **A ride may be guessed, and is never a position.** Where a finished trip was silent and one
  railway ride fits its two ends, its time and how the person went before and after, and no other
  ride does, the trip carries that ride beside its line. It says that it is a guess, of which kind
  and between which two received positions; its stations and its track have no times. Everything
  else stays a gap, and so does the time of somebody who has not been seen again. The guess is
  worked out for each answer from lines that a [plugin](../agent/plugins.md) brings, on this
  instance alone: it is not stored, changes no stay, trip or presence event, and reaches no
  model. Whoever may see the trip may see it, and nobody else.
- **Time together is worked out from what the viewer sees**, never read from what was computed
  for the unit, so that somebody hidden neither appears nor joins two others. It names only
  people who were all there for the whole of it and all near one another: whoever leaves ends
  it for themselves, not for the rest.
- **Statistics are sums of what the viewer sees.** How long somebody was at each place, at home,
  out and on the way, their trips, their longest stay, when they usually come and go, and whom they
  were with are worked out for each answer from the same stays, trips and times together, each
  counted once however many copies are kept. Nothing of it is stored. An hour is called usual from
  three days on, and what is not known is left out, never told as nought.
- **Unread is said.** A time whose sharing is not known, that is not computed yet,
  whose inputs changed, in which the circle was not read for longer than a healthy source is
  quiet, or from which positions are no longer kept is unread. That somebody paused is known. A
  window with such time in it is incomplete, also where nothing else is in it: one phone without
  signal is ordinary and no fault. It is unavailable where nobody asked about could be told
  anything of it.

## Place resolution

A saved place is a named landmark, not a person's position. There are two kinds, and they
never stand in for each other.

- **The provider's place** belongs to one location circle. The
  [collector](../presence/README.md#the-spatial-collector) refreshes it, and it is changed at
  the provider. A name resolves against the operator's and the provider's places first, where
  location is on and the unit's places are open to everybody in the conversation.
- **A person's place** belongs to a unit. Whoever belongs to the unit saves one there through
  [Nora's API](../api/contracts.md), and everybody in it sees its name, note, point and who
  saved it, whether or not they share where they are. Nobody outside the unit learns that it
  exists. Nora finds it in the unit's conversations: in a room or a direct chat whose
  conversation belongs to that unit, and in no other.

A name neither holds goes to a public lookup, and so does one that is outside the circle or the
unit, without revealing that a guarded place exists.

- **The operator's and the provider's name always wins.** A person's place is found only under a
  name that none of the places permitted in the room holds, and under none while those cannot be
  read. A name found that way never goes to a public lookup, and nor does the name of a place of the
  unit while Nora cannot tell who is listening: it could not be looked up. Two people's places of one
  unit never have one name, written in any case: the second is refused.
- **Only who saved a place may rename or remove it.** Once they no longer belong to the unit,
  anybody in the unit may remove it and nobody may rename it. A removed place is gone from
  Nora's own resolution in the same moment.
- **A person's place names a place and nothing more.** No stay is matched with it, so it is
  nobody's home and moves none. What Nora works out from positions stays behind the circles:
  that somebody lives there is not told with it, and nothing about it hints that more is known.
- **A home** is a provider's place where the computed stays say a person lives. One they have not slept at
  for two weeks is their home no more once they sleep at another. It is said to be
  somebody's only to a viewer they share with, and only while they share: it is where they are every
  night, and they told it to those they share with and not to a whole group. An open map learns
  within seconds that somebody left the circle. That they only paused sharing it learns when it
  reads the places again, at the latest when its change stream is renewed, within the hour. A
  home learned where no place is saved is not shown as one.

A saved place's coordinate may stand in for a route the person asked for, inside code.
The model sees only the place's name.

**The place of a plan** that nobody saved is looked up by itself, as upkeep after the pass that wrote
it. What goes out is the place and its town as the writer gave them, never who goes, when, or whose
plan it is, and nothing that names somebody the unit knows. One place that fits gives the plan a point,
shown as found by Nora to whoever may see the plan. None, or several that fit, give none, and the name
stands alone. A name is looked up again only when the plan says another.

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
