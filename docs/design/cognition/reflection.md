---
class: design
subject: "how one reflection runs the Cognitive Cycle: gather, notice, think, settle; how Nora looks around by herself"
owns:
  - looking around: "Nora looking at how things stand with the people, places, things and matters around her, with what she wants, at a rhythm of her own and without anything having happened"
  - gathering: "one part of what came in, put together because the areas its changes land in meet; what a reflection thinks about, instead of single changes"
  - noticing: "telling, of all that landed, what deserves thought: what touches a want, contradicts a prediction, answers something open or keeps coming back with no note"
  - in mind: "Nora's own wants, what the people near what came in want, what she expects and what she wants to find out; what a change is held against to tell whether it matters"
  - organising: "Nora putting what she holds in order: bringing together what is one thing, naming what has formed, ending what is over, seeing what is missing; it changes how her mind is arranged and makes nothing truer"
area: cognition
links:
  - {to: docs/design/cognition/cycle.md, rel: uses}
  - {to: docs/design/cognition/story.md, rel: uses}
  - {to: docs/design/cognition/loop.md, rel: uses}
  - {to: docs/design/cognition/retrieval.md, rel: uses}
  - {to: docs/design/cognition/execution.md, rel: uses}
---

# Reflection

This page is the one place that says how a reflection, a [wake](loop.md#passes), runs the
[Cognitive Cycle](cycle.md). It takes in what happened, looks back on what Nora did, looks around with what
she wants, and puts her own mind in order. The examples are invented.

**It thinks about what belongs together, never about one change after another.** Asked to go through a list
and record what changed, a mind writes a note for each line, and each note is a small tree of its own. So
the list never reaches the step that thinks.

```mermaid
flowchart TB
    accTitle: How a reflection runs
    accDescr: What came in and Nora's own looking around go to gather, done by code. A quick look notices what matters, and if nothing does the reflection ends. She then asks the graph what is related, thinks and decides, about one gathering at a time. Code settles each one. An intention goes to the engagement loop when its moment comes, and what comes of it is something that came in. Every step reads her mind, the graph, and thinking changes it.

    Came["What came in"] --> Gather
    Around["She looks around<br>with what she wants"] --> Gather
    Gather["1. Gather<br>code"] --> Notice["2. Notice<br>one quick look"]
    Notice -->|"nothing matters"| End(["ends"])
    Notice --> Think["3. Think<br>ask the graph,<br>understand, decide"]
    Think --> Settle["4. Settle<br>code"]
    Settle -->|"next one"| Think
    Settle -->|"an intention,<br>when its moment comes"| Engage["Engagement loop<br>acts, or stays silent"]
    Engage -->|"what came of it"| Came
    Mind[("Her mind,<br>the graph")] <--> Think
    Mind --> Gather
    Mind --> Notice
```

| step | who | is given | leaves |
|---|---|---|---|
| **gather** | code | what came in, and the look around when it is due | the [story](story.md), and in it the gatherings that are new, each with its [area](cycle.md#the-area) |
| **notice** | model, one quick look | the story, and what is **in mind** | which gatherings deserve thought, and what each touches; two that belong together become one |
| **think** | model, one gathering at a time | the same story, that gathering in full, what it touches, [what is between the people](relations.md), her lessons, her open intentions, what she can do | what she understood, and what she will do about it |
| **settle** | code | what was written for each gathering | each gathering finished, passed over, or given back |

| one day | among friends | at work |
|---|---|---|
| came in | Ana plays until 04:00 and writes "tired again"; Ben writes "slept 3 hours"; Carl posts noodles | "review not started"; the client asks about the date; somebody shares a holiday photo |
| **gathered** | the night, the game and both who are tired, with the exam and three earlier nights; the noodles | the review and the date, with the last two delays; the photo |
| **noticed** | the first: Ana wants to pass | the first: the client wants no surprises |
| **thought** | they play at night and it costs Ana study time; if so, calmer after the 12th. Ask her on the 13th | the review holds up the release; if so, the date moves again. Tell the lead by Thursday |

## Looking around

Whoever waits until something about Ben arrives never misses him. Somebody who did not come is no event. A
friend sees it by looking round the table.

**So at a rhythm of her own Nora looks around, with all her wants at once.** On a busy day it joins a
reflection that runs anyway; on a quiet day it starts one. She is shown how things stand and what is
different, since she last looked and against how it used to be:

| she is shown | among friends | at work |
|---|---|---|
| who was there, and who used to be and was not | dinner: Ana, Carl, Mia; until May also Ben | the weekly call without Tom |
| who has gone quiet, or come alive | Ana writes half as much | the design channel is busy again |
| what comes back at its times, and what has not come for longer than ever before | badminton, not for three weeks | the Friday report |
| what keeps coming and has no note | climbing, four times | the client's old system, in every call |
| a place, a thing or a project that changed, or stopped | nobody has been at the lake house since spring | three faults in the old system in one week |
| what is open, and nobody moves | who books the cabin | the review without a name |
| what was shared, and nobody made anything of | forty pictures of the trip | notes from five interviews |
| what became of what she started herself | six suggestions, two taken up, four unanswered | the same |

- **Code makes this view, by form, and nothing in it is a conclusion.** It reads events, what is counted from
  them, and which notes are open and whom they are about. It is made afresh for each look and kept about nobody.
- **She picks from it, and then the area comes.** The quick look reads the view; for what it takes up code brings back
  the area before she thinks. So "Ben" brings the late work on Fridays.
- **Each is measured against its own past**, never against others: somebody who seldom writes has not gone quiet, and a
  project that ships twice a year has not stopped.
- **It says what it cannot know.** Where nobody told who was at dinner, she cannot miss anybody. She can ask.
- **It is as large after a year as after a week**: what changed most comes first, up to a bound, and it says
  what it left out. What she has looked at and left is not shown again until something about it changes, or something in
  her does: a new want, or how she stands with somebody. Forty pictures may wait for the day she likes making things.
- **She reads it with a want**: "nobody left out" finds Ben, "I want to understand them" finds the
  climbing, "something of my own" finds the pictures. What she finds is a gathering like any other.
- **Finding nothing is a good end**, and the next look comes later. When she finds something it comes sooner again.
- In the first week there is little to see. Then she looks for whom she does not know yet.

## Gather

Code composes the [story](story.md) first. A gathering is a part of it, whatever sources its events came from.

| two changes share | gathered | among friends | at work |
|---|---|---|---|
| **something particular**: a thing, a matter, a note that is held | yes | the exam, the game | the contract, the release |
| **one thing everything leads to**: a person, a room, an evening, the unit, Nora | no | only Ana | only the project lead |
| **two such things of different kinds** | yes | Ana, and that night | the project lead, and that morning |

- **What everything leads to depends on the day.** What nearly all that came in shares joins none of it. In a
  week about one release the release says nothing; then they are gathered by its parts, and where it has
  none, the quick look puts together what people are trying to say with it.
- **What code cannot see, the quick look joins**, such as the same thing in other words: "I can't keep my
  eyes open" and "slept 3 hours".
- **Rather too much than too little.** The thinking can leave out what does not belong; it cannot add what it
  never saw. A gathering too large to think about at once is split at its particular things.

## Notice

It [orients](story.md#orientation) only to tell what may matter. **It is a first guess and never a judgement of
relevance**: what a thing means is known only after it is understood. So what it took to be going on is not handed on, in
doubt it lets through, and when thinking shows that something passed over belongs here, it is taken up after all.

Without something to hold it against, nothing matters more than anything else. **In mind** are Nora's own wants,
always; and, near what came in, what people want, what she [expects](expecting.md) and what she wants to
find out. A gathering deserves thought when it

| | among friends | at work |
|---|---|---|
| touches a **want**, hers or somebody's | Ana cannot study, and wants to pass | the client asks about the date |
| contradicts something she **expects** | the exam is over and Ana is still tired | the release did not move |
| answers something **open** | Ben says it is the new job | somebody names the reviewer |
| **keeps coming back** and has no note | Ana goes climbing for the third time | a new name in every review |

- What is said to Nora, what one of her passes left to answer and how something came out always deserve
  thought. Code can tell these by form and does not ask.
- **Passed over is not lost.** The event stays in the graph and comes back with its area. A new thing seen once
  waits for the second time.
- When nothing deserves thought the reflection ends here, and that is a good end.

## Think

One gathering is before her in the whole [story](story.md): what is new in it, what was held, how it is joined, when it
was. She [finds out what is going on](story.md#orientation) by herself, and [asks the graph what is related to
it](story.md#what-the-graph-adds). Then she answers two questions, and writes only what an answer changes:

1. **What happened, and why?**
   - What belongs together here, and what is behind it? Where two things could be, she holds both.
   - Who, what, when, where and how it was is there to read. Why was it so, what came of it, and what is still open?
   - Did somebody [take something on](claims.md#situations), ask for something or settle something, for whom and by when?
   - Has it come before? Then what came before it each time, and what was different when it did not come?
   - Where was I wrong, and what rested on it? Where she did something and can now see how it came out: was
     it right, and why or why not?
2. **What should happen?**
   - If this is so, what will I see next, and by when?
   - What would be good here, and is it mine to do? Do they perhaps know, or have it in hand? She may commit, change
     or end an [intention](graph.md#intentions), or leave it; often nothing is needed. This needs no news: an idea about
     what she has long known is reason enough.
   - How should what I hold here stand now? ([below](#organising-what-she-holds))

- **Understanding and deciding are one thought.** Handed to a later step, an idea that changed nothing in the
  graph would be lost on the way.
- What she writes brings back the area it lands in. She goes on while that shows her something new, and stops
  when it does not, or at a bound. A guess of hers brings back what speaks against it as well.
- Gatherings are thought about one after another, so the next already sees what the last one understood and
  decided, and does not do the same twice.
- To decide she may first look something up or prepare it: who is free, what it costs. What people see is done by
  the [engagement loop](loop.md#two-loops-over-one-graph).
- Her intention says in its own words which want it is for, and rests on the beliefs that make it sensible and on a
  want that grew. Its conditions are what she expects of it, so that she can be wrong about it too.
- **She joins first and writes after**: what belongs to what, and only then [the few words](claims.md#as-few-words-as-possible) that no edge can say.
  No step asks for a note per change, and no count of notes is a measure of a reflection.

## Organising what she holds

Understanding is not only more notes. It is that they stand in the right place, so that the next thing lands
where it belongs.

| what she sees | what she does | among friends | at work |
|---|---|---|---|
| two notes about one matter | [joins them](#joining-and-never-melting-together) | "Ana's exam" and "the test on the 12th" | "the client's date" and "the Friday deadline" |
| many things meet, and nothing stands there | gives it a name | the Thursday evenings | the move to the new system |
| a talk or a picture stands only with who it is from | joins it to what it is about, whatever that is | the dinner, the game | the release, the contract |
| something comes after the same kind of thing each time | says so in a claim about both, citing the times it did | after our dinners the photo is missing | after our releases the notes are missing |
| one note that has become several | makes each its own, joined to what they belong to | the trip: who comes, where, who pays | the release: review, date, sign-off |
| **a matter that has become another**: what comes in bears on nothing it still has open | gives the new one its own name, which says what it came from | the dinner that turned into a trip | the bug that turned into a rewrite |
| something held as open that is over | ends it, and says how it came out | the exam was last month | the ticket is closed |
| two notes that cannot both be true | holds the doubt, or settles it by what happened | works late, and is at the gym at six | done, and still open |

- **She does it where she is thinking**, as the last question. What nobody touches gets out of order too, and comes
  up when she looks around.
- **It arranges and never adds support.** Nothing gets truer by being put in order, no event is changed or
  removed. Joining, naming and splitting wake nothing. Ending or settling something changes what others rest on,
  and they are looked at again as after any change.

### Joining, and never melting together

Nora joins notes herself and asks nobody first, because it can always be taken back. The operator can
see what was joined.

| two notes are | she | later |
|---|---|---|
| **clearly one matter** | lets one lead and say how things stand; the other hangs under it, readable as it was, with what it came from | what comes in lands on the one that leads |
| **maybe one matter** | leaves them apart and holds "maybe the same" between them, as a guess | what happens settles it |
| **joined by mistake** | takes them apart, and each is what it was before | what came in since goes to the one it is about |

- **When in doubt, apart.** Two notes about one thing are untidy. Two things in one note make everything
  after it wrong: Ana's exam and Ben's exam are two.
- **The one that leads shows no more than each of them may** ([claims](claims.md#when-something-new-comes-in)).

## What brings it back

| what she held | comes back when | who says how it came out |
|---|---|---|
| a guess with a day | what it names happens, or its day has passed | the [judge](learning.md#the-chain), who did not write it: right, wrong, expired or unknown |
| what she believes will come again | she looks around and it has not come | she herself, from what is there |
| what she meant to do | its condition is met, or its time has passed | code, by the [verdict](graph.md#intentions) |
| what she wants to find out | something lands near it, or its day has come | she herself |
| a lesson | decisions that rest on it come out well or badly | code counts, the judge grades |

**Each such answer is news**, lands in the area of the belief it came from and is thought about there. One that is
only written down teaches nothing.

## What holds the steps together

- **A gathering is finished when it has been thought about and decided**, or passed over. Each is settled by itself:
  when a reflection is cut off, what was finished stays finished, and the others are given back and come
  first the next time.
- **It costs what matters, not what came in.** The story is composed once and stays as it is for the whole reflection;
  what one gathering changed is told after it. The thinking opens one gathering at a time, and only those that deserve it.
- **What was told in private stays there** ([principles](../principles.md)): it guides nothing elsewhere. A
  [direct room](../identity/direct-messages.md) has a reflection of its own.

## Why this shape

- **One session over the whole list** was how it ran. It was told to record what changed, so it recorded, and it met
  each older thing only when a line led to it.
- **Splitting by change, by room or by source** cuts one [story](story.md) apart ([loop](loop.md#passes)).
- **Noticing apart from thinking**, because whoever has the whole picture open already works on it, and passing
  something over then feels like leaving work undone.
- **One look for all wants**, not one for each: a year of new wants would otherwise fill every quiet day.
- **A view of how things stand, not a counter on every belief.** Code reads no belief, so it cannot count what one
  expected; and thousands of watched beliefs would tell her less than one look at the table.

**The reading that would reopen this**: one session given the same story, the same view and the same two questions understands as well,
and then the quick look goes; or what was passed over turns out, again and again, to be what was needed.
