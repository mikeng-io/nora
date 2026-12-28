---
class: design
subject: "Health, the place that says whether every part of Nora works, what a fault means for people, and since when"
owns:
  - health place: "the place in the portal that tells everyone signed in whether each part of Nora that is switched on works, is slow, is down, needs somebody or cannot be checked"
  - way to stand: "one of the six words, each with its mark, that every page of the portal has for how something is now: works, slow, needs you, down, off, not checked"
  - interruption: "a recorded stretch of time in which a part of Nora was slow or down"
area: web
links:
  - {to: docs/design/web/README.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
  - {to: docs/design/obs/README.md, rel: uses}
  - {to: docs/design/api/contracts.md, rel: uses}
---

# Health

When Nora stays silent, the people around her cannot tell whether she chose to or could not
hear them. They find that out here, without knowing what she is built of.

It is a [place](README.md#places) of its own, open to everyone signed in, since the parts of an
instance serve every unit in it. Whoever may manage something sees [more of
it](#who-sees-what).

## What it says first

One sentence: that every part on the page works, or what does not, the worst first, and then it leads
to the row of that part and opens it. Where the worst is one part alone, what that means for people
stands right below, with [the way to mend it](#one-answer-everywhere) for whoever can. While nobody checks whether her model answers, it says that too, for it decides
whether she can. Then every part, in the groups people think in and not in the ones she is deployed in:

| group | parts |
|---|---|
| **hears and answers** | each platform she is on, with its bridge; [whether she works on messages](#connected-is-not-answering); voice, and writing down what was spoken |
| **thinks and remembers** | [whether her model answers](#whether-her-model-answers), and reflection |
| **reaches further** | where people are, what they are doing online, [whether she can read Instagram](#whether-she-can-read-instagram), files, the computer |
| **lets people in** | sign-in |

While something is wrong, the place has a mark in the menu beside every other page, with the same
sentence for whoever cannot see it. While all is well, or nothing is known, it has none.

A part that is switched off is not there. Nobody has to wonder about something she never had. Her
database is not there either: without it there is no answer to show, and the page says that.

## Who sees what

Everyone signed in includes people who came with a whole server and know hardly anyone else on it.
So a part shows them only what is about Nora and about no person.

| part | everyone signed in | whoever may manage |
|---|---|---|
| a platform, work on messages | how it is, and since when | the same, and its days before |
| her model | how it is, and since when | the same, why, and its days before |
| where people are | how it is | the same, why, since when, and its days before |
| whether she can read Instagram | how it is | the same, why, since when, and its days before |
| what people are doing online | nothing: the part is not there | how it is, why, since when, and its days before |

- **Whoever may manage** is a person who holds a [management
  action](../identity/access.md#the-access-model) on anything at all. Each of them sees the same.
- **What people are doing online** is read only while somebody linked an account there, so that a
  fault shows at all says that somebody did, and its beginning says since when.
- **Where people are** can be refused because of what one of them did, and a time beside it would point
  at who. That she cannot see it now is no secret.
- **Of her model alone everyone is told why** nothing is known of it yet or that nobody has chosen one, for both are
  about her and no person. That the provider turned her key or her account away is told to whoever may manage alone.
- **The days before** tell when the host was off and when she could not see.
- **The page says to whoever may manage that others see less.** To anybody else it says nothing of
  a part they are not shown: asked for by name, it is one that does not exist. This page, and not
  the answer, is where that is said.
- **Where Nora cannot tell whether somebody may manage, she shows nothing**, and never the fuller
  page. Somebody who manages nothing but a room of a server whose rooms she has not been able to
  list sees what everyone sees.

## What a part can be

| state | means | is drawn as |
|---|---|---|
| **works** | it was checked and answered as it should | its thread runs whole to her |
| **slow** | it answers, and late or only in part | its thread hangs slack |
| **down** | it was checked and did not do its work | its thread is cut |
| **needs you** | it is down until somebody lets her in again: its account was signed out, or its key turned away | its thread is cut |
| **not checked** | nobody can say, for its last sign of life is too old | a dotted thread |

Where the page is too narrow for the threads to run to her, each part keeps the end of its own, drawn
the same way. On a phone there are none: the parts are [rows that open](control-panel.md#on-a-phone), first what does not
work, each with why, and then the rest. How each stands is said below its name there, where nothing lies over it.

- **It shows what Nora recorded**: every change of state, and in between a sign of life whatever the
  state is, so silence means that nobody recorded. The page asks nothing of a bridge itself, so
  looking at it costs her nothing.
- **It is told from stretches.** Beside the readings stands one line for each stretch in which a
  source said the same without a silence, made with the reading itself. The page reads only those, so
  ninety days cost what changed in them and not how often somebody looked. A proof about what a unit
  could know still rests on the readings.
- **A part is judged by whether its source answered, never by a person's account.** While a source
  answers, whoever links, unlinks, leaves or hides an account changes nothing here, or everybody
  would be told of it. While it fails, one of them can move the state, because a source that nobody
  uses is not asked. Where people are has one exception: a circle that nobody is left in reads as
  failing, so the last one to leave it does show.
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

## One answer everywhere

How she is, is told on this page, on the first page of the [control panel](control-panel.md#pages), beside her connections and in the
menu. Whoever goes from one to the other finds the same.

- **How anything stands is one of six words**, each with its mark: works, slow, needs you, down, off, not checked. What more there is to
  say, such as that it is connecting or that somebody paused it, stands beside the word and never in its place.
- **One fault has one word and one reason**, wherever it is told. Of a part that a
  [connection](../system/connections.md#how-one-stands) tells of as well, both say the same.
- **Whichever knows more is believed.** That an account is slow is known here alone. That it is being tried just now, so that what was
  recorded is of before that, or that its key is missing or paused, is known to the connection, and this page follows it for whoever may
  see her connections.
- **There is one count of what works**: of all parts that whoever asks is told of. No page leaves out those that it tells of elsewhere,
  or it would come to another number.
- **Red is only what somebody has to look at**: what is down, and what needs somebody.
- **What only somebody can mend has the way there beside it**, called by what is done: connect again, give a new key. It is offered to
  whoever may change her accounts, and not where that is done at the host. Whoever has it there is asked to do it; everybody else reads
  that whoever runs Nora has to.
- **To whoever is not told why, it is down.** Nothing is asked of somebody who can do nothing about it.

## Connected is not answering

A platform's part says whether she is connected there. A message that arrived is then taken up and
worked on by herself, and that can stop while every connection is well: people write, she receives it,
and nobody is answered. So whether she works on messages is a part of its own. It is well while
messages are taken up and worked on, and down when that has ended or cannot reach where they wait and
are kept. It is recorded by something that goes on without it, or its end would go unsaid.

It does not say that her model answers, nor that anybody got an answer. While the model fails, every
message fails and this part still reads as working: [her model](#whether-her-model-answers) is a part
of its own. An instance none of whose platforms has a bridge of its own does not have this part.

## Whether her model answers

She is well and connected, takes every message up, and still answers nobody while the model that she
answers people with does not answer her. It is told from what she asks it anyway, and never from a
question asked only to find out: that would cost, and that its address can be reached says nothing of
the model.

- **What counts is a turn that ended without an answer because the model failed.** An answer she did
  not want to give, one that was cut short and a tool that failed are answers of the model. A request
  that was turned down for what is in it says nothing either way, or one person's message could make
  the page say that she is down. A few providers turn a wrong key or an account in arrears away in the same
  form. That counts where a code of theirs names it, and never by their words. So a gateway that begins to turn
  down everything as a faulty request, or a provider that tells the two apart in words alone, goes on reading as working.
- **One failure is not an outage.** She tries again by herself. It is down when a few minutes after the
  first failure no answer has come. It works again at the first answer. When nobody else asks, one
  person's message that failed is enough for everyone to see that she is down.
- **A key that is turned away, or an account without money, is told at once and with that reason**, for trying again does not
  mend it. It goes by the last thing the provider said, and ends with the first answer or with another key, of which nothing is
  known until she asks with it. A provider can forbid a call for more than the key: for one model, for what was written, for the
  country. Where it names one of the first two by a code, that is not taken for the key. Else it is believed only when it
  lasts as long as any other failure and has met a second message too, for one alone may be turned down for its words, however
  often it is tried. Until then she is down without a reason. A call that was sent before the last answer, or with the key
  before this one, says nothing.
- **The last thing known stands while she asks nothing**, so a quiet night is no gap, whichever it
  was. Only after a start nothing is known until she asks for the first time, however long that takes. That
  nothing was asked yet is a reason of its own, recorded from the start on. It is no fault and has no mark: it is said that the next
  message will show whether it answers. It ends with the first call that is answered or fails.
- **While nobody has chosen a model it is down, and for that reason**, from the start on and whether or not anybody
  wrote.
- **While she has no key for the one that was chosen it is down too**, also from the start on, because none was given or it is
  paused. No reason of its own says so here: the connection does. When a paused key goes on, what was last known of it holds
  again.
- **When it began is told in whole minutes**, for at that moment somebody was waiting for an answer.
  It does not say who, or where. Somebody who keeps watching can tell about when a message went
  unanswered and when one was answered again, never whose or where.

## Whether she can read Instagram

She reads the accounts of members who allowed it, and when that fails she learns nothing of what they
post. Told from those reads, the page would move with who posts and who is followed. So about once an
hour she reads her own account in each way she reads theirs, and only that is recorded.

- **It is slow** when one way of reading fails and another works, or Instagram turns that read away;
  and down when none works or her login is out.
- **One bad answer is not an outage.** It is said when the next one, minutes later, is bad too.
- **A pause that a member's read brought is not said**, for it could tell that they posted. The last
  answer stands for up to two hours; after that nobody can say.
- **A start proves nothing.** She says that reading works only once she has read; what was said before
  the start stands until its last sign of life is too old.
- **Members come first.** Her own reads follow those that are due, and count against the same limit.

## How she is

Beside her name, in the menu and on her page, stands how she is as a whole, told from these two
parts and nothing else: that she is awake, that she takes messages and has yet to answer the first since
she started or was given another key, that she cannot answer right now because one of them is down, that nobody can say, or that
she does not answer the page. Where the page sees her at work or
answering, that counts for more than what was last recorded.

## The days before

Whoever may manage finds them; to others the page shows how things are now.

Each part has a strip of the last ninety days, sewn like a seam: a stitch for a day on which it
worked, a loose one for a day on which it was slow or away for more than a few minutes, a cross where
it was cut that long, and a pinprick for a day that nobody measured. A fault that was recorded is shown
however little of that day was measured; that a part worked is claimed only of a day most of which was.
What lies before its first record is not measured, and neither is what came after her last answer.
The page says from when on there is a record. A key above the parts says what each stitch means.
Opened, a part dates both ends of its strip and lists its interruptions: from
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
- **For everyone, and not only for whoever may manage.** Anybody may be waiting for an answer, and
  it is most of the people around her who cannot ask somebody else.
- **One page that shows less, not two.** It has one name and looks the same in the portal and in the control panel. The words, the order and the threads are the same, so what one
  person tells another about it is true of both.
- **Threads that run to her**, because the question is not whether a service is up but whether it
  reaches her. One look shows which one is cut.
