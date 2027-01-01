---
class: design
subject: "the rules every route of Nora's API follows: paths, methods, answers, outcomes, operations, paging, live changes and versions"
owns:
  - API conventions
  - API operation: "a typed request to change something, with an identity that makes sending it twice harmless and a record that can be read back"
  - operation outcomes: "the closed set of ways a request to change something ends"
  - API names: "the one word every contract uses for the same thing, in paths, filters, fields and operations"
  - change notice: "word that something in a contract changed for this caller, naming the contract, the collection and whether content or access changed, and nothing else"
area: web
links:
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/design/obs/audit-log.md, rel: uses}
---

# Conventions

Every route in every [contract](contracts.md) follows these rules. A route that
cannot is a fault in the route, never an exception to the rule.

## Paths and methods

| request | use |
|---|---|
| `GET /v1/{contract}/{collection}` | a page of resources |
| `GET /v1/{contract}/{collection}/{id}` | one resource; at most one sub-collection below it |
| `POST /v1/{contract}/queries` | a read whose filter is a name, free text or a platform identifier |
| `POST /v1/{contract}/operations` | every change |
| `GET /v1/{contract}/operations/{id}` | what became of a change |
| `PUT`, `GET /v1/{contract}/blobs/{key}` | the bytes of a file, whole or one part of it, under an opaque key and their hash; access is asked for every part |
| an operation, then its stream | live sound; its frames are not answers |
| `GET /v1/changes` | [live changes](#live-changes) |
| `POST /v1/system/page-faults` | a page of the web app says that it broke; nothing in Nora changes and nobody is kept as its sender, so it is no operation, and every well-formed one gets the same empty answer |
| `POST /v1/system/page-visits` | a page of the web app says how long it took, under the same terms |
| `POST /v1/sign-in/{step}` | a [sign-in step](../web/sign-in.md#what-people-can-reach-of-it): it opens a session or a client sign-in for whoever is signing in, signs somebody in to an app [inside Discord](../web/sign-in.md#inside-discord), renews the proof of the session in use, or opens a proof's ceremony, so it changes nothing of anybody's and is no operation |
| `GET /v1/contract` | the contract document |
| `GET /.well-known/…`, and the endpoints it names | OAuth's own metadata and requests, by which a [client](callers.md#client-sign-in) and an [app](callers.md#apps) sign somebody in: the resource's, Nora's, and the issuer's, Hydra's; sign-in steps, so no operations |

- An id is Nora's own opaque id. A platform identifier,
  a phone number, a handle, a name or free text never appears in a path or a query
  string, because those are logged.
- The key of a `PUT` is made by its sender for one file and means something to them alone.
  The same bytes under it again are the same file; other bytes are refused.
- No verb appears in a path, and nothing is changed by a `GET`, `PATCH` or `DELETE`. A
  partial change and a removal are operations, so they carry an actor and an outcome
  like any other.
- Liveness, readiness and metrics sit at the root of every process, outside the
  contracts.

## Shapes

- **What crosses is the contract's own type.** The owner translates into it. A stored
  row or one of Nora's domain values is never sent as it is, so either can change without
  the other.
- A route is declared once, with its types, its callers and its stable name. Serving it and
  describing it come from that one declaration.

## Names

One thing has one name in every contract, so what a caller learned in one is true in the next.

- **Collections.** A path is the contract, the collection and an id, then at most one
  sub-collection and its id. A collection is a plural noun in lower case, its words joined by a
  hyphen, and the same word in the path, the [table of owners](contracts.md#who-owns-what), a
  notice and a query. A word with no plural stays as it is. A single value is a field of the
  resource it belongs to, never a collection.
- **Filters.** `unit`, `room`, `person`, `resource` (this one), `within` (this one and what lies
  below it), `since` (included), `until` (not included), `date` (one whole day), `state`, `cursor`
  and `limit`. Any other filter has the name of the field it filters. Text looked for, a name included, is `words`. An id
  has at most 128 characters, and a thread's, which is its address and holds its unit and its anchor,
  as many as a cursor. A direct room has no id, so its holder names it by the closed word
  for which of theirs it is.

| what | is called | shape |
|---|---|---|
| the thing itself | `id` | an opaque string |
| what a person, room or place is called | `name` | null when it cannot be told |
| what a document or a song is called | `title` | |
| the caller's own word for an account or a device | `label` | |
| a person | `person`, `people`, or `<done>_by`, such as `created_by` | an id with a name, or null; never one without the other |
| who of the two spoke | `author` | `nora` or `person` |
| a room | `room` | an id with a name, or null |
| a unit | `unit` | its id |
| an instant | `<what happened>_at`, such as `sent_at` or `changed_at` | with its offset |
| a row in a line of time, which may be of any kind | `at`, and `by` for whose it is | an instant; a person |
| when a state began, or a span | `since`, `until` | instants |
| a length of time | `seconds`, or `<what>_seconds` | a number |
| where a thing came from | `source` | told apart by its `kind` |
| a choice out of a closed set | `state`, `kind` or `reason` where one of them says it | lower case, words joined by underscores |
| the bytes of a file | `key`, `hash`, `media_type`, `size`, and `width` and `height` of a picture | those that are known |

- **Operations.** A kind is an imperative or the table's own noun, its words joined by
  underscores. What it is about is `subject`, an id, and what that lies in is `unit`, `room` or
  `resource`. One about the caller, or about the whole of a unit's one resource, names no subject.
  Read back it has `id`, `kind`, `subject`, `outcome`, `reason` and `recorded_at`. A refusal is
  `no_such_<thing>`, `operation_conflict`, `stale_revision` or the kind's own word.
- **Exceptions.** A test holds the contract document to these names. Each name that departs from
  them is written there with its reason, and one that nothing needs any more is taken out. A
  published standard's own object, such as a passkey's, keeps the names the standard gives it.
  [Holdings](contracts.md#reading) are thousands of rows, so whose a row is points by id into the
  people of the row. They are listed by a window, `open` or `ids`, and queried by `words`, by
  holdings named by id, or both.

## Answers

Every answer has the same parts: the **outcome**, the **payload**, **when** it was
observed, what it came **from** and how complete that was, the **scope** it was read
in, and the **trace**.

A read ends in one of three outcomes:

| outcome | means |
|---|---|
| **ok** | the source answered and the thing exists |
| **nothing found** | every source needed was healthy and none has it |
| **unavailable** | a source failed, is stale or was never there; whether the thing exists is unknown |

- What a caller may not see is *nothing found*, exactly as what does not exist. The
  answer does not say that something was left out.
- A read that stopped at a bound says it is partial and where it stopped.
- Over HTTP, *unavailable* and *uncertain* are answered 503 with the same parts as any other
  answer, and 503 with `{"error": "unavailable"}` alone where it can't be told who is asking. Nobody
  known is 401 with `{"error": "unauthorized"}` and nothing else; what a known caller has no route to
  is 404 with `{"error": "not_found"}`.
- Any answer may be asked for again with the version the caller holds. One that has
  not changed answers so, without its payload. Access is checked first.

## Operations

- The caller mints the identity of an operation, and it is that actor's alone: the same
  identity from another actor is another operation. Sending it again returns the same
  record; the same identity with a different effect is refused and changes nothing.
- **A report of where something is now replaces the one before it.** It is an operation of a
  kind that says so, sent again and again by one caller about one thing it is doing, such as the
  device that plays a [group's music](../web/music.md#the-playing-device). It names what it
  belongs to and a number that only rises. Only the latest can be read back; an earlier identity
  is *nothing found*, and a caller whose answer was lost sends its next report, never the old one.
  One that is not newer, or whose doing has ended, is *rejected*, changes nothing and answers
  with how things stand. It moves only that position, and publishes no
  [notice](#live-changes) unless it is heard again after a silence.
- An operation has a closed kind per contract and the typed payload of that kind. It
  names its subject; Nora stamps the actor and the scope.
- A client may say whom it acts for. When somebody else is signed in, the operation is
  refused before it is read, with an answer that says so and nothing recorded, so work
  that waited on a shared device is never done in another person's name. It is a check:
  the actor still comes from the sign-in alone.
- One that changes stored state names the revision it observed, and is rejected with
  the current one if that has moved. The current one is named only to a caller who could
  read both; an owner that cannot tell says there is no such thing, as claims always do.
- A caller whose answer was lost reads the record back. A record is read only by the
  actor it was recorded for. Of an operation on a setting, a connection or a resource, whoever may make such a
  change also reads [what was changed and by whom](../web/control-panel.md#what-she-did-and-used).
- The operation and what it changed are recorded together, by the area that owns the kind. There is no second record of it
  in front. In the same transaction it leaves an entry in the [audit log](../obs/audit-log.md), which alone tells
  others who did what. The operation keeps whose it is as part of its identity.
- **A process without a database writes the identity down before the effect begins**, where a
  restart does not lose it, for as long as the operation could still be sent. One begun without an
  end is *uncertain*. Where the effect ends with the process, as a sound does, the operation names
  instead the run it was made for. One made for an earlier run has no effect now and is *uncertain*,
  because that run may have done it. A process that can do neither does not offer the kind.
  A collection of the same contract names the run there is now, as `connections` does for each
  connection, idle ones too. Whoever lost the answer to such an operation sends it again and does
  not read it back: a new run would find nothing, and that would not be true.
- **One identity, one owner.** A contract may gather kinds of
  [several owners](contracts.md#who-owns-what). Each keeps the records of its own kinds,
  and the door finds the owner that holds an identity by asking each of them. A
  submission goes to the owner of its kind only once every other owner of that contract
  has answered that it does not hold the identity. One that another owner holds is the
  same identity with a different effect: it is refused and changes nothing.
- An owner that cannot answer leaves a submission, or a read-back that found no record,
  *unavailable*: never new, and never nothing found. The door takes one identity at a
  time, so two submissions of it are never both new.

A shared record in front of the owners would be written before the owner had applied
anything, and would be a second place that says how an operation ended. Kept with its
owner, the record commits with its effect or not at all, and asking the others costs
one lookup by identity in each.

An operation ends in one of these outcomes:

| outcome | means |
|---|---|
| **complete** | the whole effect is applied and was read back |
| **pending** | accepted; the record moves on |
| **denied** | the actor lacks the authority; nothing was applied |
| **rejected** | the request was invalid, or its target refused it; nothing was applied |
| **unsupported** | this implementation does not offer it |
| **incomplete** | part was applied; reconciliation is owed |
| **uncertain** | it may have happened; it is read back, never blindly sent again |
| **unavailable** | not attempted, because something it needs could not be reached |

Every outcome but *pending* is final. Trying again after one that applied nothing is a
new operation.

## Paging

A page is followed by an opaque cursor, never a number. It states its order, and
whether the collection it walked was complete: a partial walk never proves something
is absent. A page is complete unless something is missing that its cursor will not bring:
one that only another page follows is complete.

## Live changes

A caller may hold one connection open and be sent **change notices**. A notice says
that something this caller may see changed in a collection of a contract. It never says
what, for whom or where. It is one of two kinds: **content changed**, where what is on
screen stays until the new answer arrives, or **access changed**, where it does not. The
caller then reads again through the ordinary route, which checks access again, so a
revoked caller learns nothing from a connection it already held.

- The connection runs one way. What a caller does is an ordinary request.
- A notice is not a delivery. One that is lost is covered by the next read: a caller
  that reconnects reads again, and one that cannot hold a connection asks at intervals.
- A content notice is published with the change that caused it, so a caller that reads
  again never finds the state from before. A loss of access is found within seconds by
  asking again, and a read after its notice shows only the new state.
- A change to something the caller may not see sends no notice, so its timing reveals
  nothing. **One exception, by choice:** while a room is being opened or closed to
  everyone, or the tree of rooms is changing, nobody's access can be answered, so every
  part that asks about access is told of as lost and then as back, and a
  connection without any other part may be refused or closed. The caller can learn that
  such a change happened, never which. These changes are the operator's and rare; answering
  through them would mean reading access from somewhere other than its live evaluator.
- **Losing access is itself a change.** When something a caller could see stops being
  visible to them, because someone stopped sharing, a roster changed or access ended, the
  caller is sent an *access changed* notice for that collection. It hides what it shows
  from that collection at once and shows again only what the next read returns. In the portal
  the beliefs about a person are read again first and go after two seconds without an answer, or at
  once when the device is offline, because that person's own forgetting sends the same notice. What
  happens there afterwards is silent.
- **Each part answers for itself.** The parts of a check are asked at once. What they ask about
  access is one question, except for the caller's own lines, whose one small question waits for no other. A part that cannot be answered costs its own collections: they are
  told of as *access changed*, once when it is lost and once when it is back, and the others go
  on. A connection of which no part answers is refused or closed; one that carries what the
  caller alone reads, which asks nothing about access, stays open while access is away.
- `/v1/changes` is closed to [MCP clients](clients.md#mcp). The door supports live changes for
  browser sessions and person client sign-ins, and the portal subscribes today; a connection
  whose own session or client sign-in ends is closed.

## What a request may cost

People talking with Nora come first, so a page never makes her slower to answer.

- **Access is asked in one question** for everything a decision needs, never for each row
  or room in turn. It is asked again wherever the decision is made again: before a result is
  released after other reads, and when an effect applies. An earlier answer stands in for
  either only while a read of the rights shows that nothing has reached it since.
- **A read waits for no writer.** It takes no lock a change holds, and holds nothing in
  the database while it asks another service.
- **The public door has its own small share** of the database, with a time limit on each
  read, and runs [outside Nora's process](callers.md#two-doors-one-api).
- **A file leaves a piece at a time.** All of it is checked before the first byte goes, and the
  next piece is read when the caller took the last, so what a slow caller holds does not depend on
  the file's size. One that can no longer be sent as it was checked ends broken off, never with
  other bytes and never looking complete.
- **Blocking work of one kind has threads of its own**, so it can never take another's; what finds
  none free in time is *unavailable*.

## Versions

The major version changes only when a caller would break; the old one is served beside
the new until its last caller has moved. Additions are made within a version, and a
caller ignores what it does not know. The contract document is generated from the types
a process serves, never written by hand.

- It is an OpenAPI document that any common tool can read: each route says in a sentence what
  it is for and how its caller signs in. The public part names the portal's address alone, and
  for an [MCP client](clients.md#mcp) the public door serves only the filtered document opened
  to MCP and its grant.
- What OpenAPI has no word for is said on each route in a field that begins with `x-nora-`: the
  contract, the collection, the operation kinds and those *unsupported*, who may call it and,
  where its kinds are not all for the same callers, who may send each, whether a kind needs [fresh proof](../web/sign-in.md#fresh-proof), whether a route, field or
  kind is opened to MCP, what sort of route it is and the outcomes it may have. A Python
  server's shared types write them (`web/`); one in another language writes the same. A kind
  bound to a run has a required field `run`.
- The portal shows that part as a page to whoever is signed in. The page loads nothing from
  elsewhere, and trying a route there is a request like any other, with that person's rights.
