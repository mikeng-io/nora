---
class: design
subject: "the control panel, the area of the portal from which an instance is set up, connected, tuned and looked over"
owns:
  - control panel: "the full-width area of the portal for whoever holds a management action, with every page that administers one instance"
  - feature: "a part of everybody's web app that is off until whoever may manage settings switches it on"
area: web
links:
  - {to: docs/design/system/README.md, rel: uses}
  - {to: docs/design/system/settings.md, rel: uses}
  - {to: docs/design/system/connections.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/web/manage.md, rel: uses}
  - {to: docs/design/web/status.md, rel: uses}
  - {to: docs/design/obs/README.md, rel: uses}
---

# Control panel

Everything that administers a Nora stands in one area. It is for whoever holds a [management
action](../identity/access.md#the-access-model), and shows each of them the pages their actions open and no sign of
the others.

It holds no rule and no power of its own. What it shows are reads of [Nora's API](../api/README.md), and what it changes
are operations of her [one management boundary](../identity/access.md#one-management-boundary), which the command line
has as well. So neither can do what the other cannot.

## The area

- **It takes the whole width.** Its tables and its people against rooms need it, so it has a menu of its own in place of
  the portal's, and the conversation is closed on arrival and opens over it when asked for.
- **It is about one instance**, whose name stands at its top. Where a host fact names others, that name leads to
  their addresses, here and in the portal's menu. It does so for whoever holds a management action on this one, and for everybody
  signed in only while the setting for that is on, since a name tells that the other exists. It shows nothing of them, for each
  has [its own sign-in](../system/README.md#instances).
- **On a phone** it is the same pages, one below the other, with nothing left out.
- **Each page answers one question** and has one address. What needs somebody stands first on it.

## Pages

| page | answers | opened by |
|---|---|---|
| **Overview** | how she is, in one sentence made of her health, her connections and her set-up, and what needs me; then how busy she was, what it took and the last changes; each part for whoever may open its page | any action on the instance |
| **People** | who may do what, and where ([manage](manage.md)) | any management action, for what lies below it |
| **Groups and rooms** | which groups, servers and rooms there are, who is there, how each is set ([manage](manage.md)) | the same; changing needs manage rooms |
| **Connections** | which accounts and providers she uses and how each stands | manage credentials |
| **Behaviour** | which models she uses, what she may do and when she speaks unasked | manage settings |
| **Activity** | what she did, and who changed what | manage settings, or manage credentials for the changes of connections alone |
| **Usage** | what it took, by model, job, group and day | manage settings |
| **Health** | [Status](status.md), as whoever may manage sees it | any management action |
| **This instance** | the version, the optional parts and the host facts that may be told, to read | any action on the instance |
| **Set up** | the [first steps](../system/connections.md#set-up-from-nothing), until each is done or put aside | whoever may do the step |

Somebody who looks after one group finds People and Groups and rooms for it, and Health.

## Connections

Each connection is a row: the service, the account by the name the service gives it, how it
[stands](../system/connections.md#how-one-stands), since when, and when somebody last wrote there. One that needs somebody
says what to do and does it there.

- Connecting asks for what that service needs and nothing else, tries it and shows whose account it is before it
  counts.
- **A field for a credential is empty, always.** Beside it stands that there is one, since when and by whom.
- Disconnecting says first what stops, what stays and whether a phone will be needed to come back.
- A private message is never what "last wrote" is taken from.

## Behaviour

Each [setting](../system/settings.md#a-setting) stands with what it does in a sentence, its value, whether that is the default,
and who changed it when. The page is drawn from the declarations, grouped by what people ask: how she thinks, what
she may do, when she speaks, what she keeps.

- What takes effect only at the next start says so, and shows what runs now beside what is set.
- A choice that costs more, reaches more people or keeps more says so before it is made.
- Her character, law and practice are not here ([doctrine](../agent/doctrine.md)). The page names which version of each runs.

A **feature** is a setting that shows or hides a part of everybody's web app. The [gallery](gallery.md) is the only one.

- **It is one switch for the whole instance**, never for a person or a unit, and off until somebody switches it on.
- Everybody's app learns it from [what the instance offers](../api/contracts.md#reading), and one that is open follows
  within a minute or so.
- **Where it cannot be read the feature is not shown**, and this page says that it cannot tell, never that it is off.
- **It hides a page and is no access rule.** Who may read what the page is made of is the same either way.

## What she did and used

**Activity** is one list, newest first, of her passes, her acts and what people and processes changed, read from [her own
record](../obs/README.md#her-record-and-her-telemetry). It is narrowed by group, kind, person who changed something, outcome and
day.

- **Of a pass** it tells when, what woke her, in which group, how it ended, how long it took, which models with how many
  tokens, which tools by name, and whether what she sent arrived.
- **One pass by itself** also tells each of these things in its order, what it did besides sending, such as a document or a
  song, and how many claims and intentions it left. Where something was sent is told only of the room she was in, as it can
  otherwise be a private one.
- **Never what was said**, looked up, believed or sent, nor who said it.
- **Of a change**, in the list and by itself, it tells what was changed, by whom or by which process, and how it ended. A credential's is told
  without the credential.
- **What happens in private rooms has no row**, neither a pass nor an act there. Its usage is one sum a month for all of them
  together, in no group's figure and in no day's, so the page does not show who talks with her privately or when.
- **Of changes it holds only those of settings, prices, connections and resources**, each for whoever may make such a change, and those
  of access as far as the reader [may read statements](../identity/access.md#reading-access). What a person chose or did for themselves, such as recognition, social reading, a
  link, a proof or a device, has no row for anybody, and neither has a suspension.
- Where a trace viewer is named, a pass leads to it. Whoever follows needs their own way in there.

**Usage** adds up the [usage records](../obs/README.md#her-record-and-her-telemetry). What a provider did not tell is counted as
not known and shown beside the sum. A model without a price reads *not priced*, and a sum with one in it says that it is
not whole.

A **price** is what a maker lists, which comes with each release, until whoever may manage settings sets another.
Zero is one, for a plan that is paid by the month.

- **It counts from now on or for every recorded call**, and taking it back lets the list price hold again, or leaves
  the model without a price where its maker lists none, also for what was used before. Cost is worked out when it is
  read, so nothing recorded changes with it.
- **One model has one price**, by whatever names it answered: with its maker before it, a date or a region. Only a price
  that was set for a name with its maker is for that very name, as somebody who resells a model asks another price.
- What was set for later goes when a price is set from now on.
- **A model only private rooms used is not listed**, since its first row would tell that somebody just talked with her there.
- The door carries the change out itself, since no start depends on a price.

## What it never shows

- A credential, a part of one, or an address at which something inside is reached.
- What people wrote, what Nora believes of somebody, and her [doctrine](../agent/doctrine.md).
- Logs, spans and what goes on in a server. They are [telemetry](../obs/README.md#her-record-and-her-telemetry), in a tool made for it.

Starting, stopping and updating processes and adding an instance are the host's.

## Why this shape

- **One area, not a part on each page.** What an administrator needs stood on four pages, and each new thing found a fifth.
- **Apart from the portal's places.** Those are for everybody and about people. Administration is for few, is dense, and
  wants width that reading a thread does not.
- **Pages by question, not by component.** Nobody looks for the queue. They look for why she does not answer on Telegram.
- **No charts of servers.** Tools that draw them are better at it, and an installation that has none misses nothing that is about
  Nora.
