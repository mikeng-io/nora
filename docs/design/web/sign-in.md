---
class: design
subject: "sign-in to the portal: the ways in, the session, fresh proof and what an outage does"
owns:
  - sign-in: "proving to the portal which registered person this is"
  - sign-in step: "a request on the public door that takes part in proving who somebody is, or in the sign-in of a client or an app, and does nothing else: made before anyone knows who is asking, except the steps that need the browser's session"
  - sign-in code: "a one-time code Nora delivers to a person's own chat account, which signs in that person and nobody else"
  - signed note: "what Discord signs on each request it passes to an app it shows: which account sent it, to which application, and until when"
  - fresh proof: "a proof of control made moments ago, required before an act that a borrowed device must not perform"
  - strong proof: "a passkey or a second factor: what a person proves themselves with that no chat account receives"
  - proof ceremony: "one challenge a person's device answers once, to sign in, or to become a new strong proof"
area: web
links:
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/linking.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
---

# Sign-in

Ory Kratos holds a person's credentials and session, under the id of their
[identity record](../identity/identity.md#where-each-fact-is-held), and no other fact about them. The portal has no login of its own. Nora herself checks two proofs
of its visitors, a [sign-in code](#a-sign-in-code) and [Telegram's word](#telegram); Kratos still opens the session.
Ory Hydra, the [issuer](../api/callers.md#client-sign-in), holds the client sign-ins and tells the
[apps](../api/callers.md#apps) who somebody is. It asks Nora, who answers from the session.

## Only people Nora already knows

Nobody registers, but for the first person of a new instance. An identity exists because it was admitted, and sign-in proves that a visitor is one. A
provider account that no identity holds is refused, with the same answer whoever it belongs to.

| way in | proves control of |
|---|---|
| **Discord** or **Telegram** | that account, [at its own sign-in](#at-a-platforms-own-sign-in) |
| **a sign-in code** | a chat account Nora can write to privately, such as Signal or WhatsApp; she delivers the code there herself |
| **a passkey** | a device the person added after signing in another way, or with the [set-up link](../system/connections.md#set-up-from-nothing) |

- Nora provides Kratos with the accounts her [binding store](../identity/identity.md#where-each-fact-is-held)
  holds. A binding that ends takes its way in with it, and ends the sessions it
  opened.
- Nora records which account each session was opened with, where [that can be
  told](#at-a-platforms-own-sign-in). Where an act needs proof of one exact account, as
  [linking](../identity/linking.md) does, a session opened another way is not that proof. The one
  exception is an [administrator's own side of a link](../identity/linking.md#carrying-a-code).

## At a platform's own sign-in

The browser goes to the platform's page and comes back to the portal. At Discord Kratos is Nora's client and
asks which account it was; at [Telegram](#telegram) the door is. The browser never talks to Kratos: the door
hands it what the browser brought back.

- **It comes back to the portal's own origin only.** Where Kratos would have it sent anywhere
  else, the way in is unavailable.
- **An answer counts once, in the browser that asked.** That browser keeps the one ceremony the
  answer fits, signed by the door, so another person's answer slipped into it opens nothing. The
  proof key ties the platform's code to that ceremony, so a code taken from somebody else opens
  nothing either; where a platform is asked without one, the way in is unavailable.
- **At Discord Kratos matches the account; Nora decides.** She keeps the session only if her binding store
  still gives every account it could have been to that person, unchanged since the sign-in.
- **There Kratos names the platform, not the account.** For a person with several accounts,
  Nora cannot tell which one it was, so she records none and the session proves no exact one.
- **The way back leaves nothing.** What fits the answer stays in the one tab that went, and is taken out
  once, by the next page that the tab loads. The app reads the answer out of the address before it draws or
  asks for anything, and lets no address go with a request until then. It keeps the answer nowhere, and
  the app's worker never touches that page. Whoever did not go on, came
  back to a tab that began nothing, or loads the page again is told so and finds the ways in again.
- An unknown account, somebody suspended and an old, used or foreign answer are refused in the
  same words. A platform or a Kratos that does not answer is unavailable.
- **It is a first way in, as a sign-in code is.** Signing in with it again is [fresh proof](#fresh-proof)
  for a person without a second factor or a passkey, and never for one who has either.
- A sign-in that is refused or cut off leaves no session anybody holds.

A platform can be a way in only if its sign-in names an account by its
[permanent identifier](../identity/identity.md#identifiers).

### Telegram

Telegram's sign-in names an account by another number and gives the permanent one beside it, which
Kratos does not read. So the door is Telegram's client itself: it asks Telegram whose answer it was,
finds the person in her binding store, and has Kratos open the session, as after a right code.

- **Telegram's word is a signed token, and all of it is checked**: that Telegram signed it, for this
  client, not too long ago, and for the very request this browser made.
- **Without the permanent number nobody signs in.** A name or the other number never stands in for it.
- **The session records the exact account** and is proof of it, for [linking](../identity/linking.md) too.
- **Nothing is kept between leaving and coming back.** Any copy of the door can finish, for ten minutes,
  what another began. Which answers were used is recorded.
- Telegram away, or its keys, is unavailable. Her [bridge](../platform/telegram.md) there plays no part.

## A sign-in code

The door records that a code was asked for. The Nora that holds the account makes the code
and sends it, so the code exists nowhere but in that send; a request nobody sends in time
lapses. Nora checks the code, and only then has Kratos open a session for that person.

- A request answers the same, at the same pace, whether or not the account is known, so
  the roster cannot be probed. The answer never waits for the sending.
- **A platform is a way in only while it works.** The door offers a code on the platforms whose
  newest [recorded reading](status.md#what-a-part-can-be) is good and not too old, which it reads
  from the record both processes share, and it takes a request for no other. A platform that is
  down, slow or not to be checked is none, and neither is any of them when the record cannot be
  read. That is decided before the account is looked at, so it says nothing of whether it is known.
- **It is sent only through the account Nora has on that platform**, which nobody can
  [change from the web](../system/connections.md#how-one-stands).
- A code is short-lived, used once, limited in attempts and sent only to an account
  already bound, at its [permanent identifier](../identity/identity.md#identifiers). Sending one is a deterministic notification, and it never appears in a
  transcript a pass reads.
- The account is checked again when the code comes back. A binding or a person that changed
  meanwhile opens nothing.
- Every wrong, old, used or invented code is refused in the same words. A check that could
  not be made is unavailable.

Nora does this and not Kratos because Kratos tells an account it knows from one it does not,
and writes only to a phone number, which not every chat account has.

## Passkeys and the second factor

Kratos holds a person's **strong proofs** and checks what their device answers. The browser
never talks to Kratos: Nora hands it the ceremony and hands Kratos the answer.

- **A passkey signs in alone; a second factor never does.** The second factor is the code an
  authenticator app shows, and serves as [fresh proof](#fresh-proof) only.
- **A ceremony to sign in names nobody.** It is the same for everybody, and an unknown
  passkey, a wrong answer, one already used, one given at another site and one of somebody
  suspended are refused in the same words.
- **The device checks its owner**, by a face, a finger or a PIN. A passkey that answers to a
  touch alone is refused, because that proves only that somebody is there.
- **An answer counts at the portal's own origin only**, and once. Kratos checks both, against
  the one origin it is configured with.
- **Only the person it was opened for can finish a ceremony that adds a proof.** Kratos
  changes a credential only within a session of its holder. The door never passes the
  browser's session on, so Nora opens one for that change and ends it with it.
- **Proving again renews the session in use** and opens no other. Kratos, or Nora for a code,
  checks what was shown, and Nora records the time beside that one session: another browser of
  the same person has proved nothing.
- **A proof belongs to the account whose session added it**, and what a passkey let in belongs to that
  passkey's account. When the account ends, the proofs added through it go with the sessions it opened, so
  that whoever held the phone keeps no way in. Of somebody who holds a management action the [last one
  stays](#fresh-proof), and the answer names it, so that they add another and remove it.
- **Removing a proof ends the person's other sessions**, because it may have opened them.
- **A proof of an identity that was linked into another counts for nothing**: it opens
  nothing, is not shown, and does not stand in the way of a code.
- **A second factor's codes count once, and tries end.** Six digits can be guessed, so after
  a few wrong ones none is checked for a while, and the right one is refused like a wrong one.
  The code that set the app up has counted. One Kratos could not check has not.
- A person sees their own proofs: what kind, their own word for it, or what holds it where they
  gave none, when it was added, and whether it can be removed. Nobody else reads them. Kratos
  keeps the word beside the proof, and it goes when the proof does.

## What people can reach of it

A visitor who is not signed in reaches the **sign-in steps** on the
[public door](../api/callers.md#two-doors-one-api), and nothing else there. A step proves who
someone is, or opens a session or a [client sign-in](../api/callers.md#client-sign-in), or signs
somebody in to an app [inside Discord](#inside-discord). It reads nothing out but which ways in
this instance offers, the same for everybody and never whether somebody has set one up.

The steps are only those in use: signing in, proving again, the OAuth requests a client signs in with, the
issuer's hand-offs to Nora, the one that an app's server calls, and, while nobody looks after her, the set-up link's. Three need the browser's session and
answer for its person only: proving again, the opening of a ceremony that adds a proof, and the hand-offs.
Adding and removing a proof are `management` operations, with [fresh proof](#fresh-proof). Signing out,
and ending a session or a client sign-in from You, is not a step: it is the `management` operation [end a
session](../api/contracts.md#who-owns-what) (see [fresh proof](#fresh-proof)). Everything else Kratos
offers a person, including registering, editing the record and attaching a provider account, is closed.
Attaching an account is a [link](../identity/linking.md), which needs both holders; a settings page that
could do it alone would go around that consent.

## Handing somebody on

The issuer sends the browser to a page of the portal to ask who is signed in, and to another to
ask for consent. For an [app](../api/callers.md#apps) both go on by themselves: each hands Nora
what the issuer gave it, and then leaves for where she says.

- **Whoever is not signed in signs in first**, by any way in, and [comes back](#the-way-back) to the same
  question.
- **The answer is for the browser that was asked.** The issuer ties a question to the browser it sent,
  so an answer given in another one, by somebody who was lured to the page, signs nobody in.
- **One person from end to end.** Where somebody else is signed in by the time consent is asked for, it
  is refused, and they begin again as themselves.
- **They lead only on to the issuer**, on the portal's origin or at
  [its own address](../api/callers.md#the-issuers-address). Nora checks that before she answers, so the
  page follows her answer and nothing its address says. From there the issuer sends the browser back to
  the app, at the one address the instance names.
- **What is refused or cannot be asked says so in words.** So does a request the issuer itself could send
  back to nobody. Neither page repeats anything its address says, for anybody can write that.

## Inside Discord

An [app](../api/callers.md#apps) that Discord shows stands in a frame, where no page of the portal can
open. There Discord signs, on every request it passes to the app, which account sent it: a **signed
note**. The app's own server hands Nora that note with the request it would have sent the browser away
with, and is given the code the browser would have come back with.

- **Nora checks the note herself**, by the key of the one Discord application that the instance names
  for this app. The app's word for who is there counts for nothing. No two apps have the same Discord
  application, because a note to one would sign people in to the other.
- **A note is as good as a key to that app while it is taken**, so it is taken for no longer than the app
  lets somebody stay, nor past the end Discord gives it. It is a key to nothing else: it opens no
  [session](#the-session) and no client sign-in, and is no [fresh proof](#fresh-proof).
- **Nora decides who it is as at [Discord's own sign-in](#at-a-platforms-own-sign-in)**: the person her
  binding store gives that account to, active, and still the same when consent is asked for.
- **The issuer is asked as by a browser.** Nora makes the app's request at its public side, answers its
  two questions by the rules for [handing somebody on](#handing-somebody-on), and is led nowhere but to the issuer,
  those two pages and the app's one address. So the number, the name and the token are the same
  whichever way somebody comes in, and the code counts once, for whoever holds the app's proof key.
- **It answers a server, never a page.** A request that says which site it comes from, as a browser's
  does, is refused.
- Whatever does not fit is refused in the same words. What cannot be read, and an issuer that does not
  answer or leads elsewhere, is unavailable.

## The way back

Whoever has to sign in first goes on to the page they came for, with what its address asked of it.
The sign-in page's own address carries that way, so it holds ids and never a name, and only
a page of this portal is followed from it. The sign-in page takes the place of the page that could
not open, and is itself replaced once somebody is in, so Back leads to neither.
Whoever comes after somebody who left on purpose begins at the first page. A session that ended by
itself while a page was open says so on every open page of the device, and leads each back to where it was.

The page offers the ways that this instance names and the browser can do. Where that is a code alone,
it begins with it. When the ways cannot be read it says so, and offers none.

Where codes are sent here but no platform works, and nothing else is offered, the page says that,
apart from an instance that has no way in, and asks again by itself until one works.

While somebody looks for a code in their chat, the tab keeps which one was asked for, never the
account. It goes once it is used, and stays good when the platform that brought it stops. Beside it
the page says, to everybody alike, what to check when no code comes.

A number is given as its country and the number as people write it there, and one that its country cannot
have is refused by the page, before anything is sent. The device remembers the country, never the number.

## The session

- It is checked on every request, and so is Nora's record of the identity. Suspending someone,
  or ending a session from You, takes effect on the next request.
- **One browser holds one session.** Signing in ends the one it held until then, whoever that belonged to,
  and the device that was told of Nora's messages goes with it. Other browsers keep theirs. Where the old
  one cannot be ended, the new sign-in stands and it is tried again for about an hour, while the
  door stays up.
- It belongs to the browser and is never readable by the page. Another client of Nora's API, such as the
  [command line](../api/clients.md#the-command-line), holds a [client
  sign-in](../api/callers.md#client-sign-in) instead, approved in the browser and ended from You. An
  [app](../api/callers.md#apps) keeps a session of its own, which Nora neither sees nor ends.
- A session says who a person is. It grants nothing: what they may see or do is
  asked of [access](../identity/access.md) each time.

## Fresh proof

Some acts must not be possible on a phone left on a table. Every management operation a person makes needs
fresh proof, except ending their own session or client sign-in, turning their own
[recognition](../media/recognition.md#boundaries) or [social
reading](../identity/identity.md#social-consent) off, choosing how they are drawn, and removing a
[notified device](chat.md#notifications) or storing the new address its own browser was given. Approving a
client sign-in, forgetting, unlinking, and adding or removing a strong proof also need it. A management
operation asked for in a chat is proved by its own message instead, and is limited to [what a chat may
change](../identity/administration.md#what-it-may-change). Fresh proof belongs to a browser session alone: a [client sign-in](../api/callers.md#client-sign-in)
(command line or MCP) cannot satisfy it and is always refused, and for an MCP client the refusal
names none of the proofs the person holds. Fresh proof is a proof made moments ago. A person who
has set up a second factor or a passkey proves themselves again with it; for one who has not, a
[sign-in code](#a-sign-in-code) does. A missing or old proof on a browser session asks for one
and names every step that would do for this person at this door; it is never waived because the
check could not be made. What was asked is not recorded until then, so the same request is sent
again after the proof. Whoever wants to change somebody's access and has neither a passkey nor a
second factor is told so before any proof is asked for.

The page asks over what the person was doing, offers each step that was named and no other, and then
goes on by itself. Proving it again opens no session, so the page stays theirs. What goes on names the
person it is for: where somebody else is signed in on that browser by then, it is refused and the page is
nobody's. A browser's own passkey window that is closed changes nothing, and is no fault. Where the step is
a sign-in, a platform's own does as well, and only that leaves the page: the person comes back to it, and
nothing goes on until they ask for it again.

**An administrator's proof is never a code sent to a chat account**, because whoever holds
the phone receives it.

- An identity is given a [management action](../identity/access.md#the-access-model) only
  once it has a passkey or a second factor, and it keeps at least one while it holds any.
  Whoever gives the first one confirms with the person which of them are theirs; any
  other is removed before anything is given, because it may have been added from a borrowed
  phone, and every sign-in of the person ends. They are shown only what each is and when it
  was added, which the person sees as well. Somebody who manages already is not asked again.
- Removing the last one is refused while any management action is allowed to them, even one
  denied elsewhere, and when that cannot be read.
- From then on its fresh proof is one of those, and so is the proof for adding another.
- The first administrator's is made with the set-up link, and a replacement when every one is lost with [the
  operator at the host](host-proofs.md). Without one, every act that needs fresh proof is refused, adding a proof too, and the
  refusal says that it is set up at the host. So it is for whoever manages and has one only from an
  identity that was linked into theirs. When what somebody may do cannot be read, the act is unavailable.

Ending one's own session or client sign-in, signing out included, needs none: it only takes
access away, so a borrowed device gains nothing by it. Turning recognition or social reading
off is the same: it only takes something from Nora, and turning it on again needs the proof. How
somebody is drawn takes nothing and gives nothing, and their next choice undoes it.

## When it is down

An identity service that cannot answer is **unavailable**, not signed out. The portal says it cannot check
who you are and keeps what you typed. It never falls back to an older answer or another list of people.
