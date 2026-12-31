---
class: design
subject: "the audit log, the one place that says what happened, who did it and how it ended"
owns:
  - audit log: "the one record of everything that happened in an instance: her passes and tools, what people changed, sign-ins, and what a process did by itself"
  - audit kind: "one sort of thing that can happen, declared by the module that does it, with its OCSF class, what it is done to, the ways it can fail and a sentence for a reader"
  - usage record: "what one model call used: whose model, which one and how many tokens, held with the call's entry in the audit log, without a word of it"
  - service instance: "one run of one of her processes, from its start to its stop, with the release it ran"
area: obs
links:
  - {to: docs/design/obs/README.md, rel: uses}
  - {to: docs/design/api/clients.md, rel: uses}
  - {to: docs/design/api/conventions.md, rel: uses}
  - {to: docs/design/cognition/acts.md, rel: uses}
  - {to: docs/design/cognition/boundaries.md, rel: uses}
  - {to: docs/design/web/control-panel.md, rel: uses}
---

# Audit log

What happened is told from one log. A pass, a tool use, a model call, a changed setting, a sign-in, a
member list taken over and the start of a process are each one **entry** in it. It is held in the instance's
database and is the only source of the page [Audit log](../web/control-panel.md#what-she-did-and-used).

Its name is its own. *Activity* in Nora is [digital activity](../presence/README.md), what people play and listen to, and
the store of messages is the message record. Neither is called audit.

## What an entry says

| part | is |
|---|---|
| **kind** | a declared [audit kind](#kinds) |
| **time** | when it began, when it ended and how long it took; one that goes on has no end yet |
| **outcome** | success, failure or unknown, with the reason as one of a closed list of words |
| **actor** | Nora, a person, a process, the operator at the host, or somebody unknown |
| **place** | the unit it belongs to and the room she was in, or neither where it is about the instance |
| **targets** | what it was done to: none, one or many; of what an [MCP client](../api/clients.md#mcp) did, also the client sign-in it came through |
| **changes** | of each target, what a value was and what it became |
| **counts** | how many of what: what woke her, what she looked at, what came of it |
| **links** | the larger entry it is part of, the [service instance](#who-closes-what) it goes on in, the later entry that took it up, and its trace and span |

- **An entry answers in one sentence what it was about and what came of it**, from these parts and in the page's
  words. A sentence a model wrote is never part of it.
- **Why something failed is always said.** A pass that a restart stopped says so, which release replaced the one it ran in, and
  whether a later pass took it up.
- **What nobody counted is absent, never zero.** A cost that is not complete says so.
- **How long it took is measured by the process that did it**, with a clock that nobody sets. It is never worked out from the two times,
  and is absent where nobody measured it. An end is never before its beginning.
- **It holds nobody's words**: not what was said, looked up, believed or sent, nor who said it, and never a secret. Of a
  change that was refused it keeps what was to be changed and why not, and not the value, which can be a secret typed
  in the wrong place. The name of an error and the name of a target have a form that no sentence fits.
- **What a tool was asked and what it answered stay in [her own record of her acts](../cognition/acts.md).** Whoever may
  open the page sees how a use ended, its size and its time. The text is read from there, and only for somebody who was in that room.
- **A [direct room](../identity/direct-messages.md) has no entry.** Only the usage record of its model calls is kept, with no unit, cause, target, count
  or trace. It is part of nothing, nothing is part of it, and it shows in sums alone, never in a list.
- **A sign-in is its person's own.** One that worked or failed for somebody known is told to that person alone, and to nobody who
  manages her. Only a failed one of somebody unknown is told to whoever may manage settings.
- **What nobody known did names nobody.** What was typed at a failed sign-in is not kept, and repeated tries are one entry with their number.
  Whoever counts them writes it when their time is over, so a process that dies loses the tries it was counting.
- **What a process does to many at once is one entry** with counts. Who they are is told by what holds now.

## Who may see what

**Whether somebody may see an entry is asked in one place, and every reading passes it**: the list, one entry, what belongs to it, a
count, a sum and what is handed out. A reading that does not is refused by a test that knows them all. No number of a list hints at
what was left out of it. Only the sums of what her models used hold everything, and they lead nowhere.

## Kinds

A module declares its audit kinds in its own area and writes them through the one recorder. It brings no table, no page and
no list of words elsewhere.

- **A table beside this one that says who did what is refused**, and so are a kind nobody declared and one that nothing writes.
- A kind that is no longer written stays declared, so that its entries can still be read. Its stored word never changes, only its sentence.
- A reader that meets a kind it does not know shows it as something this version has no name for, so releases need no order.
- **Two standards give the words.** [OCSF](https://schema.ocsf.io) names the class, the activity, the status and its code, the actor
  and the resources. W3C Trace Context and OpenTelemetry name the trace, the span and the error, and OpenTelemetry's words for
  generative AI name a pass, a tool use and a model call.
- **What a standard demands and the declaration already says is never stored.**

## As an OCSF event

OCSF is the form an event has when it is handed to somebody else: one nested document that explains itself. It is no design of
tables. The log is stored as relations, and an entry becomes such a document when it is sent out, over OpenTelemetry's logs.
Nothing of Nora's waits for that or reads it back.

| of an entry | in the event |
|---|---|
| kind | class, category, activity and type, and the severity, from the declaration |
| time, outcome, reason | `time`, `start_time`, `end_time`, `status`, `status_code`; the length is `duration` |
| actor | `actor`: a user, a process, or Nora as `ai_agent` |
| targets | `resources`, or the one object the class demands, such as `entity` or `user` |
| service instance | the product and its version in `metadata`, and `service` where the class has it |
| usage, a tool | the profile for AI operations: `ai_model` with its provider, `message_context`, `ai_capability` |
| trace and span | the profile for traces |
| changes | `entity` and `updated_entity`, where the class has them |
| counts, what it is part of, what took it up, unit, tokens written to a cache | no place in the standard, so `unmapped` |
| nothing | `src_endpoint`, which the class for calls demands. Nora has no true value for it, so it is left out and the event says so |

## One measurement, two readers

The entry and the span of one thing are opened and closed in one place in the code, with the same name and the same outcome, so
the page and a trace cannot tell it differently. Each has its own id, as the standards want: the entry holds the ids of its trace and
span, and the span names the entry. With no telemetry configured the entry is the same and has no trace.

## How it is written

| what | written |
|---|---|
| a change | in the transaction of the change, so neither exists without the other |
| a change that was refused | by itself, as it left nothing else |
| a pass, a tool use, a model call | by a writer nobody waits for |

- **It never slows a turn and never fails one.** An entry that cannot be written is lost, and counted as lost.
- **One writer in each process writes in order.** A pass is entered when it begins, before anything that is part of it. Where the
  larger entry is missing after all, the smaller is written without it and counted, so the tokens of a model call are never lost for that.
- **A unit or a room that the database does not know yet is never guessed.** The entry then says that it belongs to one, is written
  without it, and is told only to whoever looks after the instance.
- **The unit of an entry is the one its room is in at that moment.** A room that moves to another unit leaves its entries where
  they were, and whoever manages the new unit does not read what came before.
- **How something ended is written once.** What may still come is that something took it up, or the true end of what was unknown or
  [closed by another](#who-closes-what).
- The database itself says which login wrote an entry. No process can name another.

## Who closes what

Each start of a process is a **service instance**: which process, which release, when it started, when it last gave a sign and when it
stopped. Every entry names the one it goes on in.

- **A process closes its own work.** During a release the old one is still busy when the new one starts, and nobody closes anything of it.
- **What an instance left open is closed by another only when that instance stopped or gave no sign for its time.** One that stopped left it to a
  *restart*. One that gave no sign is *lost*, and its work ends unknown at that last sign, since nobody saw more.
- **A login ends and adds to only what it wrote,** and names only a service instance of its own. Closing what others left is a right of the main process alone, and it never counts itself among those that are gone.
- **A true end that comes after that replaces it, once**, for a process that was held for dead and was not.

## Doing it once is another record

An [operation](../api/conventions.md#operations) remembers that a request was carried out, so that sending it again changes
nothing. Its owner keeps it for as long as something rests on it, with whose request it was, because that is part of its
identity. It names its entry. What was changed, from what to what, is told by the entry alone.

## Ids and what outlives what

- **An entry has a generated id** that is made of nothing else, is short in an address and gives the order of time.
- **It names units, rooms and people by their generated ids**, and the database holds those relations. A unit or a room that
  goes is retired, and only [erasing](#erasing-a-unit) deletes it. When two records turn out to be one person, the entries
  of the one that goes name the one that stays. A person who is erased leaves an entry that names nobody.
- **A thing of another area**, such as a document, may be gone while its entry stays. The page asks that area what it is called and whether the reader may know.
- **Her memory outlives the log.** What a pass wrote into the [graph](../cognition/graph.md) carries the id of the pass, as the pass's entry does, and keeps it where no entry has it any more or ever had.
- **Every entry is kept for 13 months, a change as long as a pass**, and no setting shortens that. An id begins with its time, so what is too old is one range of ids and is deleted as that. What is
  deleted can first be written out to the object store. A day is found by its range of ids too.
- **An entry is deleted for its age or because its unit is erased, and for nothing else.** Each has one way, and no process that writes entries can delete one.

### Erasing a unit

Erasing deletes every entry that names the unit, one of its spaces or one of its rooms, also those of the instance about them. One entry
stays: that a unit was erased, when and by whom, with an id that nothing answers to any more.

- **The unit's writers end first.** It is marked, and from then on nothing new is written about it.
- **Its own rows go last.** An entry that was being written at the moment of the mark stops that step, and the deleting is done again.

## Why this shape

- **One log and not one for each module.** Merging several lists on a page leaves each with its own words for how
  something ended, and every new module with a table, a read and a merge of its own.
- **Not in a telemetry backend.** A page that needs one does not work without it, and telemetry may be thinned.
- **Not only a view over the areas' own tables.** Those hold what is so now and what is still to be done. How a pass ended
  would have to be guessed from what it left, and a restart leaves nothing to guess from.
