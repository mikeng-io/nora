---
class: design
subject: "what an instance is connected to outside: its accounts and providers, how their credentials are kept, and how a new instance is set up"
owns:
  - connection: "one outside service an instance uses under one account: a chat platform, or a provider of models, search, maps or positions"
  - credential: "what an outside service knows Nora by, such as a bot's token or a provider's key; given to her and never shown again"
  - master key: "the one key, kept outside the database, that opens the key of each credential"
  - set-up link: "a link the host prints, with which the first person signs in to an instance nobody looks after yet"
area: system
links:
  - {to: docs/design/system/settings.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
---

# Connections

A **connection** is one outside service that an instance uses under one account. Without any, Nora runs and is
connected to nothing. Each is made, paused and ended while she runs, from the
[control panel](../web/control-panel.md) or the operator's command line at the host, and no other notices.

## How one stands

| state | means | what mends it |
|---|---|---|
| **not set up** | it has no account or credential | somebody connects it |
| **waiting for you** | a step is open that only a person can do, such as scanning a code | that step, before it lapses |
| **connecting** | it is being tried, or has not answered yet in the minutes after a start or a change | itself |
| **connected** | the service answered for the account that was meant | |
| **down** | it has what it needs and does not answer | itself, or what its reason names |
| **needs you** | the service turned the account away | somebody connects it again |
| **paused** | somebody stopped it, and it keeps its account | somebody goes on with it |
| **unwatched** | it is set up at the host, and nothing asks the service how it is | nothing has to |
| **unknown** | a part of Health watches it and can't tell right now | itself, or what Health says of that part |

- **Not set up is not a fault.** Its process waits, is healthy and says what is missing. It stops nothing else
  and does not appear on [Health](../web/status.md).
- **What is lost with the network is not lost for good.** [Liveness](../platform/liveness.md) says how a connection that
  dropped comes back. While [Health](../web/status.md#what-a-part-can-be) has it down its row says that, with the same reason,
  for [one thing is not told in two ways](../web/status.md#one-answer-everywhere).
- **What nothing watches is no fault and no claim.** A key in the host's file for maps, search or a second provider of models
  was tried by nobody here, and nobody asks only to find out. So it is not said to work, and nobody is needed for it.
- **It names the part of Health that tells of it.** Whether her model answers is told of the provider that answers people. That no
  model is chosen yet is said of her, and not of a provider whose key works. That a provider turned her key away, or has no
  money left for it, is found out by her own calls after it was given, and the connection then **needs you**. What was said of one
  key ends when another is given: it is connecting again, though nobody has written yet.
- **Pausing keeps the session or the token. Disconnecting removes it**, and asks first, because making it anew can
  need the phone it came from. Neither touches what Nora remembers, her rooms or anybody's access.
- **One account for each service, and a chat platform's stays the one it was.** People's [sign-in
  codes](../web/sign-in.md#a-sign-in-code) and private messages go out through it, so whoever holds that account can read them. Nora keeps which
  one it was, also after it was disconnected, and brings back only that one. Another takes its place at the host alone.
- **The first account on a chat platform is connected by somebody who holds every management action** on the instance, because
  they choose whose phone or bot that is. Whoever may manage credentials can bring it back, renew its token and pause it.
- **Everybody who may manage credentials is told of a change**, by the main process and on their chat account where they
  have one.
- **Which account a platform has is written by the main process alone**, from what the platform itself answered. The door can
  ask for a change and record none.

## How each is made

| connects by | which |
|---|---|
| **a token or a key** that somebody pastes | Telegram, Discord, [Threads](../social/threads.md), providers of models, search and maps |
| **a code** that a phone scans | [WhatsApp](../platform/whatsapp.md), [Signal](../platform/signal.md) |
| **signing in** at the provider | the position provider, the [file providers](../computer/external-files.md), model providers that offer it |
| **her own site account**, signed in at the host | [Instagram](../platform/instagram.md), whose bridge asks the accounts sandbox for the session |

- **It is tried before it counts.** Nora asks the service whose account it is and shows the answer. A new
  credential stands beside the working one until then, and takes its place only when it worked. One that fails is
  removed, and the old one was never interrupted. A scanned code counts on the scan: having the phone at hand is [what says
  that it is meant](../platform/whatsapp.md#the-first-account).
- **What was tried is told whole to who asked for it alone.** Of another's, whoever may go on with it or leave it is told how it
  stands while it is tried, and whose account it is only while it waits for a yes that they may give. To everybody else who
  may manage credentials something is being tried, and once it ended it reads as nothing found.
- **What else the service must allow is said**: a permission that is off, or the link that invites her in.
- **A code to scan** is sealed for the browser that asked, as in [linking
  again](../platform/whatsapp.md#linking-again), and is in no log.

## Credentials

A credential goes in and never comes out: no read, page, command, log or export returns it or a part of it. The one
exception is the process that uses it, which is handed its own. What is told is that there is one, since when and by whom.

```
page ──────────────────────► public door (cannot open) ─┐
                                                        ├─► seals at once ─► database, sealed
operator CLI (at the host) ─► private door ─────────────┘                       │
service ◄── the process that uses it ◄──────────────────── main process opens ◄─┘◄── master key
```

- **Each has a key of its own**, and the **master key** locks those keys, so changing the master key enters no
  credential anew. The parts are a maintained library's; Nora invents no cryptography.
- **A sealed value is bound to its place**: to the instance, the service, the name and the version it was given for. Moved
  elsewhere it does not open. Each instance has a master key of its own.
- **The public door seals and cannot open.** It holds only the public half of a key, and it has a database user of its own that may add
  a credential and not read one. The private-door path seals a submitted credential before anything is stored, logged or traced. The main process and each bridge have theirs.
- **The main process alone opens one**, for the process that uses it and for no other. That process, such as a bridge, the
  position collector or the [call host](../voice/live-call.md#parts), asks for its own on the private door when it starts and now and then while it waits, and is told when it
  changed or was paused. It keeps it in memory alone.
- **So a process that starts while the main process is away waits for it.** What its platform holds back meanwhile
  arrives later, and the rest is a [gap](../platform/liveness.md#gaps-and-visibility). One that was already running goes on.
- **A platform's session is the bridge's.** What Signal, WhatsApp and Instagram leave behind after
  linking is a living store the platform keeps changing. It stays [with its
  bridge](../platform/README.md#trust-boundary) and is never copied into the database.
- **The master key is outside the database**: a file only the main process reads, or a key service where the
  host has one. It is made at install and [backed up apart](README.md#stores). A copy of the database alone opens
  nothing. Losing the key means giving the credentials again, and nothing else is lost.
- **Giving, replacing, removing, refusing and opening are each recorded**: which, who or which process,
  when and how it ended. The record belongs to a database user that no running process
  uses, and the others can add to it and change nothing.
- **Who may** is [manage credentials](../identity/access.md#the-access-model) on the instance, with [fresh
  proof](../web/sign-in.md#fresh-proof) by a passkey or a second factor, or the operator at the host on
  the private door, recorded as the actor. It is apart from managing settings, so
  whoever chooses a model cannot replace a bot.
- **On the command line it is read from standard input**, never from an argument, which others on the host
  could see. Any password manager can feed it, and Nora knows none.

What this does not hold off:

- **Somebody who has the whole host or the main process**, which has to use the values. That is an [accepted
  risk](../security/README.md#accepted-risk).
- **Somebody who has taken over the door.** It is what says who is asking and it reaches the identity services, so they
  can act as any person, change who may do what and read what is typed while they are there. They can put a provider's key of
  their own in place of hers, and what Nora then asks that provider is in their account. The notice of it may then reach the wrong
  people. They cannot read a credential given before, nor change whose chat account she has.

## Set-up from nothing

A new instance has a database, a sign-in, a door and nobody in it. From there one person reaches the first
answer without a shell.

1. **The install** makes the inside secrets and the master key, starts every process and prints the **set-up link**.
2. **The first person** opens it, says what they are called and makes a passkey. That registers them and gives them
   every management action on the instance. Where the primary unit is there already, because the install or a file made
   it, they also get what step 4 would give them in it. Otherwise nothing else yet.
3. **A model.** They give the key of a provider in the [catalogue](settings.md#the-models-she-uses), it is tried, and they
   choose what she thinks with.
4. **A group.** They name the first unit, which is the [primary](../identity/resources.md#topology). The same
   operation allows them private messages and to talk and look in that group, and from here Nora answers them in the web app.
5. **A chat account** for Nora, if they want one.
6. **Their own chat account**, [claimed](../identity/linking.md#the-first-account) by writing to her in private and typing the code she answers
   with. From then on she knows them there. No sign-in at the platform and no file at the host is needed.
7. **A room.** They add her to it and [register it from inside](../identity/administration.md#registering-a-room), so nobody has to
   find the id of a group. Where people can write only to somebody they share a server with, as on Discord, she is
   added to the server before step 6.

- **The link works once, for a short time, and only while nobody holds *delegate* on the instance.** The host prints
  another, which ends the one before. It is a secret of whoever installed her: whoever uses it first looks after her.
- **It is used up in the one step that gives the actions**, after the passkey is made, never by opening it. Of two people
  at once one succeeds, and the other changed nothing.
- **Its secret is long and random and stays in the browser's part of the address**, which no server or proxy is sent. Nora keeps only
  its digest and takes few tries.
- **That nobody looks after her is read from her own record**, never guessed. Where that cannot be read, or somebody ever held it,
  the link opens nothing, and the operator at the host [names an administrator](../identity/access.md#one-record-one-answer).
- **The address is there before the link.** A passkey needs `https`, or the machine itself, so the install asks for the
  address and says when nothing answers at it.
- **Each step can wait.** What is still missing is said on the page with what it keeps from working. Without a model
  she says in the web app that she cannot answer yet.
- **A second model checks what she learns**, and never [the one she reflects with](settings.md#the-models-she-uses). It is
  chosen as the first is, and counts from her next start. It stands among the steps until it has answered a check, for
  until then nothing that has to be checked is kept.
- **At the host, the operator's command line does the same steps** on the private door, each the same operation;
  the first person is then registered with a set-up link as here, because a passkey is made in a browser.
- **Nothing is allowed before.** Until a statement allows it nobody is answered, wherever she is added.

## Why this shape

- **In the database and not in files**, because whoever looks after a Nora has a browser and often no shell, and
  because one sealed record can say who changed it.
- **No vault of its own.** On one host a vault is another server whose key lies beside it. Everything goes through one
  small interface, so a key service or a vault can stand behind it where there is one.
- **Processes that wait, not processes that are started.** A page that could start containers would hand the host to
  whoever takes over the page.
