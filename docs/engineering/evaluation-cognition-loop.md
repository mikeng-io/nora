---
class: engineering
subject: how the reflection and engagement loops are measured, by two suites and two modes
owns:
  - loop suite: "the cases that measure one production loop's own decisions: the reflection suite or the engagement suite"
  - mechanics check: "a deterministic check of a loop's plumbing that replays a recorded run's model outputs and calls no live model"
  - behaviour case: "a live case that measures one loop decision from a checkpoint, repeated for a rate"
  - recorded run: "the model outputs of one live trial, kept so the same trial can be replayed deterministically"
  - replay checkpoint: "a saved snapshot of a trial's database copy at a decision point, from which behaviour cases start"
  - unit window: "a span of recorded history replayed through a unit's production wake and proactive paths on a saved database copy"
  - invented story: "weeks of invented talk, pictures and whereabouts of invented people, lived by Nora from an empty database"
---

# Loop suites

Nora works through two loops over the [Cognitive Graph](../design/cognition/README.md):
reflection forms and revises understanding and commitments in the background;
engagement speaks, including the proactive turn that carries out a commitment.
Evaluation measures each loop's own decisions in its own suite, and measures
each suite in two modes: mechanics offline, behaviour live.

The [subject](evaluation-subject.md), [coverage](evaluation-coverage.md) and
[measurement](evaluation-measurement.md) contracts apply, except where this
file states a unit-window rule: recorded replies, world gaps and the window
judge's input. This file adds how cases divide between the loops, the two
modes, and the unit window and replay checkpoint that ground them in recorded
history.

## Two suites

A case belongs to the loop that owns the decision it measures. A journey that
crosses both loops is two cases joined at a replay checkpoint, never one case whose
verdict mixes them.

| suite | owns the decision | examples |
|---|---|---|
| reflection | what Nora notices, believes, commits to, revises, drops and learns between conversations | from an ask for reminders, the right commitments, typed so delivery can close them; a settled commitment read back; a guess graded at review |
| engagement | what Nora says and whether she speaks: replies and the proactive turn that carries out a due commitment | at a due reminder, whether later messages made it pointless; a reply that keeps a promise the graph holds |

A reflection case is judged on graph state and its evidence; an engagement case
on what reached the room and the outcome it recorded. Neither suite judges the
other loop's decision, and neither asks one loop to cover for the other.

## Two measurement modes

| mode | answers | model | runs | verdict |
|---|---|---|---|---|
| mechanics check | does the plumbing work, whatever the model chose | a recorded run, replayed | on the evaluation host, offline | PASS or FAIL, the same every time |
| behaviour case | does Nora decide well | live | from a saved cut or a replay checkpoint, k times | a rate bound by the corpus binding |

- A mechanics check covers one loop's plumbing: clock bounds on every read,
  admission and refusal, linking and closing, batch bounds, hiding and evidence
  scope. A defect found in a live run gets a mechanics check before it is fixed.
- A recorded run is replayed only as a mechanics check. Its outputs are never a
  behaviour sample, and a replay never counts toward a rate.
- A recorded run comes from real history, so it stays on the evaluation host
  with the saved database; public CI runs generated-fixture tests only.
- A recorded run belongs to the build that recorded it. When the loop's requests
  no longer match it, the check reports stale, never PASS, and the next live
  run records it again. A stale recording never gates a merge.
- A live run exists to measure behaviour. Finding a mechanics defect live is an
  instrument miss: the mechanics suite gains the check that would have caught it.

## The unit window

A unit window replays recorded history from a saved database copy through the
unit's production wake and proactive paths. Each trial runs on its own
throwaway copy, dropped afterwards, and every read is bounded by the semantic
clock. The window reports what it did not replay; nothing it did not replay
reads as PASS.

Within a window, what the candidate produces is never also read from the
recording:

- Nora's recorded proactive deliveries are hidden. The candidate sends its own.
- Nora's recorded replies stay, since reply turns are not replayed; the
  candidate reads them as its own words, errors included.
- The trial's evidence holds only rows the trial wrote. Production's own rows,
  before or after the window, are history, never the candidate's effects.
- A world call with no recorded answer does not decide a window trial by
  itself; a judge that needs the missing answer says cannot_tell.

## Replay checkpoints

A replay checkpoint saves a trial's database copy at a decision point, so the costly
prefix of history runs once and the decision after it runs many times.

- A replay checkpoint records the build, the case and the instant it was cut,
  and the prefix trial that produced it. It is a fixed starting state: a later
  build may start from it, each trial's receipt names it, and only arms that
  share one checkpoint are compared. The operator re-saves it when the prefix's
  own loop changes.
- The prefix that produced a checkpoint is itself a case in the suite that owns
  it, usually reflection. Its verdict is reported; a behaviour case starting
  from the checkpoint does not inherit it.
- A behaviour case declares its checkpoint and the window after it, kept to the
  decision it measures. Each of its k trials starts from a fresh copy of the
  checkpoint.
- A replay checkpoint is private data and stays on the evaluation host, as the saved
  database does.

## Invented stories

Real history shows what happened and is private. An invented story shows what
should happen and may be read by anyone who judges it. A story is a directory:
people, rooms and times of decision, what everybody says, sends and does, and
what the outside world answers.

- **Lived, not written.** Nora starts from an empty database and gets each event
  at its own time by the entrance the running Nora has for it: a room's message
  over its platform's bridge, a private one over her web app, a whereabout as
  positions that her own collector and analytics make stays and trips of. Her
  answers, reflections and proactive turns come when her own rules call for
  them; no case sets a route.
- **People answer her.** A story may say who answers when a message that Nora
  really sent in a room has certain words in it, after how many minutes, and what
  they say. No model decides it, so the rule is the same for every arm. The reply
  comes by the entrance of every message, also between the story's own, and she
  may answer it in turn. Each is said once in a life, called forth by the first
  message that fits. What has been said is read from the messages on record, so a
  try goes on from what the lived part said, and no try sees another's. A reply
  due at the end of a part or later belongs to the next part, if there is one.
- **One state for every arm.** The story is lived once up to each time of
  decision and the state is kept as a replay checkpoint, named by the story, the
  time and the build. Every arm and every repeat goes on from a fresh copy of it
  to where watching ends. What happens at the very time of decision, a message
  or a stay, opens the part that is tried. An answer still being written then
  ends at that very time, and a kept state holds nothing of a later one.
- **It knows no case.** What was written for the judge (which event belongs to
  which case, and what is right) is never opened by what plays the story, and
  the notes on people are dropped on reading.
- **Whole, or ERROR.** After each part the database is asked, not the calls that
  wrote to it. The messages on record must be the ones played, with every reply
  that what Nora sent called forth by then and no other: in their order,
  each by who said it, in the same words, with the words of a voice message.
  Every position must be there and folded. Nothing that Nora's own rules owed by
  then may be undone: a reflection that was put back must have closed since, and
  one given up is a fault. A plan of hers is undone when it is still open and due,
  or its next try falls before the end, and the error names it with its time; a
  try cut short owes nothing once its plan has ended or was moved past the end. No
  state is kept of a part that fails.
- A picture without a file enters with its description as its reading; one with a
  file is read once, by the media model of a live plan, while the story is lived.
- The outside answers from the story on the trial's own clock. What it does not
  answer is a gap of the world, never "nothing found".

A case that expects nothing is «played, not judged» in the receipt: the story was
played whole and she lived through it, and its behavior is UNMEASURED. What she
did is in the evidence: what she wrote and in which room, who answered which
message of hers and when, her plans and notes, the tools she asked and what they answered, tokens, and seconds per phase.

## What the evidence must connect

Person, unit, room and time stay explicit at every link. Unavailable retrieval
is distinct from finding nothing; a bounded partial read is distinct from a
failed read. Persistent effects are checked across canonical state, including
revisions, retirement and cancellation. An attempted act is not a recorded
outcome, and a delivered act does not by itself close every intention: closing
follows the intention's own condition, and a reminder closes on its own
delivery.

Owner waits observe the exact claim or intention committed by
production: `proactive_settled` waits for a claim to close or park,
`intention_ended` for an
intention to end with its canonical ending and any closing witness. An
unsettled wait reaches ERROR at the case bound and reports the owner table and
its last observed state.

A window judge reads the room's messages in the window, the writes and sends
the candidate made, and what happened; never every prompt the candidate was
shown, whose size grows with the square of the window's length. Each
expectation is grounded in intended product behaviour. A passed date, an
unconfirmed plan or an unrelated photo cannot establish that an event completed.

## When the evaluation is done

The suites are a fixed set of decision cases. Each corpus states its trial
count and binding statistic, and the operator states its pass-rate target. The
evaluation is done when every active corpus meets its target on the current
build. New cases come from new product decisions or from
defects a case missed, not from harness iteration.
