---
class: design
subject: "sources, aggregates and stimuli"
owns:
  - deed: "what one pass did and how it ended, folded by code from the pass's items into one aggregate that links to them"
  - exchange: "a computed episode of one room's consecutive messages read as one unit, cut by code at a quiet gap or a size bound"
  - stimulus: "a durable change that wakes the loops: a platform item, a watched source changing, an aggregate crossing its baseline, a presence change, the clock, a verdict, a correction or a pass's leftovers; code surfaces it and the model decides what it means"
  - urgent: "a stimulus that needs a quicker look, decided by code from its structure, with one retained word cue: the wake evaluator considers its unit within a short quiet period, under the same brakes"
area: cognition
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/cognition/wake-policy.md, rel: uses}
---

# Observation

Observation records admitted changes as items, derives aggregates and turns
changes into stimuli. Code also checks whether a source could have observed
a change. No model decides what is recorded.

## Sources

| source | arrives by | becomes |
|---|---|---|
| platform events: messages and their edits, reactions, deletions; social items | the platform pushes | items |
| digital activity: settled play, listening and voice session boundaries and discrete milestones ([digital activity](../presence/digital-activity.md)) | push or pull activity sources through operational intake and episode emission | items, folded into sessions and a live head |
| platform state: polls and votes, pins, membership, room changes, shared artifacts | the platform pushes or a collector reads | items, folded into current heads |
| what a person does in the [portal](../web/README.md) or another client: a message, a pick, a stop, a dispute | [Nora's API](../api/contracts.md#telling-nora-something), as the signed-in person | items; the picks of one offer folded into a current head |
| sources that cannot push | a collector polls | items |
| presence events: a stay or a trip began or ended | episode emission over the collector's fixes ([presence](../presence/README.md#episodes-what-the-graph-records)) | items |
| outside sources a maintain intention [watches](../agenda/README.md#watches) | the watch poller polls while the intention holds | items citing the watch |
| an outside system's event, such as a webhook | a [service](../api/callers.md) registered for that source receives the push, translates it into Nora's own typed event and submits it to [Nora's API](../api/contracts.md#telling-nora-something) | items |
| Nora's own acts and tool outcomes, silence included | the executor that performed them | items |
| source health | collector polls and adapter transitions | [coverage evidence](#source-coverage) held by the source |

What an answer from each of them proves is declared with its adapter ([outside](outside.md#what-each-can-show)).

Every source enters through one **intake**: an adapter per source turns what
the source pushes, or what its collector reads, into items with their planes
and registry rows, and reports the source's health. A new source is a new
adapter, never a new store, table family or write path.

- An adapter records a change of state, never a repeated read of the same one.
- A failed read is an unhealthy source, never an empty one.

Every item of Nora's own acts carries the pass that produced it, so her sent
rows render with that pass and a pass's items can be opened whole. What a pass
expressed — the drafts and conclusions Nora wrote — is among its items; hidden
reasoning is never kept, and what it decided is an intention.

A fetched outside page is an item with its fetch provenance. It can support
public attributes of a place, work, event or organisation, never a private
person's attendance, traits or relationships.

A perception reading of a media item is not observation: it is a claim,
written in orient and cited to the item.

**Rules**

- Recording is unconditional within the admitted source scope.
- Social observation covers admitted members and their opted-in accounts; a
  stranger on a member's item stays a handle and is not read as a member.
- Who a picture shows is claimed only under [recognition](../media/recognition.md)'s
  rules; an unmatched face stays unknown.
- Media custody stays with the source room.

## Source coverage

Coverage answers whether a particular source could have observed a change
throughout an interval. A silent collector and a quiet room can look alike.
A successful read matters even when it yields no new item.

The collector or adapter records each poll outcome or connection transition
once in its operational history, with the units admitted to the source at that
moment. Sharing a source across units does not multiply its history. These
readings have no graph identity, edges, search entries or stimuli. A projection
may use intervals for speed only if it preserves the answer for every
subinterval, including gaps at either end.

A result that rests on an interval carries a reference: a presence event, an
absence, and the verdict of an intention its deadline ended. The reference
identifies the sources and scopes, the interval tested, the watermark, the rule
and the conclusion. Code resolves it under the result's unit and
[read authority](query-engine.md#authority). It names no reading and grants no
access by itself. A check of one moment, such as whether a source is healthy
now, is made again from the same readings and carries none.

- Resolve a reference only from readings its unit was admitted to when they were
  taken. A unit not admitted then is never admitted later. A revocation removes
  a unit from a reading, and one revoked for every unit is evidence for nobody.
  A shared source never reveals another unit's membership, readings or activity.
- A reading merged from registered copies keeps the registration each unit's copy
  had, and a denied copy keeps its earlier versions. Restoring an older database
  then still applies a denial that names either one. Neither is a graph row, and
  no other reader uses them.
- A collector may use its own readings before a unit is known: to prove a
  presence event, or to know that a platform's one adapter was up when a message
  went unanswered. Its login brakes also outlive a revocation, so that forgetting
  evidence never lifts a limit on an account.
- Use the same bounded evidence read for live decisions and replay. Include
  neighbouring readings required by the rule, only as known at the watermark.
  Later recovery cannot repair an earlier gap.
- Preserve the distinction between a recorded outage and unavailable proof.
  Neither establishes absence. Missing scope history, expired evidence or an
  incomplete read leaves coverage unknown. Retain the evidence needed to
  recheck a result for as long as policy allows.
- Only the scoped conclusion reaches a pass. A coverage result cannot serve
  as a witness that a person acted or that an intention was fulfilled.

The source rules in `nora.domain.rollup` distinguish successful polls with
bounded gaps from an adapter that was up and stayed up. [Presence](../presence/README.md#episodes-what-the-graph-records)
also checks that the person was locatable. Silence detection and intention
verification require coverage from every relevant source over the full window.

## Aggregates

An aggregate is a pure function of observed and computed rows at a logical
watermark: computed episodes (exchanges, stays, trips, co-locations, outings,
response windows), aggregates (routines, relationships, counts) and baselines.
The presence events that bound a stay or a trip are items, not aggregates; the
stay or trip cites them.

- An incremental build and a full rebuild at the same watermark agree.
- Projection time advances by observed events and healthy probes, never by an
  unobserved wall clock.
- A citation of an aggregate resolves by its semantic key and interval, so it
  survives a rebuild.
- An **exchange** is a room's consecutive messages read as one unit: one
  person's burst of fragments, or a back-and-forth. Code cuts it at a quiet gap
  or a size bound and carries who spoke and when. Every message confirmed to
  have reached the room belongs to an exchange at once: the newest stays open
  until a quiet gap or the bound closes it. A send that failed, or whose
  delivery stays uncertain, belongs to none. It cites its messages, and
  edits and deletions fold in on rebuild. Its semantic key is its room and
  first message, so edges to and from it survive a rebuild. Search and the
  reflection loop read exchanges, so "hi" "?" "ap?" "en?" is one question, not
  four rows.
- A **current head** — a poll's tally, a room's membership, its pins — is an
  aggregate folded from its items, carrying its source position, coverage and
  any target it cannot resolve. A partial snapshot replaces only what it
  covers.
- A **series** is the readings of one source and one field: the latest, the range of each day and the
  baseline, so a pattern that no single reading shows can be seen beside what people said. Whoever
  sends readings declares their fields, and no field is known to code by name.
- A **deed** is what one pass did, folded from that pass's items ([below](#deeds)).
- **Presence** is a current head per person composed from spatial state (derived
  from spatial collector episodes) and operational digital activity state
  ([digital activity](../presence/digital-activity.md)): where they are or that
  they are travelling, and since when; whether they are online, playing,
  listening or in voice, and to what. Each part carries the source and time it
  was observed and that source's health, so a stale or unhealthy part reads as
  such, never as current. Availability transitions update operational state
  without writing graph items. Where a person is going is not presence: it is a
  guess, written in orient from their routines.
- Verdicts, track records and support tallies also read the conditions and
  rests-on edges of the intentions they evaluate. No computed row reads a
  claim's content: belief never feeds what code derives.

## Deeds

A deed is an exchange's counterpart for Nora's own work: an exchange folds what
was said into one row, a deed folds what she did. Code writes it when the pass
ends, so the next pass already has it.

- **It states** what started the pass, each kind of act and look with its count
  and outcome, what was made, and how the pass ended: answered, silent, failed
  or cut off. It is one plain sentence or two, computed from the items' forms
  and never from their meaning.
- **It links** to the message or intention that started the pass, the
  intention it served, the room and people concerned, what it made, and every
  item it folds. A reader opens a link for detail; a deed copies no query,
  argument, result, document text or private look.
- **One pass and room, one deed.** A pass that only answered, with no handoff
  note, leaves none, because the exchange holds it. One that failed, was cut off or stayed silent
  when a reply was owed always leaves one, and never reads as chosen silence. A reflection pass leaves one only when it
  worked outside the graph; its claims and intentions already carry the pass.
  Code never merges deeds: three attempts are three deeds, and telling them as
  one story is the reflection loop's.
- **It follows its work.** A job that outlives the pass reads as started, and
  its outcome refolds the deed into a new revision. The new outcome is owed an
  answer, beside whatever the earlier revision is still owed; what was answered
  stays answered.
- **It never claims more than was recorded.** An act whose outcome is uncertain
  reads as uncertain. A pass that lost the record of a call leaves a deed
  marked incomplete, never one that looks whole.
- **It proves only what Nora did.** A deed grounds a claim about her own acts
  and no claim about a person, a place or the world; those cite the message,
  page or event itself.
- **Scope is its room's.** It inherits every limit of the items it folds, and a
  direct room's deed stays in that room. A reflection pass that worked for the
  whole unit has no room, and neither has its deed: reflection reads it, and its account is
  told to a member who [comes back](purpose.md#limits), where every row it rests on may be shown to them.
- **Its account is shown; the rest stays internal.** A deed is internal because
  it is Nora's record of her own work for the next pass and reflection, and it links
  items, such as a handoff note, that are delivered to nobody
  ([what a pass leaves](loop.md#what-a-pass-leaves)). Its account, its sentence,
  outcome and time, is shown on a [thread](../web/threads.md#what-a-thread-is-made-of)
  to a signed-in person who may view the deed's room, where every limit it inherits
  passes, because code wrote it from forms and Nora keeps nothing from the members of
  her unit ([boundaries](boundaries.md#scope)). A direct room's deed is shown to its
  holder alone, a deed with no room to nobody but in that account, and none to an
  [MCP client](../api/callers.md#mcp). Its handoff note, the items it folds and
  anything a model wrote are never shown.

## Stimuli

A stimulus is a durable, per-unit reference to something that changed, with
its source, its room or person where one exists, deterministic cues and the
time it becomes eligible. It is not a conclusion and not an instruction.

| stimulus | from |
|---|---|
| a new item | record |
| the first successful media perception of a recorded social item | record the attempt and raise the visible post again at that instant |
| a watched source changed | a watch result item; when its intention has a delivery trigger, it only rides along |
| an aggregate crossed its baseline | compute |
| a presence or activity change: arriving at or leaving a place, starting or ending travel, a settled play or voice session, or a discrete activity milestone | record: a presence event or an activity event admitted by [wake policy](wake-policy.md); never a computed episode or a raw availability flap |
| an intention due, a review time, a valid-to time ending, a deadline passing | the clock |
| a verdict written | study's verify |
| a person's correction aimed at Nora, or a person's statement about themselves | record |
| an engagement pass that left [leftovers](loop.md#what-a-pass-leaves) | stimulate, once per pass, carrying its deed |
| delegated work that ended, done, failed or cancelled, after its pass did | record, once per job: it names the job's outcome and the refolded deed |
| a row revised, retired or contradicted that others draw on or rest on | admission; names the row, its new revision and the dependents |

**Rules**

- Absence is a stimulus only when every source needed to prove it was healthy
  over the interval.
- A presence change is a stimulus only when the collector kept its person
  locatable across the event's proof interval; a co-location or other computed
  episode is context, never a stimulus.
- Nora's own acts never stimulate by themselves; what people do next does.
  Three stimuli are the exception, because each names work her own run made
  due: a revision's dependency stimulus, a pass's leftovers, and delegated work
  that ended after its pass.
- Every source's intake disposition and wake cadence follow the canonical
  [wake policy](wake-policy.md); an aggregate crossing carries the `ride_along`
  disposition so it rides with a wake started for any reason and never forces
  speech.
- [Source coverage](#source-coverage) can qualify a change or suppress a
  wake. A health reading alone never starts one.

**Urgent**

A stimulus is urgent when it needs a quicker look: the wake evaluator considers
its unit within a short quiet period instead of waiting for the input to
settle, under the same brakes ([execution](execution.md#waking)). Code decides
it from structure, which holds in every language:

- a message that addresses Nora: in a direct room, by mention, or as a reply
  to her message;
- a pass's [leftovers](loop.md#what-a-pass-leaves), only when the pass was
  not called and ended in a veto, a timeout or a refused commit; a called
  pass's leftovers stay ordinary;
- a non-passive item that bears on an open intention; passive feeds and digital
  activity events bound to an open intention promote only to ordinary per
  [wake policy](wake-policy.md). How code decides that an item bears on one
  without reading its meaning is an open design point, except for a
  [pick](../web/cards.md#offers), which names the intention it answers.

Structure is primary. The one exception kept is a word cue, the first-person
pattern: in the languages it covers it may also mark a stimulus urgent. A
message in another language loses nothing by it, because its structure decides
the same way.
