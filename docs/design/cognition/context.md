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
block is named for what it presents. Its opening needs at most one short
sentence to explain a rule or a distinction the name leaves unclear.

Each prompt defines its scope once. In reflection the **unit** is the set
of rooms and people Nora serves together. In engagement the **room** is
the conversation in which Nora is participating.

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
| **profiles**, one `profile` per subject among the anchors | the claims about that entity — Nora, the room, the unit, then each person present — in its [parts](claims.md); the block reports how the read went |
| **relations** | [what is between](relations.md) the people who will hear her, those it is about and Nora |
| **intentions_and_situations** | Nora's current position in the room: open intentions with their children, the most recently settled ones with what they were and how they ended, her newest [deeds](observation.md#deeds) with their handoff notes, and the situation claims about where the conversation stands |
| **in_mind** | Nora's own desires, and the desires, predictions and open questions [near what came in](reflection.md#notice); in every pass that speaks or thinks |
| **how_things_stand** | when she [looks around](reflection.md#looking-around): what is different with the people and matters here, against its own past |
| **lessons** | the claims about Nora's practice in the unit |
| **connected_records** | what the walk reached from the anchors' seeds: derived rows (claims, entities, aggregates such as exchanges), then items, by distance |
| **since_yesterday** | in a [live call](../voice/live-call.md#what-she-knows): what is remembered of its person since yesterday began, beside what the other blocks show |

**One renderer per kind.** Each record has the same reading
in every block and read tool result. It renders messages and other items,
claims (facts, traits, guesses, situations and lessons, each under its [label](claims.md#the-label)), intentions, outcomes
that close them, aggregates including exchanges, entities and relationships.
Each row gives a handle to cite and states what the record means in plain
sentences, including in read and search results.
References that cannot be cited remain marked as read-only.
Provenance appears only where it changes the reading, such as a private
source, an inference or the evidence that closed an intention. Raw payloads,
storage flags and traversal details never appear. Conversation reached by
retrieval arrives as exchanges. The floor keeps a window of individual messages.

**One legend per list.** Transcript messages, members, rooms, readable rooms
and documents use compact tags and attributes because the same labels recur
on every entry. Each block defines its short names once in a single
`legend` attribute, including any delivery and edit details it shows.

**People and rooms appear by ID.** Only `members` supplies names and aliases
from the display-name cache, with the person ID as fallback. Engagement lists
the people in its room. Reflection lists every shared room in the unit and
its members, including rooms with no claimed change. Each person appears once,
with their unit-wide last sighting when known. Speakers and resolved mentions
use canonical person IDs. Distinct unmapped senders keep separate opaque
references without exposing their accounts.

Only `rooms` supplies room names and networks. A room's configuration note
is for operators alone. Every block, record and tool uses
a stable reference derived from the room id, never the native conversation id
or a label. A server takes its reference from its platform server ID and
its channels retain distinct references. Tools resolve references
only within the permitted directory. A reference grants no access by itself.

**Order within a block** is computed, never a model-made score: derived rows
before the items they cite ([retrieval](retrieval.md#rules)), then distance
from the anchor, then state (due, then open, then closed), then recency.

**Order between blocks.** In engagement the stimulus is the last block.
The deferred tool catalogue and member identities precede lessons and profiles.
Intentions, situations and connected records precede working context, presence and conversation.

**One time format.** Every instant shown to the model uses local ISO 8601
with a numeric offset and minute precision, without seconds. Tool time
arguments accept the same form. The clock states the current instant once.
Event dates belong to the evidence.
Only the clock and stimulus carry relative ages.

Unchanged inputs keep the same bytes,
including row order, tool schemas and the catalogue.
The local clock and occasion framing sit beside the request or due intention so the model can judge
what still needs an answer. A due intention appears once, with its closing
condition and basis. Long related aggregates show a preview and a handle for
reading the full row under the same scope.

A wake shows each [step](reflection.md) only what that step needs: the quick look every gathering in
short beside what is **in mind**, the thinking one gathering in full. The transcript and `changes` below are
those of that gathering. Within a step a wake reads in its own order: the rooms, their
people and what is known of them; what she already holds; what changed and what it
connects to; what she can use.

## Per pass

| | called | proactive | wake | review |
|---|---|---|---|---|
| floor | doctrine; the message and what it quotes or was [asked about](../web/chat.md#asking-about-what-is-on-screen); transcript; rooms; members; clock and presence; spoken-turn framing; the tool catalogue; the room's computer, documents and sub-agent state | doctrine; the due intention, what it rests on and serves, and why now; the destination’s document index; transcript; rooms; members; clock and presence; the tool catalogue | doctrine; `changes`; clock; members of the whole unit; presence and transcript for rooms with claimed changes; rooms; read scope; the affected rooms' document index; outcomes and corrections: corrections and closed response episodes past the lessons cursor | `due_for_review`, their current revisions, later evidence and source health |
| presentations | profiles, relations, in mind, intentions and situations, lessons, connected records | profiles, relations, in mind, intentions and situations, lessons, connected records | profiles, relations, in mind, how things stand when she looks around, intentions and situations, lessons with their handles, connected records | none |
| pull | read tools | read tools | read tools | read tools |
| settles on | its reply outcome | its reply outcome | its own commits | its grades and verdicts |

A **live** pass takes the called pass's context, made shorter and built once, when the
[live call](../voice/live-call.md#what-she-knows) starts, and is told as it goes who its camera sees; it settles on how the call ended.

**A wake shows each changed message once.** A message that woke the pass is
shown in the transcript or in `changes`, never in both: two copies of one
message read as two pieces of evidence.

- **The transcript is the conversation, room by room.** It holds each room with
  a claimed message as one run keyed by room ID. Runs never interleave. A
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
  items they carry — each giving its room ID when it has one, and the open
  intentions the claims touch. It also says how many claimed messages the
  transcript holds, so a `changes` block with no rows
  never reads as nothing new.
- What the transcript actually rendered decides which of the two holds a
  claim, so a claim the transcript withheld or could not reach stays in the
  `changes`. A claim the scoped read cannot return still ends the pass before
  the model is called.
- The tools block of a wake names, after its own tools, what a
  [proactive pass](surface.md#tool-classes) could do in each of the unit's
  rooms as they stand: the tools left after the room's settings, its named
  audience and spent budgets. Reflection commits only work a later pass can do.
- Lesson evidence repeats the corrections it is about, and an attachment's
  `changes` row repeats the reading its message shows, because each is cited by
  its own ID.

**The intentions shown during wake cover the whole unit.** A wake shows open
and recently settled intentions and where the conversation stands for every
room it may read. Each row tied to a room gives its ID so a wake can tell
which conversation a commitment belongs to and what has already been done.
Its profiles are the unit's and those of the rooms with a claimed change,
so a first note about a room has an ID to link to.

**An ID to cite never looks like a message number.** The transcript numbers
its messages for replies, and a graph handle is never digits alone, so one
cannot be taken for the other.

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
| `members`, `presence`, `transcript`, `voice_and_text`, `quoted_message`, `asked_about`, `message_to_consider` | floor |
| `computer`, `documents`, `subagents`, `tool_catalogue` | floor, owned by their own subjects |
| Cognition's `members`, `changes`, `transcript`, `rooms`, `clock`, `what_you_can_read`, `documents`, `lesson_corrections`, `lesson_episodes` | floor of the wake pass |
| Cognition's `intentions_and_situations`, `lessons` | intentions and situations; lessons with their handles |
| Cognition's `profile`, `graph`, `notes`, `memos`, `topics`, `events` | profiles, connected records and commitments |
