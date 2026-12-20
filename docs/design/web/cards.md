---
class: design
subject: "cards: the interactive part of Nora's message, the offers she makes on them and the drafts a person approves"
owns:
  - card: "a small closed specification Nora attaches to a message, naming records the reader's portal fills in"
  - offer: "a fixed set of options Nora puts to named people about one intention"
  - pick: "a person's own explicit choice among an offer's options, recorded as their item"
  - draft: "the exact words Nora proposes to send to a named room, sent unchanged if the asker approves them"
area: web
links:
  - {to: docs/design/documents/catalog.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
---

# Cards

A card is how an answer becomes something a person can use: two places side by
side on a map, a plan with the open question on it, a chart that answers *how
often*. Nora composes it as part of a message. It is content she authors, never
markup, and it passes the message's guards with it.

## One catalogue

Cards use the [document catalogue](../documents/catalog.md): the same components,
checker and renderer, under the same [security boundary](../documents/catalog.md#security-boundary).
A card adds two things a document may not have: records named by reference, and
offers. A component only one of them needs is marked so in the catalogue; there is
no second vocabulary.

- **The words stand alone.** A message reads complete without its card. Where a
  surface cannot show cards, the words are the message, with a link to the portal
  when the card holds more.
- **A card is refused like a document is**, with a reason she can repair. When it
  cannot be repaired the words are sent without it.

## Records are named, not copied

A card that shows a thread, a person, a place or a document names it by the handle
she was shown. The portal fills it in when it is read, with what *that reader* may
see now.

- She cannot put a fact on a card under a record's name. What the record says
  comes from the record.
- A record the reader may not see, or that is gone, shows as unavailable. The rest
  of the card stands.
- A record shows its current state and its age. Her words stay as she wrote them,
  so a card may have moved on from its sentence; it says when it has.

## What a card can do

| control | effect |
|---|---|
| look: switch, filter, expand, move the map | nothing leaves the device |
| open | goes to the thread, person, place or document |
| ask | opens the [conversation](chat.md#asking-about-what-is-on-screen) about it |
| pick | answers an offer |
| approve | sends a draft |

The set is closed. A card names no address to call, no operation and no
consequence of its own, so a wrong or hostile card can at most offer a choice that
a person then has to make. Nothing on a card grants access, consents, forgets or
manages.

## Offers

An offer puts a fixed set of options to named people about one open intention. It
is fixed when it is sent: changing an option is a new offer, which replaces it.

A **pick** is the person's own explicit item: they chose this option, of this
offer, then. It needs no reading, because the option was settled before they
chose it.

- The picks of one offer fold into a current head, as the votes of a poll do
  ([observation](../cognition/observation.md#aggregates)). The intention's
  condition is a predicate over that head, such as *everyone asked has picked*, so
  code closes it with the head as witness. A pass interprets nothing.
- A pick may be changed while the offer is open. The latest stands, and the
  earlier one is kept.
- A pick belongs to the room of the matter. The portal says who will see it before
  it is made. Only a person the offer is put to, who may speak there, can pick.
- The portal shows a pick as recorded, which it is. What Nora does about it
  follows: a pick on an open intention is an
  [urgent](../cognition/observation.md#stimuli) stimulus, and a due intention
  fires as any does.
- An answer given in chat, *let's do Harbour*, counts as that person's and nobody
  else's. The pass that reads it proposes the item as their choice of one option;
  code admits it only if they wrote it in the matter's room after the offer was
  made, and folds it into the same head as a pick. So one person's answer never
  settles what several were asked.

## Drafts

When someone asks Nora to tell a room something, she can show the words first. A
draft is the exact text and the room it is for.

- Approving it is that person's instruction to send those words. The fire path
  delivers them unchanged, as a [relay](../identity/rooms.md#addressing-and-relay)
  attributed to the asker, after the guards run against the room as it then is.
- No model runs between the approval and the send, so what was approved is what is
  said. Any change makes a new draft.
- An approval is used once and lapses with its draft. A refusal by a guard is
  reported to the asker, never worked around.

## Why this shape

- **References over values**: a card built from copied values would age, could
  misquote, and would show every reader what one reader may see.
- **An offer folds like a poll**: the graph already closes an intention on a poll's
  result. A second kind of answer would need its own rule.
- **No general actions**: a card that could name an operation would let any text
  that reaches a model reach an operation through one careless tap.
