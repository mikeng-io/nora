---
class: design
subject: "capability-declared mutative social adapters, risk-tiered tools, target provenance, bridge write isolation and act recording"
owns:
  - social action adapter: "a platform adapter declaring its supported write capabilities, act guarantees and rate bounds behind an isolated write boundary"
  - target provenance: "code-verified classification of a social action target as a listed unit member, a user-supplied target from the current turn, or an untrusted external reference"
area: social
links:
  - {to: docs/design/social/README.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
---

# Social actions

Reading a social network and acting on one sit on different trust boundaries.
An external mutation carries three hazards that reads do not: indirect prompt
injection inside untrusted captions or bios (A4 in [security](../security/README.md)),
asymmetric social blast radius across verbs, and platform anti-automation
enforcement (account checkpoints or bans).

Mutative social operations therefore enter Nora through one **capability-declared
action architecture** — orthogonal to social readers and recorded streams,
exposed through a fixed risk-tiered tool surface, and recorded through the
common [act envelope](../cognition/acts.md).

## Orthogonal adapter composition

Each social network composes only the ports it supports rather than one wide
interface:

| port | responsibility |
|---|---|
| **network reader** | live interactive read and search; strictly read-only by construction |
| **stream source** | background observation of opted-in members' posts and stories |
| **social action adapter** | mutative acts, declaring a frozen set of supported write capabilities (`like`, `unlike`, `save`, `unsave`, `follow`, `unfollow`, `list_requests`, `approve_request`, `reject_request`, `comment`, `reply`, `post`, `repost`), a per-verb [act guarantee](../cognition/acts.md) and platform rate limits |

A network that permits no writes (such as LinkedIn) registers no social action
adapter. A capability absent from an adapter or disabled in configuration is
refused as `unavailable` before any bridge call.

## Risk tiers and canonical tool surface

Mutative verbs are partitioned by **risk tier and idempotency contract** into
three canonical tools shared across every social network, keeping the tool
surface constant as networks are added:

| tier | canonical tool | verbs | act guarantee | primary risk |
|---|---|---|---|---|
| **Tier 1 — Engagement** | **`social_engage`** | `like`, `unlike`, `save`, `unsave` | idempotent effect | low-blast-radius, reversible, no free-text egress |
| **Tier 2 — Relationship** | **`social_relation`** | `follow`, `unfollow`, `list_requests`, `approve_request`, `reject_request` | idempotent effect | alters who Nora follows or who may view her account |
| **Tier 3 — Publication** | **`social_publish`** | `comment`, `reply`, `post`, `repost` | at-most-once invocation with read-back reconciliation | permanent public voice, stranger audience, free-text egress |

- A tool whose tier is not permitted for the current occasion or room is removed
  from the [tool pool](../agent/tools.md) before the model sees it, so an
  unauthorised tier is never advertised.
- Targets for `social_engage` prefer scoped opaque item handles returned by
  earlier reads or recorded social items, or a canonical link resolved through
  the [social router](README.md).
- Targets for `social_relation` resolve through [identity](../identity/identity.md)
  or an explicitly validated account handle; the model never supplies a raw
  platform account identifier.
- When a tool is permitted on some networks and not others, the tool description
  states which networks are active, and a call targeting an unsupported network
  or verb returns `unavailable` with an explanatory note.

## Five code-enforced safety controls

No safety boundary rests on model instructions alone; every check runs in code
or at the host bridge boundary.

### 1. Bridge read/write isolation and anti-ban controls

- The read bridge's frozen read-only allowlist is never loosened to accept
  writes.
- Mutative operations cross a separate write boundary with its own frozen
  positive write allowlist, independent argument validation and dedicated
  credential scope where the platform supports it.
- Each write bridge enforces hard per-account, per-verb rate limits and spacing
  jitter. Any platform challenge, checkpoint or rate-limit pushback immediately
  halts further writes on that account and raises an operator alert, reusing
  the fail-closed halt/backoff state machine of the social poller.

### 2. Occasion permits

| occasion | Tier 1 (`social_engage`) | Tier 2 (`social_relation`) | Tier 3 (`social_publish`) |
|---|---|---|---|
| **reflection (wake)** | never | never | never |
| **proactive (fire)** | off by default; when enabled by policy, restricted strictly to listed unit members' recorded items within a daily budget | never | never |
| **called (asked turn)** | permitted rooms and callers | permitted rooms and callers, subject to target provenance and confirmation | permitted rooms and callers, subject to full egress guards and confirmation |
| **public summons** | never | never | never (summons keeps its own single fixed-target reply path) |

Reflection passes act only by committing an intention; they never hold a
mutative social tool ([surface](../cognition/surface.md)).

### 3. Target provenance (indirect prompt-injection defence)

Before executing any mutation, the social action executor classifies the
resolved target's **target provenance** in code:

- **`unit_member`**: the target account or post author resolves to a listed
  member of the invoking unit through the identity index.
- **`user_explicit`**: the target link or handle appeared directly in the
  asking human's own message in the current turn, never extracted solely from
  untrusted web or social text fetched during the turn.
- **`untrusted_external`**: neither a listed unit member nor directly supplied
  by the asking human (for example, a handle or link found inside a stranger's
  caption, bio or comment).

Enforcement matrix:

- **Tier 1 (`social_engage`)** executes for `unit_member` and `user_explicit`
  targets within rate budgets, and **refuses `untrusted_external` targets** so
  injected captions cannot trigger likes or saves on stranger accounts.
- **Tier 2 (`social_relation`)** executes directly in an asked turn only when
  the target resolves to a known `unit_member` (for example, approving a known
  member's follow request). Any non-member or stranger target requires explicit
  operator or authorised-owner confirmation before the write crosses the bridge.
- **Tier 3 (`social_publish`)** passes full credential, doctrine, canary and
  public-surface egress guards ([boundaries](../cognition/boundaries.md)) in
  addition to target provenance and confirmation rules, and never retries an
  uncertain outcome blindly.

### 4. Act envelope and idempotency

Every social mutation executes through the common [act envelope](../cognition/acts.md)
as an `effect` act with a deterministic act identity derived from
`(network, verb, canonical_target, authority)`:

- Nora never invokes the same act twice on retry.
- Every settled outcome (`done`, `failed`, `uncertain`) is recorded as an
  observed item (`nora_act` and `nora_act_outcome`), so subsequent reads and
  reflection passes see what Nora has already liked, followed or approved
  without guessing.
- An uncertain Tier 3 publication is reconciled by read-back before any retry;
  if read-back cannot prove absence, it stays `uncertain`.

## Onboarding a new platform

Enabling mutative actions on an additional social network (such as X or Threads)
requires only:

1. implementing a `social action adapter` declaring its supported write
   capabilities, guarantees and rate limits;
2. adding the approved verbs to the isolated write bridge's frozen allowlist;
3. enabling the network and permitted tiers in deployment configuration.

It requires **zero** new tools and **zero** changes to occasion permits, target
provenance checks or the act envelope.

## Why this shape

- **Three risk-tiered tools over per-platform × per-verb tools**: avoids
  $O(\text{networks} \times \text{verbs})$ tool explosion as networks grow.
- **Three risk-tiered tools over one generic `social_act` tool**: preserves
  pre-prompt permit stripping per risk tier (hiding `social_publish` or
  `social_relation` completely when disallowed) and keeps each tool's
  idempotency and retry contract honest (`social_engage` is idempotent;
  `social_publish` is not).
- **Code-verified target provenance**: treats indirect prompt injection inside
  social text (A4) as expected input, making unauthorised stranger mutations
  unrepresentable even if the model is persuaded by a caption.

**The reading that would reopen this**: a network introduces a mutative verb
whose blast radius or idempotency semantics fit none of engagement,
relationship or publication; that verb either defines a fourth risk tier or
stays outside the social surface.
