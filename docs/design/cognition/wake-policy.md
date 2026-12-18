---
class: design
subject: "canonical intake emission and per-source wake policy for reflection passes"
owns:
  - emission policy: "the deterministic intake rule that assigns every observed source event a closed disposition (ignore, record-only, ride-along, ordinary or urgent) before any stimulus is written"
  - source wake rule: "the per-source wake cadence, batching, cooldown and daily cap resolved by longest-prefix match inside the wake evaluator"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/execution.md, rel: uses}
---

# Wake policy

Every source observes at its own rhythm: a chat room settles in minutes, a
social feed arrives in story bursts, a digital activity source produces hours-long
sessions beside noisy availability flips, and a collector poll repeats without
changing state. One flat wake rule across every source either delays quiet
single-event sources until a full sweep or wakes reflection on chatter.

Wake admission is therefore governed by one **canonical two-stage policy
engine** — pure, declarative and deterministic — shared identically by live
intake, the live wake evaluator and historical replay (`nora.memory.domain.wake`).
No adapter, collector or poller decides its own wake logic privately.

## Stage 1: emission policy (intake gate)

Before any observed change writes a stimulus, code resolves its
`(source, platform, event_kind)` through the **emission policy** to one of five
closed dispositions:

| disposition | enters graph | emits stimulus | wakes reflection alone | typical inputs |
|---|---|---|---|---|
| **ignore** | no (stays operational) | no | no | collector polls, raw position fixes, availability flaps (online, away, idle, offline) |
| **record-only** | yes | no | no | routine solo activity start, low-signal metadata updates |
| **ride-along** | yes | yes (marked ride-along) | no | baseline crossings, routine listening sessions when configured not to wake alone |
| **ordinary** | yes | yes (non-urgent) | yes, under its source wake rule | settled play or voice sessions, discrete milestones, recorded social items, ordinary room messages |
| **urgent** | yes | yes (urgent) | yes, under the short cue quiet period | structural urgency only: direct messages, mentions, replies to Nora, unresolved non-called leftovers |

**Deterministic structural predicates.** An emission rule may refine a
disposition using only closed structural facts that hold across languages and
replay — never model judgement:

- **minimum duration**: a bounded session shorter than its floor downgrades to
  record-only or ignore, preventing alt-tab flickers from entering the wake
  queue;
- **coalescing gap**: brief disconnects or pauses inside the gap fold into one
  session rather than emitting separate boundary events;
- **structural promotion**: a record-only event may promote to ordinary when a
  closed predicate holds — novelty over a configured lookback window (such as
  a person's first play of a game in that window), multi-person co-activity
  inside the unit, or a structural binding to an open intention or watch.

**Rules**

- **Fail-closed default.** Any undeclared `(source, platform, event_kind)`
  defaults to record-only for graph events and ignore for operational telemetry,
  never to unbounded ordinary waking. Onboarding a new platform cannot cause a
  wake storm by omission.
- **Urgency stays structural.** Passive feeds and digital activity sources
  never receive the urgent disposition ([observation](observation.md#stimuli)).
- **Operational telemetry stays outside the graph.** An ignored reading never
  receives a graph identity, registry entry, edge, search index entry or
  stimulus; proof of polling belongs to operational source coverage.

## Stage 2: source wake rules (evaluator admission)

Once a stimulus is pending, the wake evaluator admits a pass through one pure
function (`decide_wake` and its forecast `next_wake`) using a canonical table
of **source wake rules**.

Each pending stimulus resolves its rule by **deterministic longest-prefix
match**:

`(source, platform, event_kind)` → `(source, platform)` → `(source)` → `default`

A source wake rule carries one closed set of parameters; any unset field
inherits the unit default:

| field | governs |
|---|---|
| **disposition** | `ride_along`, `ordinary` or `urgent_capable` |
| **quiet window** | how long the source group must stay quiet before waking as settled |
| **minimum batch** | how many waiting stimuli of that group satisfy normal settling before the sweep ceiling |
| **maximum age** | oldest waiting age that forces admission once the minimum batch is met |
| **sweep ceiling** | maximum age a sub-minimum batch waits before admission |
| **source cooldown** | minimum gap between passes triggered solely by this source rule |
| **daily wake cap** | maximum standalone wakes triggered solely by this source rule per calendar day in the unit's timezone |

### Evaluation invariants

- **Unit brakes always win first.** Single-flight per unit, global concurrency,
  unit cooldown, failure backoff and spend limits apply before any source rule
  can admit a pass ([execution](execution.md#waking)).
- **Ride-along is canonical, not a special case.** Any stimulus whose resolved
  rule is `ride_along` — including aggregate baseline crossings — waits in the
  pending set without triggering a pass of its own, and is claimed alongside
  the batch when any wake-capable stimulus admits a pass.
- **Non-blocking across sources (anti-starvation).** Pending wake-capable
  stimuli are partitioned by their resolved source wake rule. The unit wakes as
  soon as **any** group satisfies its own quiet window, batch or age trigger
  and passes its own source cooldown and daily cap. A slower or capped source
  never delays a faster source such as chat.
- **Graceful cap degradation.** A source group that reaches its daily wake cap
  or sits inside its source cooldown degrades to ride-along until the cap
  resets or cooldown elapses: its items stay durable and join any pass woken by
  another source, never dropped.
- **Single-batch claim.** Once any source rule admits a pass, the evaluator
  claims all eligible waiting stimuli across sources together up to the unit's
  batch bound, so a burst across platforms produces one reflection pass rather
  than N passes.
- **Live and replay parity.** Both emission rules and source wake rules are
  immutable configuration data stamped into policy provenance (`rev_policy`).
  Live waking and historical replay evaluate the exact same pure functions over
  the same rules, producing identical admission instants and batch boundaries.
- **Measured attribution.** Every admitted wake records its triggering reason
  and resolved source rule, and every suppressed wake records its brake
  (including source cooldown and daily cap), so each platform's reflection cost
  is directly observable.

## Why this shape

- **Two stages instead of one**: high-frequency noise (polls, availability
  flaps) must be stopped before it bloats the graph or stimulus table, while
  legitimate low-frequency events (a finished game session, a story burst, a
  chat exchange) need different settling windows and budgets without polluting
  collectors with wake math.
- **Declarative table over per-platform code**: adding a new platform adds a
  configuration row (or inherits its source family's default), never a branch
  in the wake evaluator or a custom timer loop.
- **Longest-prefix inheritance**: a family default (for example, all digital
  activity sources) covers new platforms immediately while letting one noisy
  platform or event kind tighten its own cadence or downgrade to ride-along.

**The reading that would reopen this**: two sources need mutually dependent
admission predicates that cannot be expressed as independent per-group rules
over one shared unit batch.
