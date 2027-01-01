---
class: design
subject: how WhatsApp joins Nora through a companion-device bridge
owns:
  - whatsapp bridge: the service that holds the dedicated account's companion session and normalises its native events
area: platform
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
  - {to: docs/design/platform/observations.md, rel: uses}
---

# WhatsApp

## Account and service boundary

The WhatsApp bridge is a small service speaking the companion-device protocol.
It publishes no public listener and uses its own service credential. Only
its own session state and its capture stores are visible to it, never Nora's
database or model configuration.

Nora uses a **dedicated account**, never a person's own. It is conversational:
no campaigns, no broadcasts, no outbound automation to unknown people. Calls
are never answered. Pairing links the account and puts its credentials in the
bridge's session store; losing that store requires re-pairing and does not
touch Nora's record. The first time, whoever [connects it](../system/connections.md#how-each-is-made)
[scans a code](#the-first-account) with the phone of that account, and is then shown its number. A logout stops reconnecting and leaves health able to say
the account is unpaired. Credentials never reach logs, traces, fixtures or the
model. An official business integration would be a different account and trust
design, not a configuration of this bridge.

## Identity and admission inputs

- A phone address and a local identifier (LID) are different identity kinds
  that can name one account. The bridge keeps the mapping in both directions and
  carries whichever forms it knows for senders, mentions, quoted participants
  and Nora's own aliases; one is never formatted as the other.
- A person resolves through [identity](../identity/identity.md). An unresolved raw
  address matches no identity and fails closed; in a group room it matches only
  what [access](../identity/access.md) allows *anyone*.
- A group room is the native group chat. A direct message travels on the resolved
  phone chat when known to be [still that account's](../identity/identity.md#identifiers),
  and the raw LID chat otherwise, and resolves through its
  sender to that identity's [account room](../identity/direct-messages.md).
  Addresses are normalised once before policy matching, so two spellings never
  make two rooms, a missed identity or a silent denial.
- Rooms are denied by default. Admission does not imply location, tool,
  public or proactive permission. An outbound direct address is limited to
  declared identity accounts, with the narrow exception of a requested one-time
  code under its own purpose and rate limits.
- A reply to an older unknown parent keeps the reply relationship and invents
  no parent text. A voice note's engagement follows the ordinary media policy,
  not a keyword in a transcript.

## Inbound events and durable capture

Admission comes first: a denied room produces no journal, media or queued work.
An admitted event is normalised once with its source scope, object and actor
references, source time and native ordering, then journaled; the journal append
is the commit point and waits for neither the hand-over, a model nor a receipt.
Replay publishes in order without overtaking an older entry or repeating a
confirmed one.

A native event with no clock or with a reused key is kept in a committed-state
ledger, for as long as the bridge [keeps its events](README.md#what-a-bridge-keeps). A true repeat and a stale replay cannot always be told apart; an
ambiguous event is retained for diagnosis, neither handed over nor folded. The hand-over
is the one way what people write reaches Nora.

## Outbound effects and receipts

Each effect is reserved under a stable action identity before native work, and
a replay returns the recorded outcome. A confirmed action keeps every native
post handle in order for later edits, reactions and audit; an unconfirmed one
keeps none. A definite refusal is told from transport uncertainty, and only a
failure that cannot have taken effect may be retried. Text and attachments of
one reply share the action but remain separate native posts. A quote the
platform cannot carry degrades to an ordinary reply. Audio is claimed as a voice
bubble only when it was sent as one. WhatsApp shows a GIF file as
a still picture, so an [animation](README.md#outbound) goes out as the silent
video that the contract marks as one; a video without the mark stays an ordinary
one. A poll is sent natively and its secret is
kept like a member's, so votes on it can be read. Voting is unsupported: the
companion library has no outbound vote and an encrypted vote is not built.

## Media and native observations

Attachments are downloaded into custody before the event is journaled. A voice
note's native flag can admit an engagement occasion even when transcription
fails, but the reply then says the content is unavailable instead of answering
an imagined transcript. Contact cards are reduced to bounded fields and no
shadow media archive is kept. A message's event says whether its sender
meant it to vanish, by a timer or by opening a single time; one from before the
bridge said so leaves that unknown.

Reactions, edits, withdrawals, polls, contacts, scheduled events, pins,
membership and room metadata enter as typed events
([observations](observations.md)). A poll keeps the secret material needed to
read later votes within its room; a vote without it is unavailable, not a
guessed option. A text-bearing edit or service message keeps both the
delivered utterance and the target it concerns. Native clocks are kept per
field where they exist.

## Liveness and recovery

Process health, pairing, socket connection, event freshness, queue depth,
journal failure and action outcomes are separate readings. A logged-out or
half-paired account degrades WhatsApp alone, and re-pairing, done by a person,
recovers it without restarting the app ([liveness](liveness.md)). Typing never
becomes evidence or a wake.

## Linking again

An account that WhatsApp signed out is linked again by whoever may manage
[credentials](../identity/access.md#the-access-model), in [the control panel](../web/control-panel.md#connections) with
[fresh proof](../web/sign-in.md#fresh-proof), or by the operator on the host. It is done with a code to
scan, never with a phone-number pairing code.

```
page ── asks, with a key made for this ──► public door ──► request row
                                                             │
page ◄── reads the sealed code ◄── request row ◄── running Nora ◄──► bridge
```

- **The public door never talks to the bridge.** It records who asks and the public half of a key
  that their browser made. Running Nora carries the request out and writes back how it stands.
- **Only that browser can read the code.** Nora seals it for that key before it is written, and the
  row holds it only while it is shown. It is in no log and no trace.
- **It lives as long as somebody looks.** Reading how it stands keeps it going and brings each new
  code. Soon after the last look it ends, and so it does after some minutes at most. A new request
  ends the one before.
- **Only while the account is signed out**, so an account that works cannot be replaced.
- **Only the number that was linked before.** The bridge learns whose phone it was before it
  completes the link, and hangs up on any other. Another number is linked at the host alone. Where the earlier number is not
  known, nothing is linked and the host is the way too.
- **The old session stays until the new one works.** The new one is made in a directory of its own.
  The bridge starts anew with it and goes back to the old one if WhatsApp turns the new one away
  before it was ever open.

## The first account

Where Nora never had an account on WhatsApp, the same way links the first one, whatever its number. Having its phone
at hand and scanning with it is what says that it is meant, so nothing is asked after that.

- **Whoever asks holds [every management action](../system/connections.md#how-one-stands)**, and not only *manage credentials*. The
  door records that with the request. One who loses any of them while the code is shown is shown it no more.
- **Her own record says that it is the first**, and running Nora asks it again at each step. Where it can't be read nothing
  is linked. A bridge whose store is empty is no proof: an account that was there stays on record, and the next phone is
  then not taken for the first.
- **The bridge has to agree.** It links a first account only where it never had a session, so the word of Nora alone
  replaces none.
- **Which account it became is on record before anybody is told that it is linked.** From then on only that one is linked again.
