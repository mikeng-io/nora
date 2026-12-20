---
class: design
subject: document publication, unit scope, revisions and lifecycle
owns:
  - revision: "an append-only snapshot of a document that names the base it read"
  - document lifecycle: "active, archived and deleted, with restoration as a new revision"
area: documents
links:
  - {to: docs/design/documents/README.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Publication and lifecycle

## Unit scope

A document belongs to its unit and remembers the room and person it was made
for. Unless it is kept to its room, what is made in one shared room can be read
and worked on from any other shared room of the same unit, and from no other unit. Read access is evaluated
from current policy: the creator and the people any shared room of the unit
names may read it. A wildcard room names nobody. Policy revocation takes effect
without a process restart.

**Publishing is what shares it.** What people say in a room stays in that room
([boundaries](../cognition/boundaries.md#scope)); a document is written for the
unit, so it holds only what may show to all of it. Evidence with a tighter
limit, from a direct room, a location or a source marked so, is left out of the
text, its revisions, its summary and its reasons for a change, or the document
is kept to the room it was made in. The person asking may keep it to that room
too, and Nora says who will be able to read it.

A document made in a [direct room](../identity/direct-messages.md) stays sealed
there. From a direct room Nora reads the unit's documents its person may read, but changes only
that room's own: a change asked for in private would put private words before
the unit.

A due intention grants a proactive pass the same work from its resolved
destination: read, create, revise, archive, restore and delete. Every operation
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

An unknown document, a document of another unit and a document the viewer may
not read share one not-found answer. Room names are shown only to viewers who
belong to the room; platform conversation ids never appear in payloads.

Revisions are append-only snapshots. A revision names the base it read and a
stale base conflicts rather than silently winning. The document's latest
revision is its current form; earlier revisions and their media stay readable
under the same gate.

## Links and reads

Document links are minted from a public origin and an opaque handle resolved
among documents the viewer may read. No origin means no URL is returned and no
host or path is invented. Handles are addresses, not secrets; visibility still
decides what resolves.

The document block supplies a small current index of the documents made in the
room; the unit's others are found by search. Each entry has its title, id,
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

Archive removes a document from the ordinary list and room index while keeping
its direct read. Delete hides it from every person-facing read while retaining
revisions for restoration. Active is a new state transition, not an edit to an
old row.

Restoration publishes an earlier spec as a new revision and rechecks it. It
cannot bypass a stale base, archive, deletion or a visibility refusal. Earlier
content is not redacted by editing it out of the current revision; hiding or
forgetting governs the whole document and its history.

Portal state changes use the same read gate as the write gate. A delete from
chat is restorable, while a forgotten document cannot be restored through Nora
or the portal.

## Presentation and media

The portal lists and searches current revisions, renders them with the same
registry and offers ordinary, present, print and history views. These are views
of one stored spec, not new formats. Print uses the reader's browser rather
than a second server renderer.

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
