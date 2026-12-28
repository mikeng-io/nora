---
class: design
subject: "the act envelope and delegated work"
owns:
  - surface: "where Nora's words land: a room is a private surface she belongs to, a public post a public surface read by strangers, and a voice channel a surface of a room, not a room"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Acts

An act is anything Nora does that changes something outside the graph: a
message, a reaction, a song played, a document written, a job started, a post
published. Every act goes through one envelope, so every act is admitted,
recorded, and able to close an intention the same way.

## The envelope

| field | states |
|---|---|
| **kind** | delivery (reaches a room or an output channel: a message, a reaction, an image, a GIF, an announcement), effect (changes something that is not a conversation: a document, the computer, a play queue, a network), or delegation (starts work another executor carries on) |
| **executor** | what performs it: an engagement pass's delivery or act tool, a deterministic notifier, a job runner |
| **destination** | the room, surface or system it affects |
| **authority** | the pass and person on whose behalf it runs, and the intention it serves, if any |
| **identity** | a stable id, so a retry recognises the same act |
| **outcome** | an observed item reporting **done**, **failed** or **uncertain**; a failed delivery that **never left** says so: Nora held it back before its destination was asked |

**Rules**

- An act's outcome is an item, recorded by observe; the act counts only once it
  is recorded, and it counts as done only when that item reports done.
- A document's first successful write outcome anchors one search entry for
  exactly the people who may read the document: its room's, or its unit's once it is shared. It projects the active revision's identity, title,
  headings and bounded summary. Revision refreshes that entry and putting the
  document away retires it, leaving the observed acts intact. The entry is
  Nora's own output and cannot support a claim. The pass receipt
  retains the tool, status and available document and revision identifiers
  without copying the document.
- An uncertain outcome — the call timed out after it may have taken effect — is
  never replayed blindly. It is read back by its identity first; until then it
  is unknown.
- A delivery declares whether it carries the answer owed. Only a confirmed
  answer fulfils a delivery intention and counts as delivered in arbitration.
  A heads-up or reaction leaves the answer owed. Effects and delegations pass
  their area's admission.
- An act's outcome closes only an intention whose condition names that operation
  and its target, done for that intention. Silent work closes one as a delivery
  does: this document revised, not another archived on the way. A condition on
  something not made yet names the making. Otherwise it closes nothing; an intention waiting on a person or a state closes on that witness
  instead ([graph](graph.md)). A failed outcome closes nothing: it is a
  stimulus, and decide retries or drops the intention, citing the failure.
- Public publication on a surface without a unit records its outcome in its
  own ledger, not as a graph item.

**What identity guarantees.** Every act carries a stable identity, checked
before it is invoked, so Nora never *asks a destination* for the same act twice.
A delivery that never left, because its hold on the room had ended or its turn was
stopped, asked nobody: the turn's next run begins the same act again. Its outcome
is uncertain from that moment until the new one is known, so an act in doubt is
never begun again. Whether the outside effect happens once depends on the destination, and each executor
declares which guarantee it provides:

| guarantee | means | requires |
|---|---|---|
| **at-most-once invocation** | Nora never asks the destination for the same act twice; only one that never left is begun again | always |
| **idempotent effect** | repeating the call adds no second effect | the destination accepts an idempotency key |
| **read-back reconciliation** | an uncertain outcome is settled by reading the destination | the destination can be read back by identity |
| **unknown** | neither: an uncertain outcome stays unknown and is never retried | — |

No executor claims an exactly-once effect its destination cannot provide.

**Who delivers**

| delivery | route |
|---|---|
| composed by the model | an engagement pass's `message_send`, through the tag pipeline or the fire path and the room's guards |
| spoken in a [live call](../voice/live-call.md#speaking-without-a-guard-before-it) | the live pass's own speech, to its caller's portal room alone |
| deterministic notification — a song advancing, a job finishing | a code executor and no model, through the same delivery guards, to its resolved room or output channel; an output channel is not a room and gains no ingest or trust meaning |
| a [draft](../web/cards.md#drafts) its asker approved | the fire path, as a relay of exactly those words and no model, through the room's guards |
| public publication on a surface without a unit | its own public ledger, not graph items ([boundaries](boundaries.md)) |

Only engagement passes invoke act tools, with one exception: a shared unit's
reflection works in her own [workspace](surface.md#tool-classes), which no person
sees. Every other act of the reflection loop is an intention a proactive pass
later carries out.

## Delegated work

Delegated work is a **job**: work that runs outside both loops under its own
executor and reports once, when it ends. Every job is one of three kinds.

| kind | is | runs on | holds |
|---|---|---|---|
| **service job** | bounded work of trusted code, Nora's own or a provider's, whose steps code fixes, one call or a fixed pipeline: a video, an image, a document rendered to a file, a world object | a job runner on Nora's side | only the credentials its services need; the artifacts it takes and makes are objects in custody |
| **sub-agent job** | a model loop over many steps, Nora behind the scenes ([sub-agents](../subagents/README.md)) | its own executor on Nora's side | a closed tool list; no files on Nora's side: its files are in its own folder in the computer, or in custody |
| **computer task** | work in the scope's [computer](../computer/README.md), where untrusted code runs: a command, a model-written script, a browser on a page, a coding worker, or a file read, written or moved in or out | that computer | no Nora credential |

- The kind is decided by two questions, in order. Does the work run code Nora
  does not trust, or read or change the computer where such code runs? It is a
  computer task. Otherwise, does a model choose its next step? It is a
  sub-agent job. Otherwise it is a service job.
- Only a computer task enters the computer. A sub-agent job that needs the
  computer starts computer tasks through its tools and never runs that code
  itself; a service job never touches the computer.
- The kind follows from what the work is, never from how long it takes: a long
  browser session is a computer task, a slow render is a service job.
- A handed-over tool call is not a kind. It is timing: the call keeps running
  as whichever kind the two questions name for that work.

The split is by trust and by who chooses the next step, because those decide
what the work must be kept away from: untrusted code from every credential, a
model loop from a room it has no voice in. A capability that needs neither,
such as rendering, runs as a plain call and never pays for a computer.

- Starting it is a delegation act: a delegation tool the model calls, or a
  tool call handed over when its wait window ended
  ([execution](execution.md#tool-calls)), which keeps its original identity
  and authority.
- The work is an achieve intention naming its executor and the job's
  identity; it is done when the job's outcome item reports success. A failed
  or cancelled job closes nothing: decide retries or drops the intention,
  citing that outcome.
- The executor's own job state is authoritative for the job. Its events and
  results enter through observe as items.
- Reporting the result is a separate child intention, delivered by a proactive
  pass and triggered by the job's outcome, done, failed or cancelled: finishing
  the work and telling the room are two outcomes, each with its own verdict.
- Work an executor lost track of across a restart is unknown, never failed and
  never assumed done.

## What is never an act

- Writing to the graph: that is admission.
- A read, including a paid outside read: it is a read, bounded by its spend
  controls, and its result is an item. A read handed over at the end of its
  wait window becomes delegated work.
- Silence: it is the recorded outcome of a pass that chose not to act.
