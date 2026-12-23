---
class: design
subject: a document is a closed JSON specification Nora writes for a reader and a fixed portal renders
owns:
  - document: "a small closed JSON specification the portal renders with its own primitives and theme"
  - document link: "the address of a stored document, minted by code after publication and never authored by the model"
  - ways to read: "the views the portal gives of one document: page, slides, paper, an older version and its list of contents, none of them another format"
area: documents
links:
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/agent/tools.md, rel: uses}
  - {to: docs/design/documents/catalog.md, rel: uses}
  - {to: docs/design/documents/lifecycle.md, rel: uses}
  - {to: docs/design/appearance/README.md, rel: uses}
---

# Documents

A document is a small, closed JSON specification Nora writes for a reader. The
portal renders it with its own primitives and theme; it is never model-written
HTML, CSS, JavaScript or a file exported from the computer.

## Parts

- **The blocks** are the one vocabulary of what a document may hold, and a
  [card](../web/cards.md) holds the same ones. Each has a purpose, closed inputs and one
  way to be drawn.
- **The checker** parses, normalizes, validates and extracts canonical text and
  hashes in Nora's container. Every transformation precedes the judgement that
  stores it.
- **The document store and publish service** own the audience, revisions,
  lifecycle, media references and link resolution. Only checked forms persist.
- **The document tools** let Nora read shared work and publish, revise or
  change state for a requester.
  They resolve the current document and base revision rather than trusting
  memory of an earlier turn.
- **The translator** turns a stored form into blocks when it is read, so a document opens
  whatever vocabulary it was written in. It is total and has no opinion
  ([catalog](catalog.md#the-translator)).
- **The portal** lists, searches and draws documents, exposes media under the same read
  gate, and gives one document several [ways to be read](#ways-to-read).
- **The creation skill and catalog guidance** teach what a finished document is
  for and how to compose it. The catalog itself is the authority for blocks
  and limits, not a second scenario-specific rulebook.

The subjects are [catalog and checking](catalog.md) and [publication and
lifecycle](lifecycle.md).

## Ways to read

Each is a view of the same stored form, drawn from the same blocks. None is another
format, none is stored, and there is no second renderer on the server.

| view | what it is |
|---|---|
| **page** | the whole document on one sheet |
| **contents** | the sections of a long document, to go to one and to see which one is being read |
| **slides** | the opening, then one top-level section a slide, over the whole screen. The address names the slide, so it can be shared and returned to |
| **paper** | the browser's own print, which is also how a document becomes a PDF: light whatever the theme, everything closed opened, nothing cut off, addresses written out. Printed from the page it waits until everything is drawn, for as long as one part after another comes, and says so meanwhile. The browser's own menu waits for nothing. A map or a diagram that is not drawn by then is there in its words, which say that it was not ready |
| **an older version** | a revision as it was, which says that it is one and leads back to the current one |

- **The page is the reader's, the words are the writer's.** Dates, counts and every word the
  portal adds are in the reader's language. What the document says is shown as it was
  written.
- **What a reader does to a document stays with them.** A tick, an opened entry or a chosen
  stop changes nothing for anyone else and never reaches Nora.
- **What is being read stays.** When a document changes under its reader, the page says so and shows
  the new text when they ask. One they may no longer read goes at once.
- **A long document never makes its reader wait.** What is costly to draw, a map, a diagram or a chart,
  is drawn as the reader comes near it, or one at a time while they do nothing, and the words
  around it never wait for it.
- **What cannot be shown says so in its place**, by name: a picture that is gone, a place the
  map does not hold, a map or a diagram that cannot be drawn. That the map does not reach a place is
  said only where it is known how far it reaches. The rest of the document stands.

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
