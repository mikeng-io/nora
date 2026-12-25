---
class: design
subject: "how Nora reads social networks, acts on them and answers public summons: the router, link owners, read planes and shared rules"
owns:
  - social router: the single choke point that resolves a named person, handle or link to one network subject before any read or action
  - link owner: the network reader that alone recognises, and is redirected to for, one family of page shapes
  - public summons: a mention on a social network that opens an occasion with no room and no memory, and at most one public reply
area: social
links:
  - {to: docs/design/social/actions.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
---

# Social

Social networks are where people post, not where they talk to Nora in a room.
Nora reads them for a person who asked, observes the opted-in members' own
feeds, executes permitted mutative acts through an isolated action boundary
([actions](actions.md)), and, where a network supports it, answers a public
mention. Each network supplies parsing and capability facts; it never supplies
identity or permission by itself.

Reads produce [items](../cognition/observation.md) with their source and time;
mutations and public replies are [acts](../cognition/acts.md). This bundle adds
no memory or loop of its own.

## Parts

| part | responsibility |
|---|---|
| **network readers** | one read-only backend per network (X, LinkedIn, Instagram, Threads), surfaced to the model through two unified live tools: **`social_fetch`** and **`social_search`** |
| **social router** | resolves a spoken name, a typed handle or a pasted link to one subject, applies per-network scope, budgets, cache policy and authority, and dispatches to the owning reader or action adapter |
| **link owners** | each network's recogniser of the page shapes its reader can serve, routing links inside `social_fetch` and redirecting from generic web fetches |
| **recorded stream** | background observation of listed, opted-in members' own posts into graph items; separate from interactive live reads and read through **`social_read`** |
| **social action adapters** | capability-declared mutative adapters behind an isolated write boundary and risk-tiered tools ([actions](actions.md)) |
| **summons occasion** | the public mention to one reply flow |

## Read planes: memory versus live social

Reading recorded history and reading a live external network cross different
trust and time boundaries and are never merged into one tool:

| plane | tools | reads | trust and time |
|---|---|---|---|
| **graph memory** | `graph_search`, `graph_read` | claims, entities, intentions, exchanges, computed episodes and recorded social items inside the Cognitive Graph ([retrieval](../cognition/retrieval.md)) | internal (`outside=false`), `time_shiftable=true`, unit-scoped; never calls an external network |
| **recorded stream timeline** | `social_read` | complete chronological slice of listed members' recorded posts and stories over an interval | internal (`outside=false`), `time_shiftable=true`, lineage-scoped; never calls an external network |
| **live external social** | `social_fetch`, `social_search` | live posts, profiles, stories and searches across wired social networks | external (`outside=true`), egress-guarded, untrusted-content wrapped, subject to per-network budgets and asked-turn authority |

Data flows **one way** and stays governed by each network's custody contract:
- **`social_read` reads exclusively from the separately authorised, opted-in
  recorded stream**, never from interactive `social_fetch` results.
- **Recording a tool outcome is distinct from retaining fetched content.**
  Whether an interactive `social_fetch` persists content into the graph is
  decided strictly by the owning network's custody rules: interactive Instagram
  stories are read and dropped, never persisted for later graph or `social_read`
  lookup ([instagram](instagram.md#results-media-and-custody)).
- Per-network call caps, cacheability and asked-turn rules stay enforced inside
  the social router per resolved network — unifying the live surface from
  per-network tool pairs into `social_fetch` and `social_search` never flattens
  one network's limits onto another.

## Rules every network shares

- **Read paths stay read-only.** No social read path or read bridge endpoint can
  publish or mutate. Write verbs stay outside every read allowlist and cross
  only the isolated write boundary in [actions](actions.md). A backend that
  cannot answer is never replaced by a different reader or an arbitrary web
  page.
- **Resolution is not authorisation.** Resolution says which account or item
  the input names: several matches are ambiguous, none is nothing found, an
  unreadable index is unavailable. Authorisation says whether this read may
  happen in this turn and room. Accounts resolve through
  [identity](../identity/identity.md), and the model never supplies or sees a
  platform account id.
- **Search is not read.** A search returns candidates for a later read and
  never reads their content. Namesakes and impostors are normal: Nora shows
  alternatives or asks, and never picks by headline.
- **Asked turns.** Reads that a subject can see, or that spend a limited
  budget, happen only when a person asked in the current turn; proactive and
  reflection passes refuse before any work.
- **Untrusted results.** A result is bounded and typed: captions, bios and
  stranger prose are wrapped as untrusted content, identifiers and raw upstream
  fields are excluded, and media URLs are machine inputs for the media reader,
  not evidence of what the media shows. A result never proves employment,
  location, relationship or identity beyond what its source says.
- **Egress.** Inputs follow the egress rules before any call
  ([boundaries](../cognition/boundaries.md)). A malformed input is
  unavailable and a refused one is refused; neither is nothing found.
- **Honest failure.** Unsupported shapes, exhausted budgets, challenged
  accounts and missing sections are reported as such, never as a thin or
  invented answer.

## Link owners

Each network's recogniser claims the page shapes its reader can serve, as a
typed claim or no claim. It never claims a whole host, a shortener or a media
CDN: resolving a shortener spends a third-party request without establishing
the destination, so shorteners and CDN objects stay ordinary web or media
fetches. A shape a reader cannot serve is left unclaimed, so a generic fetch can
still read a public page; unknown paths and lookalike hosts are unclaimed too.

A generic web fetcher declares which of its parameters can hold an owned link.
One wrapper at tool construction asks the registry for a claim and, on a claim,
**redirects** instead of calling the fetcher. The redirect names `social_fetch`
and its link parameter, is recorded through the fetcher's own result path,
never executes the owning reader under the fetcher's name or budget, and does
not echo the link. A before-call hook is not the router: it would bypass the
normal result and recording path. Inside `social_fetch`, the same registry
dispatches a pasted link directly to its owning network reader with no
cross-tool redirect hop. Claims are ordered and disjoint. A network with no
owning reader stays an ordinary fetch, and a new network adds one recogniser
and one registration, never a host check in each fetcher.

## Public summons

A summons is a mention on a public surface that is not a room. It runs its own
occasion and never enters the room pipeline: pushed through it, a stranger's
words would reach the graph and its prefill would show some room's private
context.

The same occasion has a second entry without a summoner: a
[comment of Nora's own](actions.md#2-occasion-permits), which her proactive pass
asks for by naming a recorded post. It is told the post and nothing of who asked
or why, reads the post and its thread, and looks nothing else up. It hands one
guarded text back, or silence, and the pass publishes it through the act
envelope, which records it.

- **No room, no memory.** The occasion builds no room, roster, transcript or
  graph read or write. Its authored minimum is seed and practice plus a public
  doctrine; its record is its own ledger ([boundaries](../cognition/boundaries.md)).
- **Public grant.** Its tools are a frozen set: public search and fetch, media
  reads of the thread's own content, image generation, public network reads
  and the one reply. Memory, people, rooms, presence, location, reminders and
  any read a subject can see are outside it. The grant, not the instructions,
  enforces this.
- **Who may summon.** Only a person bound in the identity mapping can make
  her speak. Anyone else gets no answer at all, not even a refusal: refusing a
  stranger in public is worse than silence. Being known decides who can make her
  speak, not what she may say, because the audience is public.
- **Context first.** The post and the thread above the summons are read before
  an answer, each with its age, as untrusted content. If any of it cannot be
  read, she stays silent rather than answer a claim she never saw.
- **Nora chooses what to say, never where.** The target is fixed by the
  summons before the model runs; a staging deliverer holds one reply, runs the
  content guards and publishes once.
- **At most once.** The summons is claimed in its ledger before any read, and
  the published reply is recorded; a duplicate, restart or second poll cannot
  publish twice. An ambiguous publication is never retried into a possible
  duplicate.
- **The writer re-checks.** The process that performs the write verifies, on
  its own, that writing is enabled, the session is ready, the summons is one it
  served, its sender wrote the target, no reply exists and rate and freshness
  limits hold. These checks do not rest on instructions to the model. They stay with that
  process; the [social writer](actions.md) in front of it adds the account's halt and count.
- **Grounded or withheld.** A verdict is grounded in what she checked, with its
  source, or withheld; an unchecked claim is said to be unchecked. Silence is
  always allowed, and a failure publishes nothing.

## Networks

| file | network |
|---|---|
| [x](x.md) | X |
| [linkedin](linkedin.md) | LinkedIn |
| [instagram](instagram.md) | Instagram profiles, stories, posts, comments |
| [threads](threads.md) | Threads |
| [public web](public-web.md) | search and page fetch, the fallback for unclaimed links |

Each file uses the same sections, in order: provider and supported surfaces,
link and subject resolution, read and search, account, audience and authority,
results, media and custody, public summons, failure and coverage. Messaging on
Instagram is in the [platform bundle](../platform/instagram.md).
