---
name: nora-design
description: Writes and edits Nora's design bundles (docs/design/<topic>/), the anchor the code is built from, with docs/design/cognition/ as every bundle's architecture. Decides whether a change is architecture (design first) or code (straight to code), keeps a bundle at design altitude, and edits it in place. Load before any docs/design/ edit, any architecture change, or when a bundle and the code disagree.
---

# nora-design

The design bundle is the anchor of the system
([AGENTS.md](../../../AGENTS.md#design-documents-and-comments)): its high-level
architecture, precise and concise, kept explicit before or with its
implementation. Continue with the [workflow](../../../docs/engineering/orchestration.md).

## 1. Is this an architecture change?

First compare the relevant bundle promises with current entry points, wiring
and existing evidence. Use `nora-review` for a requested audit. A missing proof is not missing code.

**`docs/design/` is one design, not a shelf of bundles.** A subject is owned by
exactly one file in the whole tree: before writing, `git grep -n '<subject
words>' -- docs/design` and read every hit, not only the bundle you came for. Two
files describing one subject is the defect, whichever is newer — resolve it by
deleting the one that is not the owner, never by editing both. A bundle whose
subject the anchor now owns is abandoned design: **delete it** (§4.3), because a
bundle left in the tree will be read and derived from, and a reader cannot tell
which of two present-tense descriptions is live.

Apply the [root trigger](../../../AGENTS.md#design-documents-and-comments) by
asking: **would a reader of the bundle see a difference?** A component's
responsibility, what crosses a boundary, an invariant (who may read what, what
must never egress, what fails closed) or a term (what a turn, unit, note or
occasion *is*) makes it architecture, and the bundle changes in the same PR.
When only *how* a part does its job moves (including a performance fix), do not
touch `docs/design/`.

A change that brings a **new mechanism** starts with a [discovery](../nora-discovery/SKILL.md),
before the design is written: who has it already, under which name, and what they learned.

Check: the PR's «Architecture» section is filled as
[the template](../../../.github/pull_request_template.md) asks.

## 2. Altitude: what a bundle holds

| In the bundle | Elsewhere |
|---|---|
| The parts, what each is responsible for, how they connect | **Implementation detail** (fields, schemas, values, config keys, signatures): code and tests |
| The model and its terms: a glossary-level contract | **Work brief** (intent, completion conditions, scope): the work issue; native tasks/dependencies express execution |
| Boundaries and invariants | **Log** (dates, reviews, measurements, "supersedes", deprecation): git and the PRs |
| Why it is shaped this way: rationale, alternatives rejected | **Delivery progress**: work issues and GitHub roadmap; code/PR/runtime evidence establishes what exists |

A contract stays at the level of terms and promises. *"An intention is what
Nora has committed to; it closes only by a recorded outcome; the model
proposes it and code admits it"* is design. Its columns, lengths and rendering
are code. Each part names its owning module or symbol, never a line number,
so a reader can verify the bundle against the code.

**How a definition is written.** Concise and precise; each form does one job:

| form | use it for |
|---|---|
| one sentence | what a term *is* |
| table | a set of members sharing attributes: stages, kinds, passes, tables |
| bullets | rules and invariants, one testable rule per line |
| short paragraph | how parts relate, and why it is shaped this way |

A rule forced into a table loses its "because"; a set written as prose hides
its gaps. Each term is defined once, in the file that owns it, and every other
file links to it.

**The architecture anchor.** [`docs/design/cognition/`](../../../docs/design/cognition/README.md)
defines how Nora works: one Cognitive Graph (basis, scope, five kinds) worked
by engagement and reflection loops sharing OODAS stages, passes and executors.
Every bundle uses its vocabulary. A bundle that adds its own classifying axis, store, loop
or engine for one capability fails Coherence: extend the anchor's form for
every capability, or express the capability in its kinds and stages.

## 3. Shape

```
docs/design/<topic>/
  README.md        overview: purpose, the parts, relevant work/roadmap links
  <subject>.md     one file per design subject, named for what it describes
```

- Files are named by subject (`boundaries.md`, `notes.md`), never numbered,
  never dated. No `_index.yaml`, decisions, review, draft or roadmap files.
- Budget: 300 lines for `README.md` and for a subject file
  ([design tree](../../../docs/engineering/documents.md#design-tree)). The README
  holds the bundle's subjects until it reaches its budget; a subject that outgrows
  it moves to its own file beside it.
- Link relevant execution/roadmap work when useful. Do not maintain proposal,
  building or implementation states in the bundle; trackers own progress.
  A design document is not evidence that its components exist. When touching
  a bundle, remove legacy `Status:` progress and execution-issue search links;
  retain links to actual problem reports where useful.
- No frontmatter dates, `supersedes:` blocks, deprecation banners or
  "was X, now Y". No decision numbers except a link to an ADR the reader needs.

## 4. Editing

1. **Find the owner.** `git grep -n -i '<subject words>' -- docs/design` and read the
   bundle's `README.md`. Check: one file owns the subject, or none does.
2. **Revise the owner in place**: update or consolidate it so it reads as if it
   had always said the new thing. Delete what the change makes untrue. Add a
   section or file only for a subject nothing covers. Check: `git diff --stat -- docs/design` shows edits and deletions,
   not only additions; a purely additive diff needs a new subject to justify it.
3. **Abandoned design is deleted**, not marked. The commit says what replaced it.
4. **Move non-design content out** as you meet it: execution work to
   work issues and roadmap outcomes to GitHub Project (`nora-decision`);
   delete detail the code already holds.
5. **Design behind the code** (a pre-existing gap: earlier code changed the
   architecture without the bundle): bring the bundle up to the code in the same
   PR, or record the gap in its work issue. A change that introduces the
   drift now updates the bundle in its own PR (§1).

## 5. Reading a bundle

The bundle states intended architecture. Check current code and linked work
before claiming implementation or delivery. A gap may be planned work, drift or
an outdated design; use the brief and PR history to distinguish them before
changing code or docs. Do not maintain a second progress state in the bundle.

After a design result, return to `nora-work`: continue an implementation task
through its remaining obligations; close a design-only task at its own boundary.
Follow explicit operator pauses/exceptions without silently abandoning the parent.

## 6. Check

```bash
uv run python -m scripts.pytest_gate tests/architecture/test_design_is_design.py \
  tests/architecture/test_doc_references_resolve.py
```

PASS is rc 0. The gate checks shape (names, banners, dates, budgets); altitude and
in-place editing are the reviewer's check (`nora-review`).
