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
| **ride-along** | yes | yes (marked ride-along) | no | baseline crossings, routine listening sessions when configured not to wake alone, watch results a delivery trigger decides |
| **ordinary** | yes | yes (non-urgent) | yes, under its source wake rule | settled play or voice sessions, bounded discrete milestones, recorded social items, ordinary room messages |
| **urgent** | yes | yes (urgent) | yes, under the short cue quiet period | structural urgency only: direct messages, mentions, replies to Nora, unresolved non-called leftovers |

**Deterministic structural predicates.** An emission rule may refine a
disposition using only closed structural facts that hold across languages and
replay — never model judgement:

- **minimum duration**: a bounded session shorter than its floor downgrades to
  record-only or ignore, preventing brief flickers from entering the wake queue;
- **coalescing gap**: brief disconnects or pauses inside the gap fold into one
  session rather than emitting separate boundary events;
- **structural promotion**: a record-only observed event may promote to
  `ordinary` when a closed predicate holds — novelty over a configured lookback
  window (such as a person's first play of a title in that window), multi-person
  co-activity inside the unit, or a structural binding to an open intention or
  watch.

**Precedence and fail-closed rules**

- **Wake policy owns disposition precedence.** Existing mandatory stimulus
  sources stay explicit: every person-authored item registered in a unit
  (messages, edits, reactions, deletions, disputes, forget requests) emits a
  durable stimulus (`ordinary` or structural `urgent`) and is never silenced by
  default.
- **Fail-closed default for new observed sources.** Any undeclared observed
  activity or telemetry event defaults to `record-only` (or `ignore` for raw
  operational telemetry), never to unbounded `ordinary` waking. Onboarding a
  new platform cannot cause a wake storm by omission.
- **A delivery trigger decides, not a wake.** A watch result for an intention
  with a delivery trigger rides along: the trigger makes the intention due, and
  the change does not also wake reflection alone. A watch with no trigger keeps
  its source's disposition.
- **Urgency stays structural and excludes passive feeds.** Passive feeds and
  digital activity sources never receive the `urgent` disposition — even when
  structurally bound to an open intention, they promote only to `ordinary`
  ([observation](observation.md#stimuli)).
- **Operational telemetry stays outside the graph.** An ignored reading never
  receives a graph identity, registry entry, edge, search index entry or
  stimulus; proof of polling belongs to operational source coverage. How Nora herself does, her
  errors, failing tools, costs and test results, is declared as [series](observation.md#aggregates)
  and reaches reflection as such, never line by line.

## Stage 2: source wake rules (evaluator admission)

Once a stimulus is pending, the wake evaluator admits a pass through one pure
evaluator and forecast (`decide_wake` and `next_wake`) using a canonical table
of **source wake rules**.

Each pending stimulus resolves its rule by **deterministic longest-prefix
match**:

`(source, platform, event_kind)` → `(source, platform)` → `(source)` → `default`

A source wake rule governs one closed set of policy parameters; any unset
parameter inherits the unit default:

| parameter | governs |
|---|---|
| **disposition** | `ride_along`, `ordinary` or `urgent_capable` |
| **quiet window** | how long the source group must stay quiet before waking as settled |
| **minimum batch** | how many waiting stimuli of that group satisfy normal settling before the sweep ceiling |
| **maximum age** | oldest waiting age that forces admission once the minimum batch is met |
| **sweep ceiling** | maximum age a sub-minimum batch waits before admission |
| **source cooldown** | minimum gap between closed passes triggered by this source rule |
| **daily wake cap** | maximum closed wakes triggered by this source rule per calendar day in the unit's timezone |

### Accounting, attribution and anti-starvation invariants

- **Unit brakes always win first.** Single-flight per unit, global concurrency,
  unit cooldown, failure backoff and spend limits apply before any source rule
  can admit a pass ([execution](execution.md#waking)).
- **Ride-along is canonical, not a special case.** Any stimulus whose resolved
  rule is `ride_along` — including aggregate baseline crossings — waits in the
  pending set without triggering a pass of its own, and joins a pass admitted by
  a wake-capable stimulus.
- **A due look waits for company.** A review time or an ended valid-to time
  brings nothing new, so it never starts a pass when it comes due: it joins the
  next pass started for another reason, and starts one itself only after waiting
  its sweep ceiling. While it waits it counts toward no batch. A deadline starts
  a pass on time.
- **Her own work does not wait for company.** The end of a job she started, a result an
  intention waited for and a look due under a [purpose](purpose.md) each settle by themselves
  and start a pass, under the unit's brakes and the purpose's limits. So does a crossing in a
  series a purpose names as its check, in the unit that holds the purpose; elsewhere a crossing
  rides along.
- **Non-blocking across sources.** Pending wake-capable stimuli are partitioned
  by their resolved source wake rule. The unit wakes as soon as **any** group
  satisfies its own quiet window, batch or age trigger and passes its own source
  cooldown and daily cap. A slower or capped source never delays a faster source
  such as chat.
- **Deterministic trigger attribution.** When multiple wake-capable groups
  qualify at the same evaluation instant, the evaluator selects one
  deterministic **primary triggering rule** by fixed precedence: urgent first,
  then clock, then earliest qualifying instant, then lexicographic rule key.
- **Durable, replay-clock-bounded trigger history.** Per-`(unit, room_scope,
  source_rule)` settlement history is durable state bounded by the replay clock,
  kept apart for [direct rooms](../identity/direct-messages.md) and never held
  only in process memory. Only a **closed** pass advances the primary triggering
  rule's source cooldown and daily wake count; a failed, cancelled, expired,
  bounded or room-busy claim leaves stimuli pending under unit failure backoff
  without consuming the source's daily cap.
- **Graceful cap degradation.** A source group at its daily wake cap or inside
  its source cooldown degrades to ride-along until its cooldown expires or the
  unit's next local midnight resets the cap: its stimuli remain durable and join
  any pass woken by another source.
- **Trigger-first batch claim.** Every admitted pass claims the qualifying
  primary trigger group's stimuli first (oldest first, due looks last), and only then fills any
  remaining batch capacity oldest-first across other pending and ride-along
  stimuli, preserving direct-room separation. A saturated ride-along backlog
  cannot crowd out the stimulus that admitted the pass.
- **Complete live and replay parity.** Emission rules and source wake rules are
  immutable configuration stamped into policy provenance. Both live waking and
  historical replay evaluate the same pure functions, and the forecast
  (`next_wake`) includes quiet, age, sweep, **source cooldown expiry** and
  **unit-timezone midnight reset** instants so a capped source with no further
  arrivals resumes deterministically.
- **Measured attribution.** Every admitted wake records its triggering reason
  and primary source rule, and every suppressed source group records its brake
  (source cooldown or daily cap).

## Why this shape

- **Two stages instead of one**: high-frequency noise (polls, availability
  flaps) must be stopped before it bloats the graph or stimulus queue, while
  legitimate low-frequency events need distinct settling windows and budgets
  without scattering wake math across collectors.
- **Trigger-first selection over pure oldest-first**: prevents ride-along
  backlogs from starving fresh chat or urgent triggers across repeated unit
  cooldowns.
- **Longest-prefix inheritance**: a family default covers new platforms
  immediately while letting one noisy platform tighten its cadence or downgrade
  to ride-along.

**The reading that would reopen this**: two sources need mutually dependent
admission predicates that cannot be expressed as independent per-group rules
over one shared unit batch.
