---
class: design
subject: where each fact about how an instance is set up is held, and how a setting is declared and changed
owns:
  - host fact: "what a process must know before it can reach its database, held in a file at the host"
  - inside secret: "a secret only Nora's own processes use with each other, made by the install and typed by nobody"
  - sign-in secret: "what Discord or Telegram knows Nora's sign-in page by, and the sign-ins of her own site accounts, held in a file at the host"
  - setting: "one declared choice of how an instance behaves, held in its database and changed while it runs"
area: system
links:
  - {to: docs/design/system/connections.md, rel: uses}
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/api/conventions.md, rel: uses}
---

# Settings

How an instance is set up is many facts of a few kinds. Each kind has one home, so nobody has to
guess which of two places wins.

| kind | is | held in | changed by |
|---|---|---|---|
| **host fact** | addresses, ports, the database, the sign-in's origin, where telemetry goes, the outbound rules, the [services](../api/callers.md#her-services) and [apps](../api/callers.md#apps) she answers | a file at the host | the operator, with a restart |
| **inside secret** | what her processes prove themselves to each other with | a file at the host | the install, which makes it |
| **sign-in secret** | what Discord and Telegram know her sign-in page by, and the sign-ins of her [own site accounts](../social/accounts.md) | a file at the host | the operator, with a restart |
| **[credential](connections.md#credentials)** | what an outside service knows her by | her database, sealed | whoever may manage credentials |
| **setting** | which model does which job, how much it may think, limits, tools, features, when she speaks unasked, how long something is kept | her database | whoever may manage settings |
| **[resource](../identity/resources.md)** | her groups, servers and rooms, with the settings of each | the resource registry, in her database | whoever may manage rooms |
| **[identity](../identity/identity.md) and [access](../identity/access.md)** | who people are and what they may do | where each says | as each says |

The code, her law and her practice are the release's, and her character is a file at the host
([doctrine](../agent/doctrine.md)). None of them is a setting.

**Why some outside secrets stay at the host.** A sign-in secret is used by the identity services and the public door. The
first read theirs from files, and the door [can open nothing sealed](connections.md#credentials). An instance works without:
people come in by a passkey or a sign-in code, and the first person [claims their account](../identity/linking.md#the-first-account)
in the chat. Her site accounts belong to a sandbox the operator runs and looks at.

## A setting

- **It is declared once, in code**: its name, what it is, its type and bounds, its default, whether a
  change takes effect at once or at the next start, and which area owns it. The check, the API's
  answer and the form on the page all come from that declaration, so a new setting needs no new page.
- **It has one value of one type**: a text, a number or a yes or no. What would be a list is several rows of
  the thing it lists.
- **Not set means the default.** Whoever reads a setting is told which of the two it is. Setting it back removes
  the value, so a later default is taken up.
- **A value the declaration does not allow is refused before it is stored.** One that a new release no longer
  allows is reported and the default holds, unless the setting guards something: then what it guards stays shut.
- **Where the store cannot be read, the last read holds** in a running process, and is said to be old. A
  process that has read none does not begin that work.
- **It names no credential and no address of a stranger's choosing.** A model provider is chosen from the
  [catalogue](#the-models-she-uses) or from those the host's file adds. One's own address is a host fact, because
  whoever borrows a session could otherwise send every conversation to a server of theirs. The outbound rules stay
  at the host for the same reason.

## The models she uses

The **provider catalogue** (`nora/config/provider_catalog.py`) is the model providers a release knows by itself, each
at its fixed address. A new instance chooses from it with nothing about models in the host's file. The file can say
what else is sent to one, or add a provider of its own, and what it says of an address holds. A provider whose key the file already sends to another address is not offered, so
nobody who may choose a provider can have a key of the host's own server sent to it.

| job | without a model of its own |
|---|---|
| **main model**: answers people | she answers nobody |
| **second model**: checks what she learns | the judge does it |
| **judge**: checks it where there is no second model | the one the host's file names |
| **reflection** | the main model |
| **pictures**, and sound and video where she takes those | the model of each |

- **A job's provider and model are two settings, and count together.** One is set after the other, so a job stays where
  it is while it has another provider than the main model's and no model there.
- **A provider that no job uses is no part of the configuration.** It can be given a key, and none is asked for it.
- **She never checks what she learns with the model she reflects with.** A change that would make them one is refused. To
  a new choice two names are one model where only the maker's prefix differs. A start compares whole names, so a host
  that runs goes on with what it has.

## A change

- **It is an [operation](../api/conventions.md#operations)** of the [one management
  boundary](../identity/access.md#one-management-boundary), with fresh proof on the page or by the
  operator on the private door.
- **The running Nora carries it out**, for only her process has what a check needs: a change after which the next
  start would lack a credential is refused. The [public door](../api/callers.md#two-doors-one-api) holds none, so it
  records who asks for what, and she asks again whether they may. What she does not take within a moment is never
  carried out, so no change comes as a surprise later.
- **It names the value it saw**, so two people do not undo each other unknowingly.
- **What changed, from what to what, when and by whom is kept**, in the [audit log](../obs/audit-log.md). Undoing it is another change.
- **The first model counts at once.** A new instance starts without one, and everything that asks a model fails as if the
  provider were away. As soon as a provider and a model are set, which may be done one after the other, she starts again
  by herself. One who has a model is never left without: that change is refused, and so is a start that finds none
  where an earlier one had it.
- **What needs a start says so**, and what runs and what is set are shown apart until then. Where another
  process goes by a setting too, nobody can say what runs there, so it is told which one does and never that
  a change is applied.
- **Following where people are stops with the change**, not with a start: the collector asks before each look
  and before it keeps what it saw, and what it cannot ask keeps it shut. Switching it on takes a start.
- **No setting shortens the record of changes.** What was changed, who gave access and what happened to a
  credential are kept for 13 months, as all of the audit log. Who set what holds now is kept with it.
- **A chat never changes one** ([what a chat may change](../identity/administration.md#what-it-may-change)).

## Files and back

All settings and resources can be written out as one file, and read in again at the host or by whoever may
manage each. A file read in is checked whole and applied whole, or not at all. It is
as if whoever reads it in had made each change by hand, with their own actions and one fresh proof. It changes what it
names and removes nothing. It holds no credential and says which are missing. It is a copy, for a backup, for a second instance that begins like the first and for people who
like files; nothing reads it by itself.

## Why this shape

- **Few facts at the host.** Whatever stands in a file there can be changed only by somebody with a shell, and
  those who look after a Nora often have none.
- **No setting in both places.** A file that overrides the page, or a page that overrides the file, leaves
  somebody changing the one that does not count. What becomes a setting while hosts have it in their file goes on
  from there, is said to be the host's, and is a setting once it was brought in: an update stops nobody.
- **Types and not a document.** One stored document of settings cannot be checked, compared or attributed
  a value at a time.
