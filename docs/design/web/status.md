---
class: design
subject: "status, the place that says whether every part of Nora works, what a fault means for people, and since when"
owns:
  - status place: "the part of Manage that shows every part of Nora that is switched on as working, slow, down or not to be checked"
  - interruption: "a recorded stretch of time in which a part of Nora was slow or down"
area: web
links:
  - {to: docs/design/web/manage.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
  - {to: docs/design/obs/README.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
---

# Status

When Nora stays silent, the people around her cannot tell whether she chose to or could not
hear them. Whoever looks after a unit finds that out here, without knowing what she is built of.

It is a view of [Manage](manage.md) and open to the same people. What it shows is the same for
all of them, since the parts of an installation serve every unit in it.

## What it says first

One sentence: that all of her works, or what does not, the worst first. Then every part, in the
groups people think in and not in the ones she is deployed in:

| group | parts |
|---|---|
| **hears and answers** | each platform she is on, with its bridge; voice, and writing down what was spoken |
| **thinks and remembers** | the way to her model, and reflection |
| **reaches further** | where people are, what they are doing online, social reading, files, the computer |
| **lets people in** | sign-in |

A part that is switched off is not there. Nobody has to wonder about something she never had. Her
database is not there either: without it there is no answer to show, and the page says that.

## What a part can be

| state | means | is drawn as |
|---|---|---|
| **works** | it was checked and answered as it should | its thread runs whole to her |
| **slow** | it answers, and late or only in part | its thread hangs slack |
| **down** | it was checked and did not do its work | its thread is cut |
| **not to be checked** | nobody can say, for its last sign of life is too old | a dotted thread |

- **It shows what Nora recorded**: every change of state, and in between a sign of life whatever the
  state is, so silence means that nobody recorded. The page asks nothing of a bridge itself, so
  looking at it costs her nothing.
- **A part is judged by whether its source answered, never by a person's account.** While a source
  answers, whoever links, unlinks, leaves or hides an account changes nothing here, or everybody
  would be told of it. While it fails, one of them can move the state, because a source that nobody
  uses is not asked; and the end of a fault in reading stories can hint that somebody posted one.
- **What could not be asked, or not be told, is not said to work.** Nothing is recorded then, and
  the part is soon one that nobody can check.
- **What cannot be checked is never shown as working**, and neither is an answer that has itself grown
  old while the page was open.
- **Quiet is not a fault.** A room in which nobody wrote all night has a bridge that works.
- **A fault is said by what it means for people**: that what is written on WhatsApp does not reach
  her, not that a socket closed. The words are the portal's own, chosen by the part and by a reason
  from a closed set; nothing that a service wrote is repeated.
- **Where a person has to do something, it says what and who can.** Where she mends it by herself, it
  says that she is trying.
- Pairing, connection and queue answer [different
  questions](../platform/liveness.md#gaps-and-visibility). Where it is known which of them is wrong,
  that one is named; where it is not, the page says what the fault means and guesses no reason.
- **The page cannot tell of an outage of its own way to her.** When she does not answer, that is
  what it says, over what it last knew and how old that is.

## The days before

Each part has a strip of the last ninety days, sewn like a seam: a stitch for a day on which it
worked, a loose one for a day on which it was slow or away for more than a few minutes, a cross where
it was cut that long, and a pinprick for a day that nobody measured. A fault that was recorded is shown
however little of that day was measured; that a part worked is claimed only of a day most of which was.
What lies before its first record is not measured, and neither is what came after her last answer.
The page says from when on there is a record. Opened, a part lists its interruptions: from
when to when, how long, and why if that is known.

There is no percentage. One would have to count the days that were not measured either as working
or as not, and both are claims that nobody checked.

## What it does not show

- Accounts, handles, addresses, or the words of an error.
- How much was said, by whom or in which room.
- Traces, logs and metrics. They stay where they are [kept](../obs/README.md).

Nothing can be restarted or switched here. That is the operator's, on the host.

## Why this shape

- **For people, not for the operator.** The operator has a console with every number in it. What was
  missing is a page that tells somebody who runs a family's or a team's Nora whether to wait, to
  write to a person, or to pair a phone again.
- **Threads that run to her**, because the question is not whether a service is up but whether it
  reaches her. One look shows which one is cut.
