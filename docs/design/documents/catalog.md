---
class: design
subject: the document catalog, its closed vocabulary of blocks, how stored forms become blocks and the checking every document passes
owns:
  - document catalog: "the closed vocabulary a document is written in, with the one definition its checker, its guidance and its drawing all read"
  - document block: "one kind of content a document or a card may hold, with a purpose, closed typed inputs and one way to be drawn"
  - translator: "the total reading of a stored document into blocks, which refuses nothing the checker accepted and loses nothing"
  - document check: "the container-side pipeline that normalises then validates a document before anything is stored"
area: documents
links:
  - {to: docs/design/documents/README.md, rel: uses}
---

# Catalog and checking

## One set of blocks

A document is a nested tree of blocks under one Page, not a graph of arbitrary ids. Its title
comes from the Page, and its content remains source text that can be searched without
re-interpretation. A sheet or brief is content to transform, not a template to imitate.

| block | holds |
|---|---|
| **Page** | the title, a line under it and a cover picture; the root of every document |
| **Section** | a heading over what belongs together, numbered when the order is the point |
| **Grid** | blocks side by side, each on a panel of its own |
| **Text** | prose, lists, links and code, as Markdown |
| **Figure** | one number under its name: as it is, on the way to a target, or the time left until a date |
| **Facts** | names and their values, or a value alone; any of them can be marked |
| **List** | rows, alone or in named groups. What a row holds decides how it looks: a tick, a person, a picture, a number to call, a link, an answer |
| **Plan** | stops in order, each with its time and who it falls to; stops with places are drawn on a map of their own |
| **Pictures** | one picture, or several as a gallery |
| **Map** | places without an order, and a route |
| **Compare** | options side by side on the same questions, at most one of them recommended |
| **Table** | rows under columns, with alignment and totals |
| **Schedule** | who does what along one shared axis of time |
| **Chart** | one measure on one axis |
| **Diagram** | a mechanism or a route, as Mermaid |
| **Note** | something not to be missed |
| **More** | entries that stay closed until they are needed |

- **One definition.** The blocks and their inputs are defined once. What a document or a card
  may hold, the types and the registry that draws them are read from it.
- **One renderer.** The portal draws every document and every card with one json-render
  registry in its own look. There is no second set of parts for cards, slides or paper.
- **A mark is one of a few words**: note, good, care, late, at risk. It is drawn as a shape
  with a name, never as colour alone.
- **Panels come by themselves.** A block never asks for a frame. A Grid gives each child one,
  and a panel is never inside a panel.
- **A block is admitted only when a real document requires it**, with its inputs, its drawing,
  a sample, the inputs it refuses and accessibility coverage.

## What only a card may hold

The definition marks what a document may not hold: a record named by its id, and anything that
can be answered ([cards](../web/cards.md)). A document is kept, is read by people who are not
known when it is written, and stays as it was written, so it holds neither. A document's
links and numbers to call are its own in turn: a card takes the same blocks without them.

## The translator

A stored document carries the version of the vocabulary it was written in. That version has one
definition, which generates the checker's schema and the model's guidance and is what the portal
reads the stored form by; drift between them is a build failure. What it refuses is never drawn.
A form that is not written in blocks is translated into them when it is read.

- **Total.** Every document its definition accepts comes out as valid blocks. No document can
  be stored and not opened.
- **Nothing is lost.** Every word, number, link, picture, person, status and date is there
  afterwards, and on the page.
- **No opinion.** It never shortens, reorders or merges in a way that loses who said what, and
  it adds no words. An older component with no exact block takes the nearest honest one.
- **Nothing stored is rewritten**, and no block is ever translated back.

## Security boundary

The catalog allows no raw HTML, style strings, classes, actions, arbitrary URLs,
scripts, embedded code or custom diagram configuration. Markdown is content,
not an escape into active markup. Links are http(s) only, and a picture is named by its
custody code, never by an address. Unknown blocks, inputs and structural keys are
refused, in a card as in a document.

Diagrams and other rich figures are passive by construction. Source allowlists
and output checks prevent external requests, event handlers, HTML labels and
active SVG. Rendering happens within a fixed frame with accessibility
fallbacks and resource bounds; a parser or diagram failure shows a safe
fallback rather than leaking a browser error or freezing the portal.

A document is data, not a program. Interactive behavior is limited to local
presentation state such as navigation and device-local ticks; it
never creates shared state or writes back to Nora.

## Checking pipeline

Checking runs in Nora's container, not in an untrusted workspace. It proceeds
through parsing, structural bounds, character and encoding checks, safe
normalization, schema validation and domain rules. Every mutation happens
before the corresponding validation, so the stored form and the judged form
cannot diverge.

The pipeline bounds nodes, depth, width, text and media. It handles duplicate
keys, non-finite numbers, control and bidi characters, malformed encodings,
recursive structures and hostile regular-expression inputs without turning
resource exhaustion into a pass. Refusals point to a small, useful location in
document terms rather than dumping hostile content.

The readable form must fit in one read. The same renderer measures it before
storage and presents it to Nora. The encoded size separately bounds storage.
An oversized work must be shortened or split into linked documents.

On success it returns canonical JSON, normalized title and content, searchable
text and content hashes. On refusal it returns structured findings; on an
instrument failure it returns error. A stored document is rechecked whenever a
revision or restored revision is published.

## Catalog and model guidance

The catalog returned by the publication service is the one home for block
rules, finished-document expectations and refusal repair. A model can read it
before composing instead of paying for the full instruction on every turn.
The skill teaches when a document is warranted, how to use evidence and how to
revise safely; it does not duplicate the details of a block.

A catalog read creates no document and no link. Publication returns a document
only on `ok`, and an empty reply cannot become a publication claim by
implication.
