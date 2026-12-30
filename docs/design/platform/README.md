---
class: design
subject: "the platform layer: bridges, how their events are handed over to Nora, admission, durable capture and one outbound contract"
owns:
  - platform bridge: the independent process that holds one platform account and turns its native traffic into Nora's typed events
  - admission projection: the read-only copy of policy and identity a bridge checks before it captures anything
  - capture commit point: the bridge's durable journal write, after which an event is owned until Nora's work on it is durable
  - platform contract: the single send, react, read, operate and custody interface every bridge offers the app
area: platform
links:
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/platform/observations.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
---

# Platform

A platform is where people talk to Nora: Signal, Discord, WhatsApp, Telegram
and Instagram messaging. Each has a **bridge**, an independent process that owns the
platform account and session. Each [instance](../system/README.md#instances) has its own, one for each
platform. Nora's app never speaks a native protocol. One
platform failing, restarting or logging out cannot take the others, or the app,
with it.

A bridge produces [items](../cognition/observation.md) and performs
[acts](../cognition/acts.md). It decides no meaning: no model runs in a bridge.

## Parts

| part | responsibility |
|---|---|
| **bridge** (one per platform and instance) | the account session; normalising native events once; admission before capture; the durable journal; media custody; synchronous sends, reactions and reads |
| **hand-over** | one of two, by the bridge's configuration: the **queue**, one ordered stream of captured events per platform account with pending-delivery state, persisted across restarts of the app and of the queue itself; or [`intake`](../api/contracts.md#telling-nora-something), to which the bridge submits each event as an operation, keeping its own place in the journal |
| **app side** | one client for every bridge; one stream reader per queue stream, and the owner of bridge events in `intake`, which record an event and its work by one rule; the ingest and engagement work that follows |
| **action record** | each outbound effect's identity, request, state and platform reference |

Platform differences stop at the bridge: how an account is identified, which
native events exist, how media is held, what a send can express. Everything
past the platform contract is the same for every platform, so a new platform
adds a bridge and its fixtures, never another reply workflow. The one exception is
deliberate: a [platform operation](administration.md) keeps the platform's own name.

## Without an account

A bridge always runs, and one whose platform is [not set up](../system/connections.md#how-one-stands) waits. It
is healthy, says that it is not set up, and starts none of the platform's own machinery. Given its credential or
linked, it goes on from there without being started anew; paused, it closes the session and keeps it.

## Inbound

1. **Admission before capture.** The bridge reads an admission projection,
   generated from [access](../identity/access.md) and the
   resource registry by the same code the app uses to judge them, and
   limited to the registered group rooms with who may speak in each, the senders
   allowed a direct room, the account's own aliases and deterministic trigger
   facts. A message a bot wrote is captured like any other and [calls nobody](../identity/registration.md#bots-and-agents).
   The publisher asks the bridge for what only the platform knows: Nora's own account
   there and a server's channels. A room outside it produces no journal entry, no media and no queued
   work, with two exceptions that carry text alone and never enter a transcript: an
   [administration request](../identity/administration.md#registering-a-room) from an
   account the projection lists as allowed to register rooms, and a private message whose
   whole text is a step of [carrying a link](../identity/linking.md#carrying-a-code). The
   bridge judges their form and sender; the app judges the rest. No credential or full identity
   file is mounted into a bridge. A reload that fails keeps the last good projection
   and reports it stale.

   A room that is **denied** and access that is **unknown** are two answers. The
   publisher keeps the last good projection for a day after it was last confirmed
   when it cannot load its settings, across its own restarts, and is unhealthy, so a
   deployment that breaks them is refused. It keeps none where the instance's
   identities are [managed](../identity/access.md#two-records-one-meaning), or without one
   that it confirmed: it then publishes that access is unknown. So it does at once when
   managed grants cannot be read. It reads them itself, with no right to change them, so
   the list does not depend on a running Nora. While it is, no bridge
   captures anything, because a body
   may belong to a room that is denied. A bridge whose platform holds what is not
   confirmed, as [Telegram](telegram.md#inbound-events-and-durable-capture) does, leaves
   it there; any other counts each event it drops, by platform and reason and without
   content, and logs each outage once. What is dropped for a denied room leaves nothing.
2. **Normalise once.** A native event becomes one typed event: a message with
   its mentions, quote facts and media, an edit, a deletion, a reaction, a
   native observation or a summons. The app rehydrates this value and never
   parses the raw text again. Its identity is a stable key over platform,
   account, conversation, kind and the upstream message, revision or
   transition, so a replay is recognised and a body hash is never the
   identity.
3. **Capture commit point.** The bridge appends the event to its journal and
   syncs it before anything else. The journal is a retry spool for the
   hand-over, not a second record. One owner keeps its end in order: nothing is
   written behind what a crash or a failed write left of a line, because there it
   would become damage that no reading passes. While the disk refuses the journal,
   the bridge says so in its health and tries again by itself. What it has taken
   already waits in memory, goes on to Nora from there, and is written first. It
   takes no more where the platform keeps the rest: Signal's and WhatsApp's
   bridges close the connection, Telegram's confirms nothing. Discord's and
   Instagram's stay connected, and only a process that ends meanwhile loses what
   its memory held. Beyond a bound in memory an event is refused, never the oldest
   dropped.
4. **Hand-over and receipt.** The journal hands its events over in order,
   one at a time, to the queue or to `intake`. An event is *handed over* when
   Nora owns it durably: `intake` answers only once her record of the event and
   its work is durable, and the queue holds an entry until the reader has made
   that record. Either way a repeat is recognised by its source and acts once.
   Over `intake` the bridge keeps how far it has handed over, so a restart
   sends nothing Nora already holds; a lost place means sending from the start.
   An event Nora refuses as broken or too large is **set aside** for the
   operator, as evidence the bridge keeps and Nora does not, and never holds up
   the ones behind it. The operator sees how many are set aside and the age of
   the oldest, in the bridge's health and in `system`, and can have them sent
   again. A queue entry has left its bridge, so one the reader can never record is set
   aside by the app, bytes and reason, in her delivery records, and acknowledged only then.
   There an unknown version is the entry's own fault. A store that is away sets nothing
   aside. Over `intake`, a refusal that says the instance is wrong, not the
   event (not signed in, not allowed, a version Nora does not know), holds the
   journal where it is while capture goes on. A queued receipt, such as a
   reaction, means *queued*: handed over, by either route, and nothing more. It
   is sent only for an addressed event from an admitted sender, once the event
   is handed over, and never for a room or sender the policy denies. Over `intake` none is
   sent for an event set aside; on the queue it may be, as the entry is judged only later.
5. **Ownership until durable.** The app keeps a queue entry pending until the
   event's ingest and turn are finished, or each piece of deferred work has a
   durable owner. A swallowed failure is a typed outcome (done, intentionally
   skipped, retryable, retained, uncertain), never a silent success. Policy
   and identity are checked again when the backlog is consumed and before every
   effect; a revoked grant cancels the work. Where they cannot be checked, the event
   waits its turn for as long as that lasts. Waiting is not a failed attempt, and no
   number of them gives the event up. A turn that has already acted, by a relay or a
   reminder it set, waits only briefly and then ends unanswered, because running it
   again would do that twice.

Events from different conversations run in parallel. Within a conversation,
ingest keeps arrival order, so an edit cannot be recorded before the message it
edits, while recording later input never waits for a model turn in progress.

**Limits.** The journal and the hand-over guarantee continuity across app stops and replacements.
It cannot recover what the platform delivered before the bridge captured it, a
destroyed disk, or exactly-once effects a destination cannot provide.

## Outbound

Every send, reaction and edit is an [act](../cognition/acts.md) with a stable
identity reserved before the platform call. The bridge returns one of
*complete* (the platform took it), *rejected* (definitely not submitted, with whether a
retry may help), *unsupported* or *uncertain*, as [Nora's API](../api/conventions.md#operations) names them. An act that never began, because the bridge is away or could not reach its platform or its records, is asked again under the same identity within the turn's time. A bridge that is asked to stop takes no act in any more, lets those under way end for a few seconds, keeps what its platform has given it, and leaves; an act that it had to cut off is uncertain. An uncertain act is never resent; it is
read back through its identity where the platform allows, and is otherwise
unknown. A work-bound action is fenced by its owner's generation, so a reclaimed
lane cannot repeat an effect under a stale claim.

- Targets are platform-qualified; a target whose platform does not match the
  bridge is refused before any effect.
- Quote and reaction references are opaque and typed per platform. One
  platform's handle is never derived from another's.
- A reply that spans several native posts keeps every handle the platform gave in send
  order, and any of them resolves to the same recorded message. A rejected or
  uncertain delivery mints no handle and claims no count.
- A decoration a platform cannot show degrades to plain text; unsupported media
  or a reaction a platform cannot carry fails visibly and never fakes success.
- An **animation** is a GIF everywhere in Nora: what makes, finds and keeps one knows no
  platform. The app's client of the bridges (`nora/platform/bridge/animation.py`) knows the form
  each platform plays: Signal, Discord and Instagram the GIF as it is, WhatsApp only a silent
  looping video, and Telegram's bridge none, as it takes no files. Where a video is needed the
  client makes it from the GIF, which stays what is kept, and the contract marks it as an
  animation, so no bridge guesses that from a type or a name. The app makes it because it has the
  media tools and a bridge has none. An animation that cannot be made, or that a bridge cannot
  show as one, refuses the whole send: a still picture would pass for it.
- Changing a room or server itself is a [platform operation](administration.md).
- A bridge can create a native poll and cast Nora's vote in one, where its
  platform allows. A poll is speech: its question and options pass the same
  outbound checks as a reply, each alone and all together. A turn posts one when
  a member asks for it, and a proactive pass when its due intention does. Each
  platform's own limits are checked before the call, and a platform that cannot
  carry the act refuses it before any effect.
  A poll or vote of hers that the platform took is captured by its bridge as the
  [observation](observations.md) a member's would be.
- Roster, channel and presence reads carry their observation time. A roster
  that cannot be read in full is unavailable, never a smaller list.

## Media

Admitted media is held in the bridge's custody before its event is journaled,
so the event names the bytes or the explicit reason they are unavailable. The
app copies the bytes into its own store and checks their hash before
anything depends on them. The bridge releases its own as said
[below](#what-a-bridge-keeps). How custody and reading work is the media bundle's
subject; this bundle owns only the handoff.

## What a bridge keeps

A bridge is the way of what people write, never its archive. What it captured goes seven days after
it came in, once Nora has finished with it; the days are for whoever has to look into a fault. Then its line leaves the
journal, and with it each file that no remaining line names: what people sent, what Nora sent, and
what the platform's own client downloaded.

- **Finished** is told by the hand-over and never guessed: the queue entry is acknowledged, or over
  `intake` the event is handed over and its record is over. Whatever is not known to be finished stays,
  however old, with its files, and the bridge's log says so once. An event set aside keeps its files too.
- Nothing waits for the clearing. A fault in it leaves the journal as it was, and it is tried again. The files go first,
  for a shorter journal is written beside the old one and needs room. Without room it is not begun, and a copy that did
  not become the journal is taken away, so the clearing never fills the disk that messages arrive on.
- An installation from before it holds what may be the only copy of a file Nora could not store. There
  the first clearing waits until whoever runs her allows it; from then on, and in a new installation from the
  start, it goes by itself. A leave taken back stays so, also after a restart.
- A restart therefore sends no more than the last week again. What a reaction or a title was before that is
  forgotten: a late repeat of it is recognised by the queue or recorded once more, never as something new to answer.

## Trust boundary

Bridges and the app talk over a private network. Each service proves itself with a
credential of its own ([callers](../api/callers.md#who-is-asking)), so a bridge is known
as that bridge and reaches only its own account's scope; no bridge publishes a port. A bridge uses the queue or `intake`,
its own session state, its own journal and the action records it writes in Nora's database, never
the graph or the model settings. The main process [opens a bridge's credential](../system/connections.md#credentials)
to hand it over and uses it for nothing. The one exception
to the port, the journal and the credential is Telegram's bridge
[where nothing runs between messages](telegram.md#where-nothing-runs-between-messages).

## Why this shape

- **Independent bridges** keep a release of the app from dropping the
  platform's session or its connection to a voice channel.
- **A durable journal and an ordered hand-over** make the loss window explicit:
  before capture, nothing is promised; after it, nothing is dropped.
- **One contract** keeps platform code out of cognition and makes every
  platform's failure look the same to it.

## Platform files

Each platform file uses the same sections, in order: account and service
boundary, identity and admission inputs, inbound events and durable capture,
outbound effects and receipts, media and native observations, liveness and
recovery.

| file | platform |
|---|---|
| [signal](signal.md) | Signal |
| [discord](discord.md) | Discord |
| [whatsapp](whatsapp.md) | WhatsApp |
| [instagram](instagram.md) | Instagram messaging |
| [telegram](telegram.md) | Telegram |

[Observations](observations.md) defines native events beyond speech;
[liveness](liveness.md) defines degraded and recovered platforms.
Social reads of Instagram and other networks are in the social bundle.
