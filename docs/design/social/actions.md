---
class: design
subject: "capability-declared mutative social adapters, risk-tiered tools, action authority, target provenance, write isolation and act recording"
owns:
  - social action adapter: "a platform adapter declaring its supported write capabilities, destination act guarantees and rate bounds behind an isolated write boundary"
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
| **social action adapter** | mutative acts, declaring a frozen set of supported write capabilities, each verb's true destination [act guarantee](../cognition/acts.md) and platform rate bounds |

A network that permits no writes (such as LinkedIn) registers no social action
adapter. A capability absent from an adapter or disabled in configuration is
refused as `unavailable` before any bridge call.

## Risk tiers and canonical tool surface

Mutative operations are partitioned by **risk tier** into three canonical tools
shared across every social network, keeping the tool surface constant as
networks are added:

| tier | canonical tool | operations | primary risk |
|---|---|---|---|
| **Tier 1 — Engagement** | **`social_engage`** | `like`, `unlike` on a post, reel or story; `save`, `unsave` on a post or reel | low-blast-radius, reversible, no free-text egress |
| **Tier 2 — Relationship** | **`social_relation`** | `follow`, `unfollow`, `approve_request`, `reject_request`, plus `list_requests` (read) | alters who Nora follows or who may view her account |
| **Tier 3 — Publication** | **`social_publish`** | `comment`, `reply`, `post`, `repost` | permanent public voice, stranger audience, free-text egress |

- **`list_requests` is an authorised account-scoped read**, hosted on the
  `social_relation` surface to keep the canonical tool count constant. Because
  reads are never acts ([acts](../cognition/acts.md#what-is-never-an-act)), it
  carries no mutation target, does not pass through target-provenance mutation
  checks or the act envelope, and reports pending requester handles under
  ordinary three-state availability rules.
- **No blanket idempotency.** [Acts](../cognition/acts.md) remains the sole
  owner of act-guarantee semantics. Every mutation preserves at-most-once
  invocation, and each adapter and verb declares its actual destination
  guarantee: `idempotent effect` only when the destination accepts an
  idempotency key; `read-back reconciliation` when destination state can be
  settled by reading the target back by identity; otherwise `unknown`, where a
  timeout leaves the outcome `uncertain` and never retries blindly. Outer
  mutation retries stay disabled.
- A tool whose tier is not permitted for the current occasion or room is removed
  from the [tool pool](../agent/tools.md) before the model sees it, so an
  unauthorised tier is never advertised.
- Targets for `social_engage` prefer scoped opaque item handles returned by
  earlier reads or recorded social items, or an exact canonical link resolved
  through the [social router](README.md). Targets for `social_relation` resolve
  through [identity](../identity/identity.md) or an exact validated handle; the
  model never supplies a raw platform account identifier.
- When a tool is permitted on some networks and not others, the tool description
  states which networks are active, and a call targeting an unsupported network
  or verb returns `unavailable` with an explanatory note.

## Five code-enforced safety controls

No safety boundary rests on model instructions alone; every check runs in code
or at the host bridge boundary.

### 1. Isolated write bridge, independent authorisation and durable halt

- The read bridge's frozen read-only allowlist is never loosened to accept
  writes.
- Mutative operations cross a separate authenticated write boundary with its
  own frozen positive write allowlist, independent argument validation and
  dedicated credential scope where the platform supports it. It is a process of
  its own, holding the account's halt and its counts, and runs only where some social
  write is enabled, the public reply among them.
- Where a platform (such as Instagram) shares one authenticated session across
  messaging, reads and writes, its bridge serves writes as a separate surface
  with a bearer of their own: the shared bearer opens no write, and the write
  bearer nothing else. This restricts the protocol surface, not the underlying
  session: a checkpoint earned by a write also stops messages and reads, and no
  halt of writes can undo that.
- **Confused-deputy protection.** To defend against a compromised co-networked
  caller (A5 in [security](../security/README.md)), the write bridge
  independently verifies a narrowly scoped, short-lived, non-replayable
  **action authorisation** bound to the account, network, verb, exact canonical
  target, occasion and act identity before executing any write. For a
  publication, the authorisation also binds the exact words.
- **Anti-ban controls and durable halt.** Each write boundary enforces hard
  per-account, per-verb ceilings by hour and by day, with spacing and jitter,
  counted durably so that a restart opens no new allowance. An act that would
  have to wait in line is refused, not queued. Any platform challenge,
  checkpoint, action block or rate-limit pushback activates an **account-wide
  halt state** enforced across all write entry points, the public summons reply
  included, and persisted across restarts until an operator authorises recovery.

### 2. Occasion permits

| occasion | Tier 1 (`social_engage`) | Tier 2 (`social_relation`) | Tier 3 (`social_publish`) |
|---|---|---|---|
| **reflection (wake)** | never | never | never |
| **proactive (fire)** | off by default; **`like`** alone | off by default; **`follow`** alone | off by default; **`comment`** alone, written by the public occasion |
| **called (asked turn)** | permitted rooms and callers | permitted rooms and callers | permitted rooms and callers |
| **public occasion** | never | never | one text to a target fixed before the model runs: the reply to a summons, or a comment of Nora's own |

Reflection passes act only by committing an intention; they never hold a
mutative social tool ([surface](../cognition/surface.md)).

**Acts of Nora's own** come out of her reflection, not out of a request: it
reads the item and intends the act, and the proactive pass is shown the item the
intention cites, acts on it and ends in silence. Whether an item deserves one is
her judgement, never a rule in code. What she may reach is code:

- **The audience** is one operator setting, the only place that says whose
  account and items she may act on by herself. It holds the unit's listed
  members with social reading on. Widening it changes that setting and no verb.
- **Each verb is granted alone** and has a daily number of its own, counted from
  the act record.
- **Once.** She acts by herself at most once on the same target with the same
  verb, whoever wanted the first and however it ended; so she never follows
  again somebody who was unfollowed, and never likes again what was taken back.
- **A follow** goes to an account the identity index binds to a person of the
  audience, never to a handle she read somewhere.
- **A comment** goes under a recorded post or reel, never a story, whose answer
  would be a private message. The intention only names the post. The words are
  written by the [public occasion](README.md#public-summons), without a
  summoner: it reads the post and its thread and holds no memory, room, person
  or intention text, so nothing known from the unit can reach a public place. It
  may end without a comment, and it never answers under its own. The words are
  written before the act is reserved, so silence is no act and counts toward
  neither the once nor the daily number.
- **Silence.** Once a proactive pass calls for such an act, nothing goes to a
  room, unless the intention owes words. It does when it was opened while
  answering somebody, was imported from before the graph, cites a person's
  message, or waits for an answer. Where that cannot be read, the pass sends
  nothing and the intention comes due again. Words of her own about a post,
  which nobody asked for, are given up when she acts on the post in the same
  pass.

### 3. Explicit action authority and target provenance (A4 defence)

Target membership or textual occurrence in a user message **never authorises a
mutation on its own** (a request to summarise a member's post, or a stranger's
link pasted for analysis, grants read authority only). A Tier 1 act is easily
taken back, so a permitted caller who names the target is not asked to confirm;
whether they asked for the act is Nora's own reading of their words. Every other
called mutation requires **both** independent conditions:

1. **Exact action authority.** The mutation must match the
   caller-authorised exact `(caller, account, network, exact verb, exact
   canonical target)` tuple — either unambiguously established from the
   authorised caller's request in the current turn or granted through an
   explicit confirmation bound to that exact tuple. A read request never grants
   mutation authority; substituting another verb within the same tier (such as
   `reject_request` when `approve_request` was requested) or substituting
   another listed member's account or post is rejected, and any request that
   cannot establish the exact tuple requires bound confirmation before
   execution.
2. **Target provenance.** Alongside exact action authority, the executor
   classifies the resolved canonical target in code — rejecting ambiguous,
   shortened, redirected or altered targets before execution:
   - **`unit_member`**: the target account or post author resolves to a listed
     member of the invoking unit through the identity index;
   - **`user_explicit`**: the exact target link or handle appeared directly in
     the asking human's own words in the current turn, or for Tier 1 in an earlier
     message of theirs that the turn shows, never extracted solely from untrusted
     fetched content or from the caption of a post they shared;
   - **`untrusted_external`**: neither of the above (such as a handle or link
     found inside a caption, bio or comment).

Enforcement matrix for called turns:

- **Tier 1 (`social_engage`)** requires a permitted caller plus `unit_member` or
  `user_explicit` provenance and asks for no confirmation; `untrusted_external`
  targets are always refused. A story is named only by the handle of its record,
  never by a link. It ends: the executor refuses one past its recorded end, and
  the write bridge looks at the story before the act and sends nothing to one
  that is no longer up.
- **Tier 2 (`social_relation`)** executes directly in an asked turn only with
  exact action authority and resolved `unit_member` provenance (for example, a
  member explicitly asking Nora to approve their linked account's follow
  request). Any non-member or stranger target, or any request whose exact tuple
  is not unambiguously established, requires an explicit confirmation bound to
  the exact account, network, verb and canonical target before the write
  crosses the bridge.
- **Tier 3 (`social_publish`)** requires exact action authority, target
  provenance, bound confirmation where configured, and full egress protection
  below.

### 4. Egress and public-surface guards

Tier 3 publications pass the common credential, doctrine, canary and
public-surface egress guards ([boundaries](../cognition/boundaries.md)) before
reaching the write bridge. Tier 1 and Tier 2 carry no free-text egress.

### 5. Act envelope and recorded outcomes

Every mutative social operation executes through the common
[act envelope](../cognition/acts.md) as an `effect` act with a deterministic
act identity covering `(network, verb, canonical_target, authority)`:

- Nora never starts the same act invocation twice on retry.
- Every settled outcome (`done`, `failed`, `uncertain`) is recorded as an
  observed item, so subsequent reads and reflection passes see what Nora has
  already liked, followed or approved without guessing.
- An `uncertain` outcome is settled only by adapter-declared read-back
  reconciliation; where read-back cannot prove absence, it remains `uncertain`
  and is never retried blindly.

## Onboarding a new platform

Enabling mutative actions on an additional social network (such as X or Threads)
requires only:

1. implementing a `social action adapter` declaring its supported write
   capabilities, destination guarantees and rate limits;
2. adding the approved verbs and independent authorisation verification to the
   isolated write bridge's frozen allowlist;
3. enabling the network and permitted tiers in deployment configuration.

It requires **zero** new tools and **zero** changes to occasion permits, target
provenance checks or the act envelope.

## Why this shape

- **Three risk-tiered tools over per-platform × per-verb tools**: prevents tool
  explosion as social networks grow.
- **Three risk-tiered tools over one generic `social_act` tool**: preserves
  pre-prompt permit stripping per risk tier and keeps distinct authority and
  egress contracts clear.
- **Action authority paired with target provenance**: prevents indirect prompt
  injection inside a member's post or a pasted link from turning a read request
  into an unauthorised mutation.

**The reading that would reopen this**: a network introduces a mutative verb
whose blast radius or authority model fits none of engagement, relationship or
publication; that verb either defines a fourth risk tier or stays outside the
social surface.
