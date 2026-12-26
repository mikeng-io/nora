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

## One set of blocks

A card is drawn from the same [blocks](../documents/catalog.md#one-set-of-blocks) as a document, by
the same renderer and under the same [security boundary](../documents/catalog.md#security-boundary).
There is no second vocabulary. The definition marks what only a card may hold:

| only in a card | what it is |
|---|---|
| a Map of named records | places the reader may see, or where people were at one moment |
| a Compare that carries an [offer](#offers) | the offer's options side by side, each with its button |
| an offer's options | the same choice as a row of buttons |
| a [draft](#drafts) | the exact words, to approve |
| the way to a record | a thread, a person, a place or a document, to open |

- **The words stand alone.** A message reads complete without its card. Where a
  surface cannot show cards, the words are the message, with a link to the portal
  when the card holds more.
- **A card is refused like a document is**, with a reason she can repair. When it
  cannot be repaired the words are sent without it, and she is told so. Words that a
  card held back go out alone when the turn ends, unless a later answer took their place.
- **It is screened as its reader sees it**, when it is sent and when it is read: with its
  references and markup resolved, and the numbers it draws. It is judged on its own,
  whatever is wrong with the words. Coordinates in it are withheld as they are in her words.
- **It is said in the [portal room](../identity/direct-messages.md#the-portal-room)
  alone**, under words said there. It is kept with its line and goes with it: whoever may
  not read the line reads neither the card nor its pictures.
- **She reads back what it said.** A later turn in the room shows her the start of a
  card after her words, so *the second one* has a subject.

## Records are named, not copied

A card that shows a thread, a person, a place or a document names it by the handle
she was shown. The portal fills it in when it is read, with what *that reader* may
see now.

- She cannot put a fact on a card under a record's name. What the record says
  comes from the record.
- A thread or a person is refused unless its handle was shown to her in that turn. A document
  is refused unless it is one of this room that the person may read. One of another unit or
  room reads exactly as one that does not exist. The card keeps the record's own address,
  and access to it is asked where the record is read, never by the card.
- A Compare that carries an offer takes its options and their names from the offer. What she
  adds beside each, such as how long it takes, is hers and stands as her own words.
- A record the reader may not see, or that is gone, shows as unavailable. One that Nora has no
  route for yet is left out. The rest of the card stands, and a lone link stands without a frame.
- A record shows its current state and its age. Her words stay as she wrote them,
  so a card may have moved on from its sentence; it says when it has. A thread that is over and
  a document that was archived are still found, though no list holds them.

## What a card can do

| control | effect |
|---|---|
| look: tick, expand, enlarge a picture, choose a stop | nothing leaves the device |
| open | goes to the thread, person, place or document |
| ask | opens the [conversation](chat.md#asking-about-what-is-on-screen) about it |
| pick | answers an offer |
| approve | sends a draft |

The set is closed. A card names no address to call, no operation and no
consequence of its own, so a wrong or hostile card can at most offer a choice that
a person then has to make. Nothing on a card grants access, consents, forgets or
manages. It holds no link and no number to call either, in a row or in its text: *open*
leads to a record and to nothing else.

## Offers

An offer puts a fixed set of options to named people about one open intention. It
is fixed when it is sent: changing an option is a new offer, which replaces it, and
the old one names the new. A **choice** is between options of its own. An
**invitation** asks who comes, and its options are always going, maybe and no.

A **pick** is the person's own explicit item: they chose this option, of this
offer, then. It needs no reading, because the option was settled before they
chose it.

- The question and the options pass the guards a [draft](#drafts) passes, for the room
  of the matter, before the offer is made.
- The picks of one offer fold into a current head, as the votes of a poll do
  ([observation](../cognition/observation.md#aggregates)). The intention's
  condition is a predicate over that head, such as *everyone asked has picked*, so
  code closes it with the head as witness. A pass interprets nothing. An offer that suggests
  something names the options that take it up: it is done when one of them is picked, and dropped
  when everyone asked has picked another.
- A pick may be changed while the offer is open. The latest stands, and the
  earlier one is kept.
- An offer is open while the intention that waits for it is, and until the time it was
  given, if any. The thread of its matter carries it while it is open, however deep the
  step it is about lies. A pick after that changes
  nothing, and a person who may see the matter still reads what was picked.
- A pick belongs to the room of the matter. The portal says who will see it before
  it is made. Only a person the offer is put to, who may speak there, can pick.
- The portal shows a pick as recorded, which it is. What Nora does about it
  follows: a pick on an open intention is an
  [urgent](../cognition/observation.md#stimuli) stimulus, and a due intention
  fires as any does. The offer itself is Nora's own act and wakes nobody.
- An answer given in chat, *let's do Harbour*, counts as that person's and nobody
  else's. The pass that reads it proposes the item as their choice of one option;
  code admits it only if they wrote it in the matter's room after the offer was
  made, and folds it into the same head as a pick. So one person's answer never
  settles what several were asked.

## Drafts

When someone asks Nora to tell a room something, she can show the words first. A
draft is the exact text and the room it is for. Only the person who asked reads it.
One asked for in the portal names the line that asked, and stands under the last thing said on
it; one asked for in another chat stands on Threads while it waits.
They see which room it is for, by name and network; a room without a name gets none.

- Approving it is that person's instruction to send those words. The fire path
  delivers them unchanged, as a [relay](../identity/rooms.md#addressing-and-relay)
  attributed to the asker, after the guards run against the room as it then is.
- No model runs between the approval and the send, so what was approved is what is
  said. Any change makes a new draft, and the one it replaces can no longer be
  approved. One person has at most one draft waiting for a room, wherever they asked.
  Whoever approves the older one is told that nothing went out, and is shown the newer words, which
  need a yes of their own.
- What Nora read to write the words is known only to the pass that wrote them. So
  when the draft is made, the words are held against the rows of memory that pass
  read, quoted as written, by what the room they go to may hear: nothing internal,
  nothing from a direct room, and nothing of a location where the room has none.
  The asker reads the rest before approving it. What the asker wrote in the
  message that asked is theirs to pass on. Before they leave only what
  the words show by themselves is asked again: doctrine, identifiers and the room.
- Saying the same words there another way, as when the asker tells Nora in chat to
  send them, ends the draft. When it is not known whether they were said that way, the
  draft reads as not known too, so that approving it later cannot say them twice.
- An approval is used once and lapses with its draft. A draft lapses when it was not
  approved in time. An approved one that could not leave soon after is reported as not
  sent: words are never said long after they were meant.
- The asker's right to speak in the room is asked when they approve and again before
  the words leave.
- A refusal by a guard is reported to the asker, never worked around. Once a send has
  begun, only proof that nothing left makes it a refusal. Any other end is reported as
  not known, and is not tried again.
- A draft rests on the message that asked for it. Forgetting that message removes a
  draft that still waits. One that has ended is kept for 30 days.
- The card shows the words as the room hears them, with the asker's name, and what
  became of them. One that may have arrived is never offered again.

## Why this shape

- **References over values**: a card built from copied values would age, could
  misquote, and would show every reader what one reader may see.
- **An offer folds like a poll**: the graph already closes an intention on a poll's
  result. A second kind of answer would need its own rule.
- **No general actions**: a card that could name an operation would let any text
  that reaches a model reach an operation through one careless tap.
