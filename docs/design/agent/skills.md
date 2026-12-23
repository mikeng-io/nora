---
class: design
subject: skills, authored and learned, and the one catalogue a pass loads them from
owns:
  - skill: "instructions for getting one kind of thing done, whose name and when-to-load line are always shown and whose body loads on a call, never from a message"
  - authored skill: "a skill the operator wrote, shipped with Nora or a plugin"
  - learned skill: "a skill Nora induced from her own repeated deeds in a unit, kept in the graph as that unit's row"
  - skill catalogue: "the skills one pass may load: the authored skills admitted to its occasion and the learned skills of its unit that scope allows"
area: agent
links:
  - {to: docs/design/agent/doctrine.md, rel: uses}
  - {to: docs/design/agent/plugins.md, rel: uses}
  - {to: docs/design/cognition/learning.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
---

# Skills

A skill holds procedure for a domain most passes never touch: how to plan a
journey, how to draw her, how to read a city's parking feed through the tools
she has. Its name and when-to-load line are in every prompt; its body arrives
only when she loads it. A skill is not a capability: what she can do is the
tool schemas ([agent](README.md)), and a skill only says how to use them well.

## Two sources, one catalogue

| | authored skill | learned skill |
|---|---|---|
| **written by** | the operator, in Nora or a [plugin](plugins.md) | Nora, proposed by the reflection loop and admitted by code ([learning](../cognition/learning.md#learned-skills)) |
| **kept** | in the release, versioned with the code | in the graph, as a row of its unit, with its provenance |
| **reaches** | every occasion its permit admits | only passes of its unit, where all of its cited deeds may show |
| **authority** | rank 5, authored skill instructions ([doctrine](doctrine.md#authority)) | rank 6, learned content, below every authored skill |
| **changed by** | the operator | evidence, by grading; the operator may retire it |

A pass sees one **skill catalogue**: the authored skills its occasion admits,
then its unit's learned skills. One Nora-owned skill tool loads a body by exact
name from either source, re-checking scope at load. The framework's
directory-reading skill loader is not used, because it can read neither the
graph nor a unit's scope.

## Rules

- **No message introduces or loads a skill.** A message can ask about a
  subject; only the catalogue names what can be loaded, and an unknown name
  grants nothing.
- **A skill grants nothing.** Every call it describes goes through the tool's
  own permit and guards. A skill naming a tool the pass is not offered is left
  out of that pass's catalogue, never a reason to improvise one.
- **A skill adds procedure and never relaxes a rule** above it. A learned skill
  cannot shadow an authored one: an authored name wins, and a learned skill
  with that name is not loaded.
- **A learned skill is text over tools.** Its body is instructions and public
  references, such as which public feed answers a question and how to read
  it. It holds no private person's name, handle, place or identifier, and no
  code. Markdown is its format, not a file.
- **Surfaces without a unit load authored skills only.**
- **The catalogue is bounded.** Each learned skill's name and when-to-load line
  ride every prompt of its unit, so a unit's learned skills are capped; a new
  one past the cap revises or replaces one, never grows the floor.
- **Loading is evidence.** A load is recorded on the pass, and a decision that
  relies on a learned skill declares it in its rests-on, so the skill is graded
  by what followed.

## What people read of her

Everyone signed in may read which tools she has here and which skills, through
[Nora's API](../api/contracts.md#reading).

- **In words written for people.** A tool and an authored skill each carry a title and one plain
  sentence for them, and a tool the group it belongs to. Their instructions, schemas, limits and
  settings are never shown, and neither is anything that tells whether a credential is there.
- **Her own plumbing is not told**: a tool that carries no such words, such as the one that opens a
  skill, helps her work and says nothing of what she can do for somebody.
- **What is switched on, from the settings alone.** A tool that is off or whose plugin is not
  enabled is not listed, and a skill that needs one is not either. A key is never looked at, so a
  listed tool may still lack its own. A tool with no setting, only a key, and the tools of a tool
  server are left out.
- **A learned skill is read where it could be used.** Its reader must be allowed to see it and
  everything it was learned from, as [the member authority](../cognition/query-engine.md#authority)
  decides. They read its title, when it is used, when she learned it, on how much it rests and how
  it stands, never its steps.
- **How it stands is counted from what its reader may see.** A use in a room they may not see
  changes nothing they read, and neither does a reply there to what she answered.
- **A line of her doctrine is never told**, whoever wrote the words that hold it, and there is no
  read of the doctrine itself. The check refuses 40 characters or more as they stand there, in any
  case; a shorter piece or a paraphrase it cannot tell. A skill whose title it refuses is left out.

## Why

- **One catalogue** so the model chooses among skills by what they are for,
  never by where they are kept.
- **Learned skills in the graph** because they are learned content: scoped to
  the unit that taught them, cited to the deeds they came from, and revised by
  evidence like a lesson. A file would be process-wide, unscoped and outside
  the graph's provenance.
- **Learned below authored** because a learned skill is induced from passes
  that read message content and tool output; ranking it above authored text
  would let what members and the world write reach the operator's rank.
