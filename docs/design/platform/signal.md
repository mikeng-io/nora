---
class: design
subject: how Signal joins Nora through a wrapped signal-cli account
owns:
  - signal bridge: the wrapper that supervises the unmodified signal-cli and owns capture, hand-over and the platform contract for Signal
area: platform
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
---

# Signal

## Account and service boundary

The Signal bridge supervises the unmodified `signal-cli` executable and adds
capture, hand-over and the common platform contract around it. The executable's
own account and device store stays where it is and is private to the bridge;
nothing else holds Signal keys. The first time, whoever [connects it](../system/connections.md#how-each-is-made)
scans a code with the phone of the account, and Nora becomes a device of it. After that the account is never relinked, re-registered,
unlinked or moved by Nora herself: only somebody's explicit act disconnects it or links the same account again. The executable's raw control interface is reachable
only inside the bridge.

Receiving is started in the mode that delivers what arrived while it was down,
and only after the bridge's journal has proved it can append and sync. Without
that mode every message is lost.

## Identity and admission inputs

- A sender arrives as a Signal account identifier and resolves to a person
  through [identity](../identity/identity.md). An unresolved sender
  matches no identity; in a group room it matches only what
  [access](../identity/access.md) allows *anyone*.
- Group rooms are Signal groups, admitted by policy; an
  [account room](../identity/direct-messages.md) is admitted only for an allowed
  identity. The admission projection is the shared one
  ([platform](README.md#inbound)).
- Signal addresses a message by its author and its sent time. That pair is
  the identity of a message, a quote target and a reaction target.

## Inbound events and durable capture

The bridge subscribes to the executable's event stream continuously and
journals each admitted event before anything else
([platform](README.md)). If capture breaks, the bridge stops the executable and
exits rather than leave a healthy-looking daemon draining messages it cannot
keep. A failure of the hand-over alone may continue capture while the journal holds
every event.

Signal offers no transactional hand-off, so a message delivered to the
executable before the journal records it is outside the guarantee.

- An **edit** names its target by sent time. A later edit names the previous
  revision's sent time, and a reply to an edited message quotes the revision's
  time, so the bridge and the conversation record resolve revision times back
  to the original message ([conversation](../conversation/README.md)).
- A **reaction** names its target, its reactor, the emoji and whether it is a
  removal. Signal gives a reaction no revision, so the bridge keeps the last
  observed state per target and reactor; add, remove, add is three events, and a
  replay with no distinguishing identity is retained as ambiguous, never
  guessed.
- In a message body each mention is one placeholder character; the structural
  mention list is what identifies Nora.

## Outbound effects and receipts

Text, quoted replies, reactions, attachments, polls and poll votes go out
through the platform contract. A vote replaces her earlier selection, so each
vote on one poll carries a higher count than the last. A quote names the author and sent time of its target. A confirmed
send returns the sent time that identifies the message later; an unconfirmed one
returns none and is never resent. A reaction is also an act with its own
identity.

## Media and native observations

Attachments are held in bridge custody, and signal-cli keeps its own download of each; the bridge
releases both ([platform](README.md#what-a-bridge-keeps)). Reactions, edits, deletions, polls, votes and pins
enter as typed events ([observations](observations.md)).

## Liveness and recovery

A Signal account that is logged out or whose daemon is unreachable degrades
Signal alone ([liveness](liveness.md)). Process health, daemon connection,
capture health and queue depth are separate readings.
