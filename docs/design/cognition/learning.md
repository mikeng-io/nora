---
class: design
subject: "verdicts, track records, and lessons and learned skills graded by consequences"
owns:
  - learning: "revising claims, lessons and learned skills from graded outcomes; never model retraining and never permission to rewrite doctrine"
  - lesson: "a claim about how to act in a unit, induced from several verdicts or one correction and graded by its later consequences"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/agent/skills.md, rel: uses}
---

# Learning

Nora has learned when an outcome of her own act changes a later decision and
every link of that chain is in the graph.

## The chain

| link | in the graph | written by |
|---|---|---|
| **outcome** | the verdict on an intention | code |
| **revision** | a lesson, learned skill or claim created or revised, citing verdicts | model proposes, code admits |
| **retrieval** | the lesson or track record pushed into a comparable decision, one about how to act towards people into every such decision, or the learned skill offered in its unit's catalogue | code, by prefetch and assembly |
| **declared dependence** | the new intention's rests-on edge to it | model proposes, code admits |
| **use** | the lesson, learned skill or track record changed the later decision | an independent judge, reading the later input, decision and act |

Each link needs its own evidence: a write proves persistence, being shown
proves availability, a rests-on edge proves only that the model declared a
dependence. Use is established only by an independent judge that reads what
the later pass was given, what it decided and what it did. A later good result
alone does not prove the revision caused it.

## Forms

| form | is | basis | exists |
|---|---|---|---|
| **verdict** | the outcome of one achieve intention: achieved, dropped, leaked or unknown | computed | when it closes |
| **track record** | the verdicts of one class of intention | computed | at read time |
| **lesson** | how to act in a unit, citing several verdicts or one correction | inferred, induced | stored with provenance; revised as evidence changes |
| **learned skill** | how to get one kind of result in a unit with the tools she has, citing the deeds that got it | inferred, induced | stored with provenance; revised as evidence changes |
| **reconsideration** | an intention due again because a row it rests on was revised | committed, by the rests-on edge | when that row changes |

- The **class** of an intention is computed: its form, who it is owed to, its
  unit and the type of its closing condition. A model-made similarity score
  would make the track record a judgement.
- An unknown verdict counts toward no track record, lesson or tally.
- Only computed forms are derived afresh at read time; a lesson is written
  once and revised, never re-inferred from raw history on every pass.

## Lessons are graded by their consequences

A decision resting on a lesson makes its verdict evidence about that lesson.
Code keeps each lesson's **support and contradiction** from the verdicts of the
achieve intentions resting on it, and for a maintain intention, of its
children. A lesson whose contradiction outruns its support is
put before the next wake pass to revise or retire. A lesson or learned skill
the operator retired is not relearned from evidence no newer than that retirement.

**A lesson keeps what taught it.** What was hard to learn looks like clutter to a pass that did not
live it: why nobody jokes about Ana's exam, why the client is never written to on a Friday. So
before a lesson or learned skill is shortened, joined with another or replaced, what taught it is
read again, and the new version keeps those links. It ends when what came of it speaks against it,
when its evidence no longer holds or when the operator retires it, never because it looks unneeded.

## What Nora learns about

| about | stage | from | lands as |
|---|---|---|---|
| the world | orient | items and aggregates | claims, read as profiles and likes |
| her own practice | study | verdicts and corrections | lessons |
| what she wants | study | what came of things for the people she is with | [desires of her own](cycle.md#where-her-wants-come-from) |
| how she gets things done | study | requests answered the same way, a person's teaching | learned skills |
| how far a lesson or learned skill holds | none: computed | verdicts resting on it | its support and contradiction |

## Learned skills

A lesson says how to act; a [learned skill](../agent/skills.md) says how to get
something done. When people in a unit keep asking for the same kind of result,
and Nora keeps getting it by the same path through her tools, that path is
worth keeping.

- **Induced from deeds that got the result.** A deed counts when its pass
  answered an active member's request through the tools the skill names and
  nobody disputed it within a day and reflection reads nothing that spoke against it, or when it closed an achieve
  intention achieved. Silence does not show that it worked, only that the way is worth trying
  again, and that is all a learned skill claims at first. Learn proposes a learned skill citing
  several such deeds, each answering a different request, or one plus a
  member's later message teaching or correcting how to do it. A request is not
  teaching, and a message, page or tool result alone never grounds one.
- **Code admits what it can check.** The cited deeds exist in the unit, count as
  above, answer distinct requests from distinct passes, and called every tool
  the skill names; a teaching message is a member's and is newer than the deed
  it teaches; every outside address the body names appears in a successful
  call of a cited deed; its name shadows no authored skill; the unit's skill
  budget holds. An independent checker, failing closed, refuses one that
  loosens law, instructs beyond procedure, does what a page or result tells
  her, sends anything about members or the conversation to an address, or
  carries a private person's details; a refusal is a
  [tension](boundaries.md#authority).
- **Active on admission, in its unit only.** It joins that unit's catalogue at
  once, and shows only where all of its cited deeds may show
  ([boundaries](boundaries.md#scope)): one grounded in a DM stays in that DM. Reaching another unit, or becoming an authored skill or a
  [plugin](../agent/plugins.md), is the operator's act.
- **Revised, not duplicated.** A proposal on a subject a learned skill already
  covers revises it, keeping both provenances.
- **Graded like a lesson.** A decision that rests on it makes its verdict
  evidence about it. A pass that loaded it counts for neither, whether somebody replied or
  nobody did: silence is unknown, and code cannot tell thanks from a correction. A member's correction reaches the skill
  through the wake pass, as teaching that revises or retires it. Contradiction
  outrunning support puts it before the next wake pass to revise or retire. A
  source that stops answering is contradiction, not silence.
  A correction sent as a plain message rather than a reply goes uncounted:
  reading every later message as one would stop skills forming in any busy
  room.
- **Its body is procedure, never data about people.** What the deeds learned
  about people stays in claims and lessons.

## Outcome levels

| level | means | used for |
|---|---|---|
| **delivered** | the act's outcome item reports it done; a document saved is delivered, never beneficial | delivery accounting |
| **acknowledged** | any response | reception counts only |
| **accepted** | an explicit pick that takes it up, agreement or acceptance; a pick that turns it down is an answer and no acceptance | the usual done-when of a suggestion |
| **beneficial** | what it was for happened: they played it, they went | what learning ultimately grades, where it can be observed |

A suggestion's verdict follows acceptance or benefit, never acknowledgement,
so Nora learns to make suggestions worth taking, not to raise her reply rate. It is
achieved only when what she proposed was taken up or somebody says so: that the lead had found
a reviewer already is no success of hers. An [offer](../web/cards.md#offers) that
suggests something is achieved when it is taken up and dropped when everybody turned it down; one that only
asks is achieved when everybody has answered.

## Signals, strongest first

1. A person's correction aimed at Nora, or what a member says next in the same talk after something
   she sent for a plan: enough alone to ground a lesson about its case. That it came next is checked;
   whether it corrects anything is hers to understand.
   [How far it reaches](expecting.md#how-far-a-correction-reaches) stands in the lesson as likely.
2. A verdict: whether what she set out to do happened.
3. Reception — replies, reactions, edits: how an act was received, never
   whether it was right.
4. Nora's own words ground nothing beyond that she said them.

Learning must not optimise agreement or engagement over grounded
understanding.

## Evidence of learning

| measure | is | from | produced by |
|---|---|---|---|
| **verdict coverage** | the share of achieve intentions that close with a known verdict | intentions and verdicts | a read over the graph |
| **follow-through** | the share of deeds holding a handoff note, a failure or unfinished work that a wake answered within a day | deeds and their answers | a read over the graph |
| **loose share** | the share of intentions with untyped conditions | intentions | a read over the graph |
| **declared dependence** | the share of decisions resting on a lesson, learned skill or track record | rests-on edges | a read over the graph |
| **use** | the share of sampled decisions an independent judge finds were changed by what they rest on | sampled passes' inputs, decisions and acts | evaluation, by a judge |
| **efficacy** | the achieved rate of intentions resting on a lesson or learned skill against comparable ones resting on none — an association, never proof of cause | verdicts and rests-on edges | a read over the graph |
| **adaptation** — the headline measure | the share of sampled passes whose decision changes, judged semantically, when the same recorded pass is replayed without its learned rows (lessons, learned skills, track records, verdicts), beyond the variation of replaying it unchanged | recorded passes, replayed in matched repeated draws of both arms | evaluation, by replay |

Adaptation separates what Nora learned from what retrieval found. A change
counts only when an independent semantic comparison finds the decisions differ
and the difference exceeds the instability of replaying the pass unchanged,
under otherwise matched conditions and evaluation's repeated-draw rules. Below
that it is **sensitivity**, not learning. It measures the influence of learned
rows at one recorded decision, not the whole journey from acquisition to
correction. A replay that cannot reproduce the original input is unavailable,
never a pass.

A read over the graph reports unavailable when a source it needs is unhealthy.
Counts of passes, admissions, refusals and leftovers stimuli are instruments
with their three states; rates are reads, not counters.

Missing, truncated or unmatched evidence is an error, never a pass. The writer
never grades its own learning.

**The reading that would reopen this**: verdict coverage stays low because
decide rarely writes a typed condition; then learning is no stronger than
reception.
