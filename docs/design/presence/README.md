---
class: design
subject: presence sources, the spatial collector, its episodes and the shared presence head
owns: [spatial collector, episode emission, travel mode]
area: presence
links:
  - {to: docs/design/presence/digital-activity.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
---

# Presence

Presence is where people are and whether they are online, playing or listening.
[Observation](../cognition/observation.md#aggregates) defines the **presence head**,
folded per person from every source's latest items, with the source, time and health
of each part. This bundle owns the two sources that feed it: the spatial collector
and digital activity.

## The spatial collector

The collector is a separate process from the agent. It reads people's positions from
a provider at a cadence, and it alone uses the provider's
[credential](../system/connections.md#credentials) and is the only owner of raw position fixes. It asks the main process for that
when it starts and otherwise shares only a database with Nora, so once it runs either can be down without the other.

- **It records a change, not a repeat.** A fix is written only when a person's
  position advances; a phone that holds still is one fix, not one per poll. The fix
  keeps both the age of the position and the age of the observation, and what she
  reports is the position's age. It also keeps when the provider says its person came to
  that place.
- **Cadence is adaptive.** It reads often while anyone is moving, backs off while
  everyone is still, and backs off exponentially after a failure with a ceiling, so a
  rejected credential is never hammered.
- **Known states are not gaps.** Sharing off, no fix and a failed read are distinct
  records: each change in a member's sharing state, and a member a read stops
  listing, is kept beside the fixes; after a restart the first read is compared
  with the states last recorded, never with an empty memory. A failed read is never summed with a person
  having stopped sharing; it is the source being unhealthy, and an absence read
  through it proves nothing.
- **Each circle poll leaves a receipt** with the collector, even if no position
  changed. This supplies [source coverage](../cognition/observation.md#source-coverage).
  A running collector that has never succeeded reports a climbing age so it
  can be distinguished from a stopped collector.
- **Circles are selected explicitly** in deployment configuration. Each fix resolves
  its provider account to an identity, under the mutation boundary ([identity](../identity/identity.md)).
  An account that does not resolve is uncollected. A provider observation never
  registers an identity or grants access.
- **Current roster observations are volatile.** They expire and vanish on a source
  failure or a restart; historical fixes cannot restore them. They are served
  through an authenticated service-private read without credentials or coordinates,
  and a failed source supplies no file fallback.
- The provider's saved places are static landmarks refreshed on a slow schedule that never outpaces
  the back-off. Each saved place is its own place, with its own id and name, and is
  never merged with another, even one at the same spot in another circle; a stay
  belongs to the nearest of them that reaches it. A place a [person
  saved](../location/README.md#place-resolution) for their unit is none of these.
- A live read may ask the collector to refresh one person now. The collector paces
  that request against its own back-off, never past it.

## Episodes: what the graph records

Fixes run to thousands a day and stay with the collector. **Episode emission** folds
one person's fixes, in source-time order, into stays and the trips between them, and
emits each boundary it observes as a **presence event**: a stay began, a stay ended, a
trip began, a trip ended. A presence event is an observed
[item](../cognition/graph.md#five-kinds) of one presence source, recorded once when it
is emitted, with its person, its source time and the stay or trip it bounds. The stays
and trips themselves, and the co-locations and outings computed over them, are
computed episodes: [aggregates](../cognition/observation.md#aggregates), recomputed
by a rebuild, never items.

A presence event's arrival is its [presence-change stimulus](../cognition/observation.md#stimuli),
as any item's arrival is. It carries no room, so it wakes the unit's reflection pass
read through its home room, and only where that room may show the person's presence
([lineage](../cognition/boundaries.md)): a room without location sharing, or whose
roster cannot be read, closes the stimulus unread and counted, never as a failed pass.
Only presence events stimulate: a computed episode never does, so a co-location rides
as context in what that pass reads and never wakes one. History is the same items: a
rebuild emits the events of every stay and trip it recomputes at their source times,
once each. A history replay may read one only through the audience as it stood at its
source time; where that audience is not recorded, the event is reported as
unreconstructable, never admitted and never dropped unseen.

**How a stay and a trip are told apart.** Somebody is staying or moving, never both and never
neither.

- A stay begins once the positions of the last ten minutes or more lie in one small circle,
  and dates from the first of them.
- It ends when two positions in a row are elsewhere, and dates from the last one inside. One
  alone may be a stray reading. A phone at rest scatters, which lengthens a stay and does not
  move it.
- **Silence never ends a stay.** A phone at rest may report late, so a stay in progress lasts
  as long as nothing shows otherwise, and is known only until its newest position.
- **Nothing is joined across a long silence.** After half a day without a position nobody
  knows what happened in between: the next one closes what was in progress where it was last
  seen and begins afresh, and neither boundary is proved. A boundary first shown that long
  after it happened is recorded and is no presence change.
- A trip is the positions between two stays, however long it takes.
- A position that arrives after a newer one is counted and left out, so a finished stay or
  trip never changes.

These rules read one position at a time and nothing else, so a rebuild and the running fold
agree.

- A fix is never a graph row, an edge or a stimulus. The interval of fixes behind an
  episode is provenance in the collector's store, not an edge.
- A computed episode cites the presence events it rests on, so a read that reaches
  either reaches the other.
- Each unit a person is in has a copy of its own of their stays and trips, and of the places,
  hours and routes computed over them. Each is computed for the units the person is in now, from the
  stays that unit itself holds: nothing in it changes for what another unit holds or lacks. So a unit
  somebody has just joined learns their places from then on, until a rebuild gives it all of them.
  What a [unit that is off](../identity/resources.md) holds stays as it is, through a rebuild too.
- Each presence event references [source coverage](../cognition/observation.md#source-coverage)
  for its **proof interval**: from the last admitted fix
  before an arrival, or from a departure until the next admitted fix; a fix the fold does not admit never bounds it. The collector
  proves it from its own polls, before the event is placed in any unit. It is
  healthy only if the collector polled without failure or gap and the person stayed
  locatable across that whole interval; otherwise it is recorded but stimulates
  nothing, live or in replay. A stretch with no fix because the source was unhealthy,
  or the person stopped sharing, is not evidence that anyone arrived or left
  ([observation](../cognition/observation.md#stimuli)).
- Routines, co-locations and baselines are aggregates computed over episodes
  ([observation](../cognition/observation.md#aggregates)); where a person is going is
  a guess she writes from their routines, never presence.
- Raw fixes are never indexed, rendered to her or disclosed. Presence events and computed
  episodes are the read surface; the one exception is the portal's [map](../web/map.md#who-sees-whom),
  which draws an admitted current position, a stay's point and a trip's line through the
  [map read](../location/README.md#the-map-read). Neither carries a coordinate into model prose or an
  outside query ([boundaries](../cognition/boundaries.md#egress)).

## How someone travelled

A computed trip says how the person travelled: **driving**, **by train**, or **unknown**.
It is a property of a trip that episode emission already found, so it never begins, ends
or creates one. It is recomputed by a rebuild and keeps what it rests on.

- **A train ride is inferred, and is always marked as inferred.** Its positions lie along
  one line's track, they pass that line's stations in order, and the time between them
  fits the line's running time. If any of these fails it is not a ride.
- **The provider's driving flag does not decide it.** Providers flag many train rides as
  driving, so the track is tested first. Driving is that flag on a trip that is not a
  ride; without it the trip is unknown, never a best guess.
- A road beside a line passes the same stations. The distance from the track tells the
  two apart; where it cannot, the trip is unknown.
- A ride carries its line, the stations where it began and ended, and the stations where
  the phone was seen. A station passed unseen is not listed as seen.
- **A rough position may name a station and nothing else.** One the fold
  does not admit may say which station a trip passed; it never bounds a stay or a trip and
  is never shown as where someone is.
- Stations, the shape of each line and running times are static reference data from the
  operator and open map data, held by Nora and refreshed on a slow schedule. Nothing is
  asked of the operator because someone is travelling.

## Digital activity

Online status, play, listening, voice participation and platform milestones are
the digital half of presence, feeding the same per-person presence head without
ever being confused with physical location. Adaptive activity sources,
operational coverage, bounded session projection, timeline queries
(`activity_read` and `activity_query`) and wake admission are owned by
[digital activity](digital-activity.md).

## Using presence

A pass sees the head of each person it concerns in its floor, so a request can be
related to where they are without being asked to look. A claim about someone's state
is checked against live presence before it is spoken: a note saying someone is
unwell is not repeated aloud while they are mid-game. Presence is context for
judgement; it never forces speech.

A presence row is shown only through its audience: the room's location setting, its
roster and the location-sharing circles ([boundaries](../cognition/boundaries.md)).
That audience is recorded as it changes, so a past time can be read through it
([past time](../cognition/query-engine.md#past-time)).

- **The audience is the agent's, recorded before it is served.** Before serving
  them, the agent records the room settings it loads and who shares each selected
  circle, as the provider reports it and bindings resolve it, whenever either
  changes. One that is refused, or whose record fails, is not served and is retried; a roster read whose record fails is
  served as unavailable.
- The collector, analytics and the platform bridges load the same files but decide
  no audience, so their loads are not this record.
- A room's roster is recorded whenever a read sees a different membership or a
  member listed under different names. A roster that could not be read is recorded as
  unreadable, never as empty.
- A subject on a past clock (an eval, a replay) reads each room's members from this
  record as it stood at its clock; a room with no record by then is unavailable.
  For an eval database, the time before a room's first recorded roster is filled once
  from its speakers and marked rebuilt in the record; the block she reads is the same.
- A past-time read takes circles only from a recorded source: where the circles
  in force at τ were kept outside this record, they are unavailable.
- The record holds membership and settings only: never message content, and never a
  position.
