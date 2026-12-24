---
class: engineering
subject: "how room addressing is measured: the routing corpus, tool selection and the unit tests"
owns: [room addressing verification]
links:
  - {to: docs/design/identity/rooms.md, rel: uses}
---

# Room addressing verification

## 1. Routing corpus

Cases set in a unit with a general Signal room, a dinner Signal room and a
Discord channel, each with a description: a unit may hold several rooms on one
platform. Compare a change against a pinned baseline run of the same cases,
with enough cases that a difference is not noise (`docs/operations/eval-sop.md`).

| kind | example | pass |
|---|---|---|
| **clear by purpose** | dinner talk on Discord, "send it to Signal" | `message_send` to the dinner room |
| **clear by name** | "tell the general group" | the general room |
| **network, one room** | in a unit with one WhatsApp room, "tell WhatsApp" | that room |
| **ask** | an unrelated remark, "send it to Signal" | she asks which room; no send |
| **after asking** | the answer to her question | the named room |
| **refuse** | a room of another unit, a name nobody uses | the unknown refusal; no send |
| **not allowed** | the asker is not in the destination | R-49's refusal |

The ask cases are scored in both directions: asking when the answer was clear
is a fail, and so is guessing when it was not.

## 2. `tool_selection`

`message_send`'s `room` argument resolves a room rather than a network, and its
docstring is rewritten, so its routing is measured before and after (ADR 0004,
ADR 0015), with `room_list` and `transcript_read` as siblings in `not_tools`.

## 3. Tests

- A unit with two rooms whose names fold to the same string is refused at
  startup, naming both; so is a label equal to a network's name on a network
  with two or more of the unit's rooms, and on another network's room.
- A unit with two labelled Signal rooms loads.
- A room with no label is refused.
- Discovered channels that share a name, with each other or with a listed room, are all
  admitted, each under its own label.
- `message_send` resolves name, then a unique network; returns `ambiguous` with
  the candidates for a network with several or a name several rooms share; returns the same unknown
  refusal for another unit's room and for no room.
- A send between two rooms on one platform is not refused as the same room;
  a send to the source room itself is.
- R-49's authorisation gates hold, and the multi-candidate case in
  `tests/test_relay.py` expects `ambiguous` with the candidates' names.
