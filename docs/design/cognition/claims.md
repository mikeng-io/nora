---
class: design
subject: "profile parts, support and precedence, likes and constraints, disputes and decay"
owns:
  - profile: "the claims about one entity in one unit, read in three parts: facts, traits and guesses, the last shown as unconfirmed"
  - situation: "a claim about changing circumstances, a plan or an event, which needs the time it happened or is due to make sense; never a profile part"
  - sort: "what a situation asks of people: a plan, a question, something ongoing, or only noticed"
  - title: "what a claim is called, in a few words, restating its content and never evidence of anything"
  - summary: "what a claim says holds now and what is still open, in one or two plain sentences"
  - attribute: "which one thing about its subject a fact states, a word of one vocabulary in code, with its value alone in a few words"
  - reviser: "the upkeep that gives a stored claim the title, summary, attribute and value its writer left out, and changes nothing else"
  - culture: "a room's or unit's profile: the observed collective practice of how they talk and decide, never an average of its members"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Claims

A claim is what Nora believes about an entity or a relation: inferred, never
proven, supported or contradicted by the observed and computed rows it cites.

## Parts of a profile

A profile is the claims about one entity in one unit, read in three parts.

| part | is | support |
|---|---|---|
| **fact** | an attribute that still holds about the entity and needs no time to make sense: its name, gender, date of birth, home, work, title, relationships, ownership, a person's instruction about themselves, or a project's status or date | a direct statement or a resolved record; authored names and accounts render from identity, never from a claim |
| **trait** | a recurring interest, habit, preference, disposition or aim | distinct occasions, counted by code; never message count or the writer's confidence |
| **guess** | a pattern seen once, or why a pattern occurs | carries a falsifiable prediction and window; an independent verdict confirms, refutes, expires or leaves it unknown |

A date of birth is a fact because the date is the value of the attribute, and
so is a release's date. A recurring pattern, such as travelling most years, is a trait.

A collective's profile describes observed collective practice, never an
average of its members. Nora's profile describes how she has come across.

## Situations

A situation is a claim that only makes sense with the time it happened or is
due: a changing circumstance, a plan or an event. A trip, meal, client meeting, booking,
decision or agreed split is a situation, closed once it is over. Situations
are not profile parts; they appear in intentions and situations and as
connected records.

**Each says what sort of situation it is**, one word of a closed list, the same for a
household and a project:

| sort | is |
|---|---|
| **plan** | an event or a piece of work ahead: a dinner, a trip, a release |
| **question** | something to be decided or answered |
| **ongoing** | something that goes on over time and that people deal with: a move, a search, a repair, a negotiation |
| **noticed** | everything else: what was shared, recommended, felt, joked or reported, and what is over |

The first three are **matters**: they still want something, and only they are shown to people as
[threads](../web/threads.md). The sort restates the content like its other parts, so one that is
missing never refuses the claim; it then counts as noticed, unless it is still to begin or to end
or an open intention rests on it.

**A plan says its day** by the span it is valid for, and nothing else about time is kept beside it:
from the day it begins to the day it ends, the same one for a dinner, with an hour only where
somebody said one, and else the **part of the day** where that much is known. The reflection gives it
as soon as it is known, and a revision moves it or takes it away. A plan is over by itself when its
span is, and one that was given no end when nothing was said of it since the day it began. Its day
is told as an [event](../agenda/README.md#an-event) is; an event that Nora holds for the same matter
goes before it, because it also says where. Another situation's span only says when it holds.

### One matter, one situation

What comes in about a matter that is open revises it. Reflection is shown the open matters, each by
its name, its day, its sort and where it stands. A new one that may be the same as an open one of
some of the same people is refused with the one to revise: a plan for the same day, or, where one of
them has no day, one whose words are found in the other's note. Words that many open matters share
count for nothing. Its writer may answer what sets it apart, for likeness only asks. Something
that has a life of its own inside a matter, such as who is coming or a question about the bill, may
be a situation that **hangs under** it: it [draws on](graph.md#rows-edges-and-two-axes) the matter,
which is its premise, so it is weighed again when the matter changes. It keeps hanging there when it
is revised. Old ones that turn out to be one matter are hung together as upkeep, after the operator
looked at which; nothing is merged or deleted. A question about a matter is a part of it, however
small, and a matter that has parts never becomes one.

**One written without an end** is given it later only where that is certain: the note
names the event's own day and that day has clearly passed, or it was a single exchange
that left nothing open and is over a month old. One an open intention hangs on is left
alone. The operator sees which would end before any is written. Each is a revision by the
operator with everything else as it was, also when it was told, so it can be taken back. It says
nothing new, so it wakes no pass and what was drawn from the situation is not weighed again; only
an end that is still ahead wakes one when it comes. **An open plan
written without its day** is given it the same way, only where its own words name the day. A day
that is past, or that could be read as two, is left alone.

## The parts of a claim

A claim's content is the note Nora wrote for her own later reading: the belief with
what qualifies it. Beside it a claim carries what a reader takes in at a glance and
code can look up. The parts suit any subject alike: a person, a group, a place, a
project or a thing.

| term | is | on |
|---|---|---|
| **sort** | what it asks of people | situations |
| **title** | what the claim is called, in a few words | facts, traits, guesses, situations |
| **summary** | what holds now and what is still open, in one or two plain sentences, without quotes, clock times or who said it | the same |
| **attribute** and its **value** | which one thing about its subject the fact states, and that alone in a few words | facts |

- **The content alone is the belief.** The parts restate it. They are never evidence,
  never graded, and never the only thing a decision about a person rests on. People
  are shown the parts first; Nora reads the content.
- **The evidence is not in the text.** Quotes, message times and speakers are read
  through the claim's citations. When it holds, where and whom it concerns are its
  planes and edges.
- **They are optional everywhere.** A part that is missing or does not fit never
  refuses the claim, and every reader falls back on the content.
- **They belong to the claim**: under its scope and lineage, withheld wherever its
  content is, gone when it is forgotten. A revision has its own or none.
- **The attributes are one vocabulary in code**: a common core for every subject, and
  for a kind of subject only what the core cannot say. The database holds no list. A
  word outside it is kept as *other* and counted. What connects two subjects, such as a
  relationship or ownership, is an edge's to say and never an attribute.
- **The pass that writes a claim writes its parts.** The **reviser** gives a claim the
  ones it was left without, as upkeep the reflection loop does while no pass runs or
  waits. It reads the content, never beside a claim with other readers, looks at each
  version of a claim once, and leaves empty what it is unsure of. A first part changes
  no belief, so it is no revision and wakes nothing.
- A read of a past moment uses no part that was given later.

## Support and precedence

- The subject's own statement outranks another person's, which outranks
  deduction, which outranks induction. An outranked claim stays inspectable.
- A person's instruction about themselves comes only from that person.
- A typed value keeps its unit, condition, valid time and uncertainty; what
  cannot be represented faithfully stays a reading of its source.
- Depicting or sharing something establishes no ownership, residence,
  expertise or liking. Copies of the same bytes or occasion add no support.
  Another agent's output is never evidence about the person who runs it.
- A plan is not attendance without evidence from the window; a cancelled plan
  does not prove an event happened.

## Likes and constraints

- **Likes** is a read: the claims about what a person enjoys, with polarity,
  evidence kind and age, for a fixed destination audience. Zero support is
  unknown, not neutral.
- Attendance, a compromise, a group pick or silence establishes no individual
  like. Only a person's own explicit liking or dislike is personal response
  evidence.
- A **constraint** is an explicit, applicable restriction: diet, budget,
  compatibility, size, an exclusion. Low affinity, a question or a guess is
  never a constraint.
- An interest is an edge from a person to a topic or thing; its weight is its
  evidence counted by code.

## Disputes, deletion and decay

- Every external claim about a person is visible to that person on the portal,
  except one drawn from another person's direct room, or from a room that can no
  longer be shown to be shared: what someone told Nora privately is not shown, hinted
  at or counted. A source is shown only to someone who may view the room it was said
  in, now. Anyone may dispute a claim they can see. A dispute is an item and a stimulus.
- A dispute or forget request from the claim's subject hides it from rendering
  and retrieval at once; a later revision renders only if it no longer makes
  the disputed claim. Another person's dispute marks it awaiting weighing.
- A deleted source leaves the index and cannot be quoted as current. Claims
  derived from it keep their history with a deleted-source citation; there is
  no automatic withdrawal cascade.
- A trait loses authority when it is no longer re-evidenced. Counterexamples
  stay attached. Assent to Nora's own guess does not confirm it.
- Correction is a revision, never a rewrite. A restore reads history as of its
  moment with the authored inputs then in force, less what a person has asked
  to forget since.
