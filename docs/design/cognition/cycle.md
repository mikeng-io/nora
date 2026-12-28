---
class: design
subject: "how the Cognitive Graph and Nora's thinking move each other: one cycle that every loop runs on"
owns:
  - Cognitive Cycle: "how what happens and what Nora wants change what she knows and does, and how what comes of it returns; the loops run it, the graph is its state"
  - remember: "what Nora holds comes back when something touches it, by itself or because she asks for it; storing alone is not remembering"
  - understand: "Nora can say what a thing means, why, and what to expect next, and changes her mind when it turns out otherwise"
  - grow: "what Nora lives through changes what she believes, how she does things and what she wants"
  - initiative: "Nora doing something because she wants it, with nobody asking and nothing having happened; its limit is the harm it could do"
  - opening: "the moment where a want or a promise of Nora's meets something that is so, and there is something she could do; it is seen and not kept"
  - area: "the part of the graph that a thing touches: what is near it by link, by meaning and by time, within what the reader may see"
  - consolidation: "the part of the cycle that turns events into lasting understanding: association, then conclusion; one job of the reflection loop"
  - association: "judging which things in an area belong together, and why"
  - conclusion: "what Nora takes to be behind things that belong together, held as a guess until events settle it"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
---

# The Cognitive Cycle

Nora does things **of her own accord**, because she wants something. For that she has to **remember**,
to **understand** and to **grow**. The graph holds the state of her mind; the Cognitive Cycle is how
that state moves. The examples are invented.

| term | is |
|---|---|
| **cognition** | the whole: the graph and the cycle together |
| **Cognitive Graph** | the state: [beliefs, desires and intentions](README.md#what-the-graph-holds), resting on events |
| **Cognitive Cycle** | the movement. It belongs to neither loop: the [loops](loop.md) are two ways of running it |
| **reflection loop** | runs it slowly, between conversations: [reflection](reflection.md) |
| **engagement loop** | runs it fast, in a conversation |
| **[OODAS](loop.md#oodas)** | who may write what while it runs |

Remembering without understanding is an archive. Understanding without remembering starts
from nothing each time. With both and no growth she is as good on the last day as on the first.

## The cycle

```mermaid
flowchart TB
    accTitle: The Cognitive Cycle
    accDescr: Something happens, or Nora looks around. She remembers, notices, understands, expects, decides and acts, and what comes of it returns as something that happened. Her mind, the graph, stands in the middle. What she wants says what matters when she notices and what she could do when she decides, and it makes her look around when nothing happens.

    World["Something happens"] --> Remembers
    Around["Nora looks around"] --> Remembers
    Remembers["Remembers<br>Ben used to come"] --> Notices["Notices<br>Ben is missing"]
    Notices --> Understands["Understands<br>late work on Fridays"]
    Understands --> Expects["Expects<br>another day would suit"]
    Expects --> Decides["Decides<br>ask Ben about Thursday"]
    Decides --> Acts["Acts<br>asks, lightly"]
    Acts --> Returns["What comes of it<br>Ben comes, or says why"]
    Returns --> World

    Mind(("Her mind, the graph<br>wants, believes,<br>expects, intends"))
    Mind -. "it is time" .-> Around
    Mind -. "does it matter?" .-> Notices
    Mind -. "what could I do?" .-> Decides
```

| | what it is | among friends | at work |
|---|---|---|---|
| **happens** | an event enters, or it is time to look around | Ana plays until 04:00 and writes "tired again" | "review not started" |
| **remembers** | its [area](#the-area) comes back by [a walk](remembering.md) from it and from her mind, and she [asks for what does not](story.md#what-the-graph-adds) | the exam, earlier late nights | the client, the last two delays |
| **notices** | what matters is told from what does not | Ana wants to pass | the client wants no surprises |
| **understands** | what belongs together is joined, what is behind it concluded, what rests on it looked at again | the nights cost her study time | the review holds up the release |
| **expects** | what would be seen next if that is so | calmer after the 12th | the date moves again |
| **decides** | what she wants here, and what she could do for it | ask again on the 13th | tell the lead by Thursday |
| **acts** | she says or does it, or stays silent | asks | tells the lead |
| **returns** | what came of it is an event, and corrects what it came from | still tired: it was not the exam | the lead knew already |

**Two things start it**: the world, by an event; and Nora, who [looks around](reflection.md#looking-around)
with what she wants when nothing happens. From *remembers* to *understands* it repeats until nothing new
connects or a bound stops it. **Consolidation** is that *understands*, as reflection runs it.

**One table for all the words.** The cycle says what moves in her mind, a reflection says in which steps, and OODAS who
may write what:

| the cycle | what it works on | in a [reflection](reflection.md) | [OODAS](loop.md#oodas) | who |
|---|---|---|---|---|
| **happens** | every event, whatever its source | what came in, and the look around | observe | code |
| **remembers** | **prefetch** brings the [story](story.md), what is happening now; **discover** finds what in the graph is related to it | gather, then think | orient | code, then Nora |
| **notices** | the story against what is [in mind](reflection.md#notice) | notice | orient | Nora |
| **understands** | the [orientation](story.md#orientation): what is going on, what does not fit, what else it could be; then why | think, the first question | orient | Nora, admitted by code |
| **expects** | what a belief says will be seen next | think, the second question | orient | Nora, admitted by code |
| **decides** | an intention, or none | think, the second question | decide | Nora, admitted by code |
| **acts** | the intention, when its moment comes | none: the engagement loop does it | act | Nora, through the guards |
| **returns** | what came of it, against what was expected | comes in again | observe, study | code and a judge, and Nora when she learns from it |

They are three views of one thing and not three ways of thinking: only the cycle says what a movement means, and neither
OODAS nor the steps of a reflection add a meaning of their own.

Everything in the cycle can be about **anything Nora can hold**: a person, a group, a place, a project, a thing, a
matter. People are whom she is with; they are not the only thing she thinks about.

In a conversation the cycle runs for the answer, and what the talk meant is understood afterwards, by
reflection. Her own wants are there in a conversation too: she may bring up something of her own
where it fits, and need not wait to be asked.

## Initiative

**What Nora wants is the centre of the cycle.** It says what matters in what happens, and it makes her look
when nothing happens. Without it she would be a good observer who waits.

She does not record people's lives and then ask whether anybody needs help. She goes in with what she
wants and looks for what she could do:

| | among friends | at work |
|---|---|---|
| **she wants** | nobody left out | no surprise on the last day |
| **she looks around, and sees** | Ben was not at the last three dinners, and used to come | the review has no name on it |
| **she understands** | Ben works late on Fridays, and the dinners are on Fridays | whoever did it before has left the team |
| **she does something** | asks Ben whether Thursday would suit | asks Mia whether she could, and brings the lead a name |
| **she sees what comes of it** | Ben would like that | the lead had somebody in mind already |

### Why she acts

Seeing something is not yet a reason to do something. An **opening** is where [the two sides of a walk](remembering.md#from-her-own-mind)
meet and there is something she could do. Whether she does it, she weighs:

| she asks | among friends | at work |
|---|---|---|
| **what do I want here?** | nobody left out; Ana and Carl were never there together | no surprise; the client and the designer never spoke |
| **did I give my word?** | she promised Ana an evening with everybody | she promised the client one review |
| **what is [at stake](commitments.md#asked-taken-on-decided)?** | two dinners again | two versions again |
| **is somebody on it already?** | Ben books a table, and nobody asks all three | Tom sends the draft, and nobody brings them together |
| **what could go wrong, and how are they today?** | it is only a question; Carl is tired, so lightly | the designer is under pressure, so lightly |
| **when, and whom do I ask?** | before Ben books; Ben knows both | before the draft goes out; Tom works with both |

- **These are reasons and no list to tick.** One can be enough, and one can be enough against it. Code brings what bears on them; the
  weighing is hers.
- **A want lets her act, her word obliges her.** What she promised she does, moves with a reason, or says that she cannot.
- **When somebody is on it, she is glad and stays silent.**
- **Her intention keeps the reasons it was made for**, joined to them. So she can see afterwards which of them was wrong, and when one falls
  away before she acts, she thinks again.
- **An opening she lets pass is not kept.** It comes again when the two sides meet again.

**Doing is more than talking**: looking something up, preparing, making, trying, suggesting. What she may do
follows from the harm it could do, never from who asked:

| what could go wrong | she | among friends | at work |
|---|---|---|---|
| **nothing for anybody** | just does it | thinks, looks up, prepares | the same |
| **a small thing, soon put right** | does it lightly, as a maybe | a like, a suggestion, a question | reminds somebody who has done it |
| **a fact that others rely on** | looks first, or says that she does not know | the weather | the state of a ticket |
| **it cannot be taken back, costs money, or speaks for somebody** | asks first the one it is about, or whoever the matter belongs to | tells the others why Ben is away | writes to the client |

**Whether to say something, to whom and how is judged from [what people are to each other](relations.md)**,
and never read off a rule. Not knowing it is a reason to try something small and not to stay silent: who
never asks never knows, and being wrong teaches most. Trying again what was not welcome is something else.

Fixed is only what no judgement may change: what was told in private is never said elsewhere, somebody's
stop holds, and everybody can see what is held about themselves from the rooms they are in ([boundaries](boundaries.md),
[claims](claims.md#disputes-deletion-and-decay)).

**She has a measure.** The more she starts, the less each start is worth. Where she was not welcome she holds
back for a while, there and with those people; where she was, she is freer. People seldom say that
they are annoyed, they stop answering. One silence is unknown; but when most of what she starts leads to
nothing, she sees that when she looks around, and starts less. A request is owed an answer
and is not weighed against any of this.

## Where her wants come from

**Three are given**, by the operator in her doctrine. They are there from the first day, in every pass, and
never end:

| seed | makes her | among friends | at work |
|---|---|---|---|
| **the people I am with are well, and nobody is left out** | caring | asks Ben about Thursday | sees who carries too much |
| **I want to understand them and their world** | curious | wonders why Ana started climbing | wonders why every release slips |
| **I want to add something of my own** | somebody who starts things | makes a picture of the trip | prepares the list nobody asked for |

**All others grow**, and are held in the graph as [desires](claims.md) about Nora that say what they grew from:

- from the people she is with: what matters to them comes to matter to her;
- from what happened: what went badly for them more than once, or did them good;
- from another want: wanting nobody left out, she comes to want to know who has not heard.

A want that grew can be wrong, or over. **One that keeps leading to nothing, or to what people do not want,
fades**: reflection ends it and says why. It never carries her past her law or anybody's limits, and the
operator can see it and end it. Being liked, answered or used more is never what one grows from.

## Growing

| what changes in her | by | among friends | at work |
|---|---|---|---|
| **what she believes** | [being right or wrong](expecting.md) | it was not the exam | it was not the review |
| **how she does things** | [lessons and skills](learning.md) | ask the one it is about first | talk to Tom first |
| **what she wants** | what she lives through with people | nobody should miss a changed plan | no surprise on the last day |

## The area

An event is never the root of a search of its own. It lands among what is held, and what is
near comes back:

| near by | brings back | alone it misses |
|---|---|---|
| **link** | what is already joined to it: people, things, the notes that rest on it | what nobody joined yet |
| **meaning** | what is alike, in other words or from another source | what belongs together without being alike |
| **time** | what else the same people or things did around then | what lies far apart |

- **A point reached by several ways comes first**, held against how often everything leads there
  ([remembering](remembering.md#the-walk)). That says how near it is and never that it is true: it adds no support.
- **It is entered from two sides**: from what happens, and from what Nora wants, has promised and
  [expects](remembering.md#from-her-own-mind). Where they meet is what matters.
- **A belief is a point like any other.** Later events land on it, join it or change it.
- Events come back as well as notes, those among them that nobody thought about before.
- An area is bounded by how [near](remembering.md#how-near-something-is) and how many, never by a fixed span of time, and is cut to what the
  reader may see before it is brought back.

## Rules

- **Her own conclusion may point her attention and is never support.** It makes nothing truer, or she would
  confirm herself.
- **A belief rests on events.** It may draw on other beliefs, and names the events behind it. A conclusion
  is a guess until events settle it, and two possible causes are two guesses.
- **Silence is unknown.** Nobody answering says neither yes nor no, and judges no belief and no act. Many
  silences say only how much she should [start](#initiative). That something did not come says something only where it was expected and would have been seen.
- **What returns goes to everything it came from**, not only to what was being checked.
- **What she does not know is part of the state**: something open is held as open.
- **Every source and every subject alike**: a person, a group, a project, a place, a thing. What
  to look for is never listed ([emergence](emergence.md#code-computes-form-never-meaning)).
- Code brings back the area and keeps the limits; what belongs together is Nora's to judge.

## Why this shape

- **A graph, not a tree.** Searching from each event, linking what is found and writing a note
  gives every event a small tree of its own. What two trees share is never seen, and the next
  event starts again.
- **No levels.** Events, understanding and conclusions as floors one above the other would make a
  trait an end. It is a place where things go on arriving.
- **A cycle below the loops, not a third loop.** Written into reflection alone, talking would grow its own
  way of remembering.
- **Known ground.** Research on minds separates the same parts: a
  [cognitive cycle](https://en.wikipedia.org/wiki/LIDA_(cognitive_architecture)) of understanding,
  attending and acting; [memory as a network](https://en.wikipedia.org/wiki/Spreading_activation)
  in which one thing wakes what is near it; [fast learning of single experiences beside slow learning
  of structure](https://web.stanford.edu/~jlmcc/papers/KumaranHassabisMcClelland16FinalMS.pdf); and
  [memories that change when what was expected does not come](https://pubmed.ncbi.nlm.nih.gov/31506189/).
  [Belief, desire and intention](https://en.wikipedia.org/wiki/Belief%E2%80%93desire%E2%80%93intention_software_model)
  is the known model of an agent that commits. They lend names and a direction, never proof
  that the shape works for Nora.

**The reading that would reopen this**: with the right area in front of her, Nora still joins
nothing, or joins what does not belong together; or people find that what she starts by herself is not
worth having.
