---
class: design
subject: "the four context layers and the presentation blocks for both loops"
owns: []
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Context

A pass's context is what its model is shown: four layers, built the same way
in both loops through [context assembly](../agent/assembly.md). A
block is named for what it presents, never for the store it came from.

## Four layers

| layer | is | decided by |
|---|---|---|
| **floor** | what the pass needs regardless of memory | the occasion's declaration; always present |
| **prefetch** | one [retrieval](retrieval.md) from the pass's anchors, returning a bounded subgraph | code |
| **presentations** | that subgraph rendered as a few fixed block types | code |
| **pull** | read tools running the same retrieval from anchors the model chooses | the model, for depth |

An occasion declares three things: its anchors, its presentations and its
bounds. Passes differ only in those.

## Presentation blocks

| block | presents |
|---|---|
| **profiles**, one `profile` per subject among the anchors | the claims about that entity — Nora, the room, the unit, then each person present — in its [parts](claims.md); the block says once what a profile is and how its read went |
| **intentions_and_situations** | Nora's current position in the room: open intentions with their children, the most recently settled ones with what they were and how they ended, and the situation claims about where the conversation stands |
| **lessons** | the claims about Nora's practice in the unit |
| **connected_records** | what the walk reached from the anchors' seeds: derived rows (claims, entities, aggregates such as exchanges), then items, by distance |

**Rows, not a graph dump.** Each row carries what [retrieval](retrieval.md#rules)
returns for it, and conversation reached by retrieval arrives as exchanges;
the floor's transcript stays a message window. The model reads meaning by
block, and one renderer per kind renders a row the same way in every block,
occasion and read tool result.

**Order within a block** is computed, never a model-made score: derived rows
before the items they cite ([retrieval](retrieval.md#rules)), then distance
from the anchor, then state (due, then open, then closed), then recency.

**Order between blocks.** In engagement the stimulus is the last block.
The deferred tool catalogue and member identities precede lessons and profiles.
Intentions, situations and connected records precede working context, presence and conversation.
Event dates belong to the evidence. Only the clock and stimulus carry the
time of this call or relative ages. Unchanged inputs keep the same bytes,
including row order, tool schemas and the catalogue.
The local clock and occasion framing sit beside the request or due intention so the model can judge
what still needs an answer. A due intention appears once, with its closing
condition and basis. Long related aggregates show a preview and a handle for
reading the full row under the same scope.

A wake reads in its own order: the rooms, their
people and what is known of them; what she already holds; what changed and what it
connects to; what she can use.

## Per pass

| | called | proactive | wake | review |
|---|---|---|---|---|
| floor | doctrine; the message and what it quotes; transcript; members; clock and presence; spoken-turn framing; the tool catalogue; the room's computer, documents and sub-agent state | doctrine; the due intention, what it rests on and serves, and why now; transcript; members; clock and presence; the tool catalogue | doctrine; `changes`; clock; the members and presence of each room with a claimed change; the transcript; rooms; read scope; the affected rooms' document index; outcomes and corrections: corrections and closed response episodes past the lessons cursor | `due_for_review`, their current revisions, later evidence and source health |
| presentations | profiles, intentions and situations, lessons, connected records | profiles, intentions and situations, lessons, connected records | profiles, intentions and situations, lessons with their handles, connected records | none |
| pull | read tools | read tools | read tools | read tools |
| settles on | its reply outcome | its reply outcome | its own commits | its grades and verdicts |

**A wake shows each changed message once.** A message that woke the pass is
shown in the transcript or in `changes`, never in both: two copies of one
message read as two pieces of evidence.

- **The transcript is the conversation, room by room.** It holds each room with
  a claimed message as one named run, never interleaved with another room's. A
  run opens with a fixed number of messages before that room's oldest claimed
  change, as many as a called pass is shown, and ends at the pass instant. A
  room that cannot be read says so and never hides the others. A claimed message carries the graph ID
  to cite, and so does each send of Nora's the run shows as delivered, so a
  judgement about what she did cites the send itself; her sends still never
  wake a pass. A message without one is context: earlier, undelivered, or not
  claimed by this wake.
- **`changes` is every claimed change the transcript did not render** — an
  attachment, a reaction, an edit, a post, an arrival or departure, a clock or
  verdict stimulus, a pass's [leftovers](loop.md#what-a-pass-leaves) with the
  items they carry — each naming its room when it has one, and the open
  intentions the claims touch. It also says how many claimed messages the
  transcript holds, so a `changes` block with no rows
  never reads as nothing new.
- What the transcript actually rendered decides which of the two holds a
  claim, so a claim the transcript withheld or could not reach stays in the
  `changes`. A claim the scoped read cannot return still ends the pass before
  the model is called.
- Lesson evidence repeats the corrections it is about, and an attachment's
  `changes` row repeats the reading its message shows, because each is cited by
  its own ID.

**The intentions shown during wake cover the whole group**: the open and the most recently settled
intentions, and where the conversation stands, for every room it may read. Each
row with a room names it, so a wake never commits what another room already
holds, repeats what was just done, or takes one conversation's position for
another's. Its profiles are the unit's and those of the rooms with a claimed
change, so a first note about a room has an ID to link to.

**An ID to cite never looks like a message number.** The transcript numbers
its messages for replies, and a graph handle is never digits alone, so one
cannot be taken for the other.

**People and rooms appear by ID.** Only `members` gives a person's name, from
the display-name cache with the ID as fallback, and only `rooms` gives a room's
name. Transcript speakers and resolved @-mentions render as the person's
canonical ID, and every other room reference uses the room's reference.

## Choosing what is shown

Code prefetches from anchors it can resolve without interpreting meaning: the
message, what it quotes, its people, its room. Presence in the floor is the
[presence](observation.md#aggregates) head of each person the pass concerns,
so a pass can relate a request to where they are without being asked to
look. A reference code cannot resolve — "that place we went last month" — is
the model's to pull. No separate model
chooses what is retrieved, and no pass begins with a mandatory query round.
Context assembly's optional exposure filter may still act after retrieval,
under its own rules; it never owns retrieval.

**The reading that would reopen this**: measured passes where prefetch would
have found what the answer needed, the model did not pull it, and the answer
was wrong.

## Today's blocks

| today's block | becomes |
|---|---|
| `self`, `peer_card`, `character`, `culture`, `unit_culture` | profile, one per subject |
| `notes`, `memos`, `loop_decisions`, `intentions_and_situations` | Intentions and situations |
| `lessons` | lessons |
| `recalled`, `peer_history` | connected records |
| `people_in_window` | profile and connected records for each speaker in the window: what is remembered about them, not who they are |
| `members`, `presence`, `transcript`, `voice_and_text`, `quoted_message`, `message_to_consider` | floor |
| `computer`, `documents`, `subagents`, `tool_catalogue` | floor, owned by their own subjects |
| Cognition's `members`, `changes`, `transcript`, `rooms`, `clock`, `what_you_can_read`, `documents`, `lesson_corrections`, `lesson_episodes` | floor of the wake pass |
| Cognition's `intentions_and_situations`, `lessons`, `held_lessons` | intentions and situations; lessons with their handles |
| Cognition's `profile`, `graph`, `notes`, `memos`, `topics`, `events` | profiles, connected records and commitments |
