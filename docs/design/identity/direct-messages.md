---
class: design
subject: a person's two private conversations with Nora, one across their linked accounts and one on her own surface
owns:
  - direct message scope
  - DM admission
  - direct room: "the sealed room of the primary unit for one identity's private conversation with Nora, owned by that identity and reached by no statement on the tree"
  - account room: "an identity's direct room for its conversation with Nora on its chat accounts, keyed on the identity"
  - portal room: "an identity's direct room for its conversation with Nora on her own surface, keyed on the identity and that surface, kept apart from its account room"
area: identity
links:
  - {to: docs/design/identity/rooms.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/chat.md, rel: uses}
---

# Direct messages

A direct message is a conversation between Nora and one identity. It happens in one
of that identity's two **direct rooms**, registered [rooms](rooms.md) of the primary
unit keyed on the identity rather than a platform chat. Its **account room** spans
every account the identity holds; its [portal room](#the-portal-room) holds what it
says on Nora's own surface. What a direct room reads, what it keeps and what may leave
it are the rules in [boundaries](../cognition/boundaries.md). This file owns how a
direct room is keyed, owned, admitted and kept continuous across a person's accounts.

## Ownership

**A direct room is owned by its identity.** Nora is the other party, never a
subject. Each line of it records, when it is written, the identity that holds its
address then, and that identity alone reads it back. A line whose holder was unknown
then, or that came from anyone but the holder and Nora, is read by nobody.

- Only its identity talks with Nora there, and only while allowed `direct`;
  nobody else holds any action on it.
- It is **sealed**: no statement names it, none on the primary unit, the instance
  or anywhere else in the tree reaches it, and nobody manages it.
- Whoever may [manage grants](access.md) on the primary unit decides only whether
  it may exist, by allowing or denying `direct` there. A deny of `direct` on the
  instance counts in that same verdict on the primary unit; it never reaches the
  room. Nobody but its identity decides what is said in it.
- What the holder controls stays the holder's: opting a platform out, and asking
  Nora to forget or dispute something.

## Admission

A DM needs an eligible identity, a supported platform, and the identity allowed
the **direct** action on the primary unit ([access](access.md)).

- The sender and the direct peer each resolve to the same identity
  ([identity](identity.md)). An unknown peer, or an identity not allowed **direct**,
  is refused before anything is recorded or run. The messages that
  [carry a link](linking.md#carrying-a-code) are the one thing still read from either, and
  they open no conversation.
- A platform is admitted by being supported for DMs, not by having a parser or a
  send route. Unsupported media is refused before custody.
- A platform can be opted out per identity, which applies to inbound work and to
  later sends alike.
- A message said on [Nora's own surface](../web/chat.md#one-conversation) is admitted
  on the identity alone, with no platform or account: it must be eligible and allowed
  **direct** when the message is said, and again when its turn runs.

## Keys and scope

A **DM scope** is a direct room's key in the primary unit: the canonical person id for
the account room, and that id with Nora's own surface for the portal room. Every
admitted account of that identity on every admitted platform shares the account room's.

- One transcript interleaves platform-marked lines from all linked accounts in
  arrival order. Independent per-platform pages are never joined and presented as
  one conversation, and arrival order claims no agreement between transport clocks.
- One turn slot per scope covers assembling the transcript, the pass, the guarded
  delivery and the state it updates. A message arriving on another platform is
  recorded and waits; it cannot run a simultaneous turn over the same transcript.
  Another person's scope is independent. A [live call](../voice/live-call.md#whose-call-it-is) takes no
  slot: what is said in it is recorded as it is said, and only what it asks for in writing takes one.
- A reply goes only to the inbound platform and the original direct target. Scope
  is a key for reading and serialising, never a destination or a fallback account;
  retries never choose another linked account.
- Quotes, edits, reactions and de-duplication keep platform-local keys, so a
  colliding id or time on another platform cannot cross.
- Operational identifiers in logs and traces are opaque; the native target stays
  inside the transport.

## The portal room

An identity holds a second direct room for what it says on Nora's own surface: the
[portal](../web/chat.md) and the [command line](../api/callers.md#the-command-line). It
is a direct room in every rule above, held, sealed and admitted the same way, on the
identity alone, with no account.

- **It is a conversation of its own.** Its transcript, its turn slot and its DM scope
  are apart from the room on the accounts. Neither transcript is shown, fed or delivered
  into the other, so nothing said on a chat account is replicated to the portal, and
  nothing said in the portal is sent to a chat account. Its person reads either through
  the [API](../api/README.md) by naming it, never both as one.
- **What Nora understands is the holder's in both.** What either room contributes reaches
  the other as it reaches its holder ([boundaries](../cognition/boundaries.md#scope)).
- It has its own computer workspace. Its documents follow
  [document lifecycle](../documents/lifecycle.md).
- Everything it owes, a reply or a delivery due later, is delivered in it, never to a
  chat account.

## When Nora writes first

Nora writes first in a direct room for one reason: its holder asked for it there, or she promised
it there in answer. It is a planned delivery like any other, on the [agenda](../agenda/README.md)'s
one path to speak.

- **It rests on the message that asked.** The pass that answers the holder plans it and cites that
  message. Reflection, and a pass of any other room, plan nothing for a direct room.
- **It goes to the direct room it was asked in**, whoever its holder has been linked with since, and
  to no other room or account. No group is asked for from here.
- **`direct` is asked again when it is due and just before the words go.** A no ends that delivery
  unsaid, with the reason recorded, and one that repeats goes on with its next time. An answer that
  cannot be read is tried again like any planned delivery that failed.
- **A plan made here that names another room is refused.** It would arrive here and nowhere else, so
  Nora learns it before she promises it. She offers a draft only where the person may speak in that
  room. The room counts by its reference, in whatever field, never by the words about it. A room the
  person may not see is refused exactly as one that does not exist. What waits until it comes up, and a matter of another room
  that is changed from here, may name one.
- **What the holder takes back does not come.**
- What she says is a line of the room, sealed like every other.

## Change and revocation

Revoking a grant or opting a platform out stops private reads and later sends. It
does not erase what was already disclosed. A person's request to forget or dispute
something hides it at once and keeps the request and its reason private.
