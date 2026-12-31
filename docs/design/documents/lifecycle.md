---
class: design
subject: document publication, owner and audience, revisions and lifecycle
owns:
  - revision: "an append-only snapshot of a document that names the base it read"
  - document lifecycle: "active, archived and deleted, with restoration as a new revision"
area: documents
links:
  - {to: docs/design/documents/README.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Publication and lifecycle

## Owner and audience

**The room owns a document.** It belongs to the room it was made in and is changed only
from there. Who asked for it, and who wrote each revision, is history and gives no access,
except in a room that names nobody.

| audience | who may read it |
|---|---|
| **its room**, how every document starts | the people that room names |
| **its unit**, once shared | also the people any other shared room of the unit names; never another unit |

- Access is evaluated from current policy on every read, so a revocation takes effect
  without a process restart.
- **A room names the people allowed to view it by name.** One that *anyone* may view, or
  where nobody is allowed view by name, names nobody. What is made there is read and changed only by the
  registered person who asked for it, for as long as they may use that room, and it is
  not shared. Nothing is made there for someone Nora does not know. A room whose
  people could not be read is unavailable, never taken for an open one.
- On a person's own pages a document is read as it is in its own room, so a source that could not
  be placed closes it to nobody who may read that room's documents.
- **It stays with the unit it was made in.** A room that moves to another unit or is retired
  takes no document with it: its documents are unavailable and their sharing has ended, and only
  the same room back in the same unit opens them again, unshared.
- **A person shares it, Nora never does unasked.** Someone its room names asks for it, and Nora
  says who will then be able to read it. Taking it back works the same way and holds from
  the next read.
- Sharing shows the whole history, not only the latest text. The person who asks may open what
  their room said. What rests on another room, a direct room, a location or a source marked with a
  tighter limit is not theirs to open, nor is a revision whose sources are not known: sharing is
  refused, and Nora may make another document without it.
- **Reading is not changing.** From another room a shared document is found, read and
  linked. Work built on it there is a new document of that room.
- A document made in a [direct room](../identity/direct-messages.md) stays sealed with
  its holder: it is read from both of their direct rooms, changed only in the one it was
  made in, and never shared. From a direct room Nora reads the unit's shared documents its
  person may read, and changes only that room's own.

An unknown document, a document of another unit and a document the viewer may
not read share one not-found answer. Room names are shown only to viewers who
belong to the room; platform conversation ids never appear in payloads.

## Keeping rooms apart

Rooms are kept apart when a document is written and whenever it is read.

- Reflection reads the whole unit and writes no document. It commits an intention, which shows
  only [where all its evidence may show](../cognition/boundaries.md#scope).
- The pass that writes works in the owning room, from that room's context. **Each revision keeps the
  other rooms its pass looked into**, and those a job's launching pass had looked into come with
  its brief. It is written only if each of those rooms names everyone who may read the document
  now: its room's people, the rest of the unit if it is shared, or the one person who
  keeps it in an open room. It is the test a [message's row](../cognition/boundaries.md#scope) passes.
- What a pass was shown without looking for it passes on only the rooms it is from; what the pass
  looked up itself passes on every limit it has, such as whose whereabouts it tells.
- **The test is made again on every read**, for the current text, its history, search and media alike. Someone who joins the
  room later, or reads after an old revision is restored, never opens another room's words that
  way: a revision they may not read makes the document one they may not read. A check that cannot
  be made is unavailable.
- Evidence with a tighter limit than the document's audience is left out of the text, its
  revisions, its summary and its reasons for a change. Wording Nora was shown as internal
  is refused there by code when it is repeated as written.
- What code cannot see is a source that was reworded and not named. Not doing that is doctrine, not a
  code guarantee.

## Unasked work

A due intention grants a proactive pass the same work from its resolved
destination: read, create, revise, archive, restore and delete, never share. Every operation
intersects the unit with current explicit audience policy. Missing authority
makes the operation unavailable.

- **Nobody is impersonated.** A document made when nobody asked records the
  room, pass and intention that made it, and names no creator. In a wildcard
  room nothing is made unasked.
- **A change cites what it rests on**: the message, page or claim that made the
  earlier text wrong. A page alone never causes one: the intention behind unasked
  work rests on something a member of the unit said or did.
- **Archive before delete.** Unasked, Nora deletes only a duplicate, a document
  another has replaced, or one a person asked her to remove. Each is
  restorable.
- **No silent surprise.** Reflection, answering the deed of an unasked change,
  opens the intention to mention it when it next comes up. A document's own
  history shows that Nora made the change, and why.

## Links and reads

Document links are minted from a public origin and an opaque handle resolved
among documents the viewer may read. No origin means no URL is returned and no
host or path is invented. Handles are addresses, not secrets; visibility still
decides what resolves.

The document block supplies a small current index of the documents made in the
room; the unit's shared others are found by search. Each entry has its title, id,
revision and age, plus a bounded put-away section for restorable
work. A read presents the current revision as text in reading order.
An editor can request its structured form instead. Both views enforce the
readable limit and omit service-resolved map coordinates. The structured
view also bounds the size of the JSON it returns.
A failed read renders unavailable, never an empty index that claims no
documents exist.

Publishing or revising includes reading the saved identity and revision under
the same authority. This check consumes no discretionary lookup. Success gives
Nora the saved text. A failed check reports the save without a link and never
repeats the write. The delivery layer may
append or repeat a tool-returned link; it never accepts a model-authored
handle. A made-up link is removed, and an empty result is refused.

## Lifecycle and history

Revisions are append-only snapshots. A revision names the base it read and a
stale base conflicts rather than silently winning. The document's latest
revision is its current form; earlier revisions and their media stay readable
under the same gate.

Archive removes a document from the ordinary list and room index while keeping
its direct read. The portal lists archived documents apart, and an archived one says on its page and
on paper that it is. Delete hides it from every person-facing read while retaining
revisions for restoration. Active is a new state transition, not an edit to an
old row.

Restoration publishes an earlier spec as a new revision and rechecks it. It
cannot bypass a stale base, archive, deletion or a visibility refusal. Earlier
content is not redacted by editing it out of the current revision; hiding or
forgetting governs the whole document and its history.

A request to [forget](../cognition/storage.md#retention-and-forgetting) reaches a document through what it
holds, not through who asked for it. One that rests in any revision on what is to be forgotten is out
of every read, search and restoration. Other work of the room stays.

The portal changes a document only for someone who may change it from its room; a reader it was
shared with sees no such control and is answered as if it did not exist. A delete from
chat is restorable, while a forgotten document cannot be restored through Nora
or the portal.

## Media

Pictures resolve through the room's message sightings and media rows, including
web images Nora deliberately fetched and kept. A reference resolves to full
content hashes only after the room and media kind are validated; unknown,
ambiguous or unreadable resolution fails closed. Coordinates in a Map are
resolved by the service from place names, never copied from a person's live
position.

Media bytes are served only when the document and revision reference them and
the viewer may read them. Responses are raster-only, private, non-sniffed and
sandboxed; a missing or unreadable store is unavailable, not a broken-image
claim.

Long background research reports belong to delegated work, which returns a
document id through the same publication and read gates. They do not change
what a document is.
