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
[control panel](../web/control-panel.md) or the command line, and no other notices.

## How one stands

| state | means | what mends it |
|---|---|---|
| **not set up** | it has no account or credential | somebody connects it |
| **waiting for you** | a step is open that only a person can do, such as scanning a code | that step, before it lapses |
| **connecting** | it has what it needs and has not answered yet | itself |
| **connected** | the service answered for the account that was meant | |
| **needs you** | the service turned the account away | somebody connects it again |
| **paused** | somebody stopped it, and it keeps its account | somebody goes on with it |

- **Not set up is not a fault.** Its process waits, is healthy and says what is missing. It stops nothing else
  and does not appear on [Status](../web/status.md).
- **What is lost with the network is not lost for good.** A connection that dropped is *connecting*, and
  [liveness](../platform/liveness.md) says how it comes back.
- **Pausing keeps the session or the token. Disconnecting removes it**, and asks first, because making it anew can
  need the phone it came from. Neither touches what Nora remembers, her rooms or anybody's access.
- **One account for each service.** Another account of the same service takes its place only when somebody
  disconnects the first.

## How each is made

| connects by | which |
|---|---|
| **a token or a key** that somebody pastes | Telegram, Discord, providers of models, search and maps |
| **a code** that a phone scans | [WhatsApp](../platform/whatsapp.md), [Signal](../platform/signal.md) |
| **signing in** at the provider | the position provider, model providers that offer it |
| **a browser session** moved over at the host | [Instagram](../platform/instagram.md) |

- **It is tried before it counts.** Nora asks the service whose account it is and shows the answer. A new
  credential stands beside the working one until then, and takes its place only when it worked. One that fails is
  removed, and the old one was never interrupted.
- **What else the service must allow is said**: a permission that is off, or the link that invites her in.
- **A code to scan** is sealed for the browser that asked, as in [linking
  again](../platform/whatsapp.md#linking-again), and is in no log.

## Credentials

A credential goes in and never comes out: no read, page, command, log or export returns it or a part of it. What is
told is that there is one, since when and by whom.

```
page or command line ─► public door ─► seals it at once ─► database, sealed
                        (cannot open it)                        │
service ◄── the process that uses it ◄── main process opens it ◄┘◄── master key
```

- **Each has a key of its own**, and the **master key** locks those keys, so changing the master key enters no
  credential anew. The parts are a maintained library's; Nora invents no cryptography.
- **A sealed value is bound to its place**: to the service, the name and the version it was given for. Moved
  elsewhere it does not open.
- **The door seals and cannot open.** It holds only the public half of a key, and its database user may add
  a credential and not read one.
- **The main process alone opens one**, for the process that uses it and for no other. A bridge is handed
  its own platform's over the private network, keeps it in memory and asks again when it starts.
- **A platform's session is the bridge's.** What Signal, WhatsApp and Instagram leave behind after
  linking is a living store the platform keeps changing. It stays [with its
  bridge](../platform/README.md#trust-boundary) and is never copied into the database.
- **The master key is outside the database**: a file only the main process reads, or a key service where the
  host has one. It is made at install and [backed up apart](README.md#stores). A copy of the database alone opens
  nothing. Losing the key means giving the credentials again, and nothing else is lost.
- **Giving, replacing, removing, refusing and opening are each recorded**: which, who or which process,
  when and how it ended. The record can be added to and not changed by any of her own database users.
- **Who may** is [manage credentials](../identity/access.md#the-access-model) on the instance, with [fresh
  proof](../web/sign-in.md#fresh-proof) by a passkey or a second factor. It is apart from managing settings, so
  whoever chooses a model cannot replace a bot.
- **On the command line it is read from standard input**, never from an argument, which others on the host
  could see. Any password manager can feed it, and Nora knows none.

What this does not hold off is somebody who has the whole host or the main process, which has to use the values,
or who has taken over the door at the moment one is typed. The first is an [accepted
risk](../security/README.md#accepted-risk).

## Set-up from nothing

A new instance has a database, a sign-in, a door and nobody in it. From there one person reaches the first
answer without a shell.

1. **The install** makes the inside secrets and the master key, starts every process and prints the **set-up link**.
2. **The first person** opens it, says what they are called and makes a passkey. That registers them and gives them
   every management action on the instance, and the right to private messages once there is a group.
3. **A model.** They give a provider's key and it is tried.
4. **A group.** They name the first unit, which is the [primary](../identity/resources.md#topology). From
   here Nora answers them in the web app.
5. **A chat account**, if they want one, and the rooms it is in.

- **The link works once, for a short time, and only while nobody holds a management action.** The host prints
  another, which ends the one before. It is a secret of whoever installed her: whoever opens it first looks after her.
- **Each step can wait.** What is still missing is said on the page with what it keeps from working. Without a model
  she says in the web app that she cannot answer yet.
- **The command line does the same steps**, each the same operation. At the host it uses the operator's credential;
  the first person is then registered with a set-up link as here, because a passkey is made in a browser.
- **Nothing is allowed before.** Until a statement allows it nobody is answered, wherever she is added.

## Why this shape

- **In the database and not in files**, because whoever looks after a Nora has a browser and often no shell, and
  because one sealed record can say who changed it.
- **No vault of its own.** On one host a vault is another server whose key lies beside it. Everything goes through one
  small interface, so a key service or a vault can stand behind it where there is one.
- **Processes that wait, not processes that are started.** A page that could start containers would hand the host to
  whoever takes over the page.
