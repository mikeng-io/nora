---
class: design
subject: "adaptive digital activity sources, operational head and coverage, bounded sessions, timeline queries and reflection admission"
owns:
  - digital activity: "online status, play, listening, voice and discrete platform milestones observed across adaptive activity sources, folded into a live head, bounded sessions and timeline queries"
  - activity source: "a push or pull intake adapter for one digital platform that emits normalized observations and operational coverage without adding graph kinds or tools"
area: presence
links:
  - {to: docs/design/presence/README.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/wake-policy.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Digital activity

Online status, play, listening, voice participation and platform milestones are
the digital half of presence, composed into the shared per-person presence head
alongside spatial presence and governed by the same evidence rules, never
confused with physical location.

Digital platforms produce **two fundamentally different shapes of signal**:

| shape | examples | dynamics | treatment |
|---|---|---|---|
| **continuous state and sessions** | online/away/idle/offline, custom status text, playing a game, listening to music, being in a voice channel | high-frequency, mutable, prone to flapping and short disconnects | operational live head and coverage outside the graph; folded through hysteresis into bounded session boundary items and session aggregates |
| **discrete milestones** | unlocking an achievement, first play of a title, acquiring or reviewing a game | low-frequency, platform-identified, immutable events | deduplicated, bounded activity items admitted through the canonical emission policy |

Treating continuous mutable state as discrete items — or registering repeated
poll receipts in the Cognitive Graph — floods the registry, embedding index and
reflection loop without adding understanding.

## Three-layer adaptive architecture

### 1. Operational intake (outside the Cognitive Graph)

Every digital platform (game launchers, chat presence, music services) connects
through one **activity source** contract supporting both pull pollers and push
event streams.

- **Normalized observation.** Each adapter translates platform payloads into a
  single typed observation: source identity, resolved person identity through
  the shared identity index ([identity](../identity/identity.md)), explicit
  visibility/coverage state (`observed`, `private_hidden`, `unavailable`,
  `not_linked`), unflattened availability (`online`, `away`, `dnd`, `offline`,
  `unknown`), a closed continuous-activity vocabulary (playing, listening,
  streaming, voice, custom status) and optional discrete milestones.
- **Honest states.** **Away is never flattened to online.** A profile that
  withholds what someone is playing is `private_hidden`, never offline and never
  "not playing". Voice-channel membership is a narrow fact, never the meaning of
  online. An unreadable source is `unavailable`, never `nothing_found`; a person
  with no linked account on that source is `not_linked`, never guessed.
- **Operational storage only.** Raw poll receipts, connection transitions and
  short-lived debounce buffers stay in operational storage outside the graph —
  one canonical record per reading, never multiplied per unit, never given a
  graph identity, never embedded and never sent directly to a model. A round records
  once whether its source answered, whatever it said of an account, for the
  [status read](../web/status.md) alone: that is no source coverage. Each poll or stream transition feeds operational
  source coverage (distinct from legacy graph-registered health rows) so a quiet
  source and a disconnected source remain distinguishable.
- **Operational live head.** An operational per-person, per-source current head
  holds the latest observation, observation time and source health. The shared
  [presence head](../cognition/observation.md#aggregates) composes this
  operational digital state with spatial state, serving live reads and
  pass-floor context without writing graph items for repeated polls or status
  flaps.

### 2. Generic graph projection (one item family, one aggregate family)

Only settled, semantically meaningful changes cross from operational intake into
the Cognitive Graph — through one generic activity-event item family and one
generic activity-session aggregate family, never per-platform tables:

- **Repeat and heartbeat suppression.** Polling "still playing" or "still
  online" updates operational coverage and live-head freshness only; it never
  appends a graph item.
- **Availability never enters the graph as items.** Availability transitions
  update the operational live head (and optional periodic rollups), never
  individual graph rows or stimuli. Mutable custom-status text is likewise
  treated as continuous state and never emits unbounded graph rows on rapid
  edits; only a settled change admitted by policy may project.
- **Hysteresis, minimum duration and coalescing.** A continuous activity must
  hold past its minimum settle and duration floor to emit bounded session-start
  and session-end items, and brief drops inside the coalescing gap merge into
  one continuous session. Rapid track changes in a listening stream fold into a
  listening session rather than one item per track.
- **Trusted milestone identity and bounded admission.** Every discrete
  milestone requires a platform-authoritative immutable event identity,
  idempotent deduplication at intake (tolerating duplicate delivery and
  out-of-order observations) and bounded per-person, per-window admission so
  noisy or user-manipulated milestone bursts cannot bloat storage or pending
  stimuli.
- **Computed episodes and co-activity.** An activity-session aggregate cites
  its bounding event items and carries an operational source-coverage reference
  for its proof interval, so an outage during a session never reads as an early
  end or absence. A generic co-activity rollup derives overlapping play or voice
  sessions across unit members (parallel to spatial co-location).
- **Cross-source reconciliation.** When two sources observe the same person
  playing the same title (for example, a game platform and chat rich presence),
  each item retains its own source provenance while the live head and session
  aggregate reconcile them onto the same activity and link the shared entity via
  `about` edges.
- **Bounded indexing.** Activity history is answered primarily by keyed
  person-and-time lookups and entity `about` edges; only settled sessions and
  milestones enter retrieval surfaces, never raw samples or heartbeats.

### 3. Reflection admission

Digital activity enters the reflection loop exclusively through the canonical
[wake policy](../cognition/wake-policy.md):

- Availability flips carry the `ignore` disposition.
- Routine solo session starts default to `record-only`, promoting to `ordinary`
  only on closed structural predicates (novel title over a lookback window,
  multi-person co-activity in the unit, or binding to an open intention or
  watch) — never to `urgent`.
- Settled session endings (meeting minimum duration) and bounded discrete
  milestones default to `ordinary` non-urgent stimuli, bounded by per-source
  quiet window, source cooldown and daily wake cap.
- High-chatter streams (such as background music listening) may be configured as
  `ride_along` so they enrich the next wake without triggering one alone.

## Read, query and confidentiality contract

Digital activity exposes a fixed canonical tool surface regardless of how many
platforms are connected, paired cleanly with Cognitive Graph retrieval:

| tool | answers | time semantics | backing |
|---|---|---|---|
| **`activity_read`** | what one person, or everybody of the unit, is doing **right now** across all wired sources | live | operational live head (with optional paced refresh), per-source health and visibility preserved |
| **`activity_query`** | what one person, or everybody of the unit, was doing at a **timestamp or time range** — complete chronological timeline | historical | activity-session aggregates, discrete milestone items and operational source coverage over the requested window |
| **`graph_search` / `graph_read`** | broader memory, patterns, claims, intentions and entity neighbourhoods (for example, play sessions and conversations about a game) | historical | Cognitive Graph retrieval ([retrieval](../cognition/retrieval.md)) |

**Scoped resolution and disclosure rules**

- **Resolve within scope on every surface.** `activity_read`, `activity_query`,
  pass-floor presence assembly, co-activity rollups, graph retrieval and
  operational source-coverage reads all resolve identities **within the invoking
  room, unit or direct room first** ([boundaries](../cognition/boundaries.md#scope)),
  never globally before filtering.
- **No identity-linkage oracle.** Asking about an outsider or nonexistent
  person returns identical `nothing_found` before any source-specific status is
  inspected or disclosed. Source states (`not_linked`, `private_hidden`,
  `unavailable`) appear only for resolved, authorised subjects within the
  caller's scope.
- **Room and DM boundaries.** What was played is [the unit's](../principles.md#who-may-know-what), and
  no location switch applies to it. What somebody plays now, and a remembered session, alone or
  together, are told wherever everybody is known and in the unit, a private chat included, and
  nowhere while a guest is there; whose it is need not be there. The pass-floor context is
  stricter: it names only who is in the reading room, for it says what those present are doing.
- **A person reads it on a page too**, as `activity` of [`presence`](../api/contracts.md#who-owns-what),
  now or in a window of the past: what their private chat with Nora may tell, one unit at a time, asked again
  before it is released. A page is stricter in one thing: it does not tell apart who hides
  something, who has no linked account and whom nobody could read. Each is left out, and the answer
  says that it is not complete, or is unavailable where nothing could be told of anybody asked about.
- **Explicit coverage on timeline queries.** `activity_query` reports per-source
  coverage across the queried interval so an uncollected window or collector
  outage reads as `partial` or `unavailable`, never as "did nothing".
- **Live is never history.** `activity_read` answers the present instant only;
  past questions always route through `activity_query` or graph retrieval.

## Onboarding a new platform

Adding a new digital activity platform (such as another game launcher, console
network or music service) requires only three additions:

1. an account mapping key in the shared identity index;
2. one `activity source` adapter emitting normalized observations and
   operational coverage;
3. configuration enabling the source (inheriting default emission and wake rules
   unless overridden).

It requires **zero** new graph tables, **zero** new stimulus kinds, **zero**
changes to the reflection loop and **zero** new tools.

## Why this shape

- **Operational head + bounded graph sessions**: mirrors the spatial collector's
  separation between high-frequency raw fixes and bounded episode items,
  eliminating telemetry bloat and per-unit row multiplication by construction.
- **Separate `activity_query` beside `graph_search`**: mirrors `location_query`
  beside `graph_search` — semantic retrieval is ranked and bounded, whereas
  point-in-time questions need an unranked, complete chronological slice with
  explicit per-source coverage.
- **Closed observation vocabulary over platform-specific schemas**: lets
  reconciliation, co-activity rollups, wake policy and tools operate uniformly
  across every current and future platform.

**The reading that would reopen this**: a digital activity source carries rich
authored media or threaded conversation that behaves like a social post rather
than a session or milestone; that source belongs to the [social](../social/README.md)
stream instead.
