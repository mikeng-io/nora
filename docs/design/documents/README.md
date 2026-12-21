---
class: design
subject: a document is a closed JSON specification Nora writes for a reader and a fixed portal renders
owns:
  - document: "a small closed JSON specification the portal renders with its own primitives and theme"
  - document link: "the address of a stored document, minted by code after publication and never authored by the model"
area: documents
links:
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
  - {to: docs/design/documents/catalog.md, rel: uses}
  - {to: docs/design/documents/lifecycle.md, rel: uses}
---

# Documents

A document is a small, closed JSON specification Nora writes for a reader. The
portal renders it with its own primitives and theme; it is never model-written
HTML, CSS, JavaScript or a file exported from the computer.

## Parts

- **The catalog** defines the components, their meanings and constraints. One
  source feeds the checker, the renderer and the model's catalog guidance.
- **The checker** parses, normalizes, validates and extracts canonical text and
  hashes in Nora's container. Every transformation precedes the judgement that
  stores it.
- **The document store and publish service** own the audience, revisions,
  lifecycle, media references and link resolution. Only checked forms persist.
- **The document tools** let Nora read shared work and publish, revise or
  change state for a requester.
  They resolve the current document and base revision rather than trusting
  memory of an earlier turn.
- **The portal** lists, searches, renders and prints documents, exposes media
  under the same read gate, and presents one document as pages, slides and
  history without creating another format.
- **The creation skill and catalog guidance** teach what a finished document is
  for and how to compose it. The catalog itself is the authority for components
  and limits, not a second scenario-specific rulebook.

The subjects are [catalog and checking](catalog.md) and [publication and
lifecycle](lifecycle.md).

## Invariants

- The model supplies intent and structured content, never markup, styles,
  scripts, arbitrary classes or external code. A document allows no markup or
  executable content; a fixed renderer supplies all of that.
- Storage establishes that a document exists. Verification establishes what
  was saved. Only code can supply the link to a verified publication.
- Every stored form is the form that was checked. Canonicalization cannot change
  a valid document into a different valid document or into an invalid one.
- A document belongs to the room it was made in, which alone changes it. The people that
  room names may read it, and so may the rest of the unit once one of them
  shares it; one made in a direct room stays with its holder
  ([lifecycle](lifecycle.md)). The index, search, links and media follow the same audience. Every other viewer gets the same not-found answer as an unknown id, never an existence
  oracle.
- Revisions are append-only and edits name their base. Restoration creates a
  new revision; it never rewrites what an earlier reader saw.
- Media enters by custody reference, not URL. Bytes and page responses are
  served only when the viewer may read the document and the referenced media.
- A refusal is structured and repairable; a checker failure is unavailable, not
  a pass. A link to a missing document is not treated as a saved document.
