---
class: design
subject: "the contracts of Nora's API: what each holds, who owns and serves it and who may call it"
owns:
  - API contracts
  - API collection: "one named set of resources in a contract, with one owner, which alone decides what a resource in it says"
  - operation kind: "one named change a contract offers, with one owner, which alone carries it out"
  - management subjects: "the holders of access statements within one resource of a person's management reach, each with every statement there that person may read"
  - holdings: "what Nora holds, as one member may see it over time: what happened, what was counted, her claims and her intentions; listed as a shape without words, or queried with words"
area: web
links:
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/location/README.md, rel: uses}
  - {to: docs/design/documents/README.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/social/README.md, rel: uses}
  - {to: docs/design/web/music.md, rel: uses}
---

# Contracts

A contract is one namespace with a stated set of callers. A caller its row does not
name has no route to it, whatever network it is on. Several processes may serve one, each
for its own part, by [one standard](README.md#one-standard-many-servers).

| contract | holds | served by | called by |
|---|---|---|---|
| `graph` | what Nora holds, read only | the app | people, MCP, the operator for lessons |
| `intake` | what happened, for Nora to take in | the app | people, MCP where allowed, bridges, collectors, the wake gate, the operator for corrections and for [naming](../media/recognition.md#where-references-come-from) |
| `presence` | where people are and have been, and what they are doing online | the app | people |
| `files` | documents, their revisions, exports and media | the app | people, MCP |
| `management` | identities, accounts, sessions, rooms, resources and access statements | the management service, in the app | people, the operator at instance level |
| `system` | a process's health, tools and skills; its queues, reload and pause | every process of Nora's | people; MCP for read-only status and capabilities; the operator for anything that changes a process |
| `platform` | [sends, reactions, reads and custody](../platform/README.md) on one platform account | each bridge | the app, the [projection publisher](../platform/README.md#inbound) for `own-accounts` and `rooms` alone |
| `sources` | reading outside on Nora's behalf, and the social writes that go out the same way | each reader, writer and collector | the app |
| `voice` | a voice connection, what it plays and what it reports ([voice](../voice/README.md)); the [player](../voice/music.md) on it; a [venue](../web/venue.md) session | each audio controller, and the process that owns its connection and its player | the app, the process that owns the connection, the controller for its reports only, people for their own part in a venue only |
| `music` | the [music a group plays](../web/music.md): its list, the songs it has played, finding one and its sound | the app | people, MCP where allowed |
| `computer` | the [computer](../computer/README.md)'s commands, files and browser | the computer's own service | the app |

**People** means a signed-in person, through the portal, the command line or any other
client. What they are allowed is decided by [access](../identity/access.md); a client's
credential and [client class](callers.md#client-sign-in) can only narrow it (such as refusing
acts that need [fresh proof](../web/sign-in.md#fresh-proof), or applying
[MCP limits](clients.md#mcp)).

## Who owns what

A contract is how the outside finds something. It is not an area and owns no rule. Each
collection and each operation kind has **one owner**, which defines it, decides who sees it
and carries it out. The owner is an area, except where the subject is a process or a
platform's transport: those belong to the shared runtime. A contract may gather collections
of several owners; a collection is never shared by two.

| contract | collections | operation kinds | owner |
|---|---|---|---|
| `graph` | `threads`, `claims`, `situations`, `holdings`, [`offers`](../web/cards.md#offers) | none | memory |
| | `lessons`, read by the operator | none | memory |
| | `messages`, `rooms` as a reader sees them, [`drafts`](../web/cards.md#drafts) | none | conversation |
| `intake` | | `message`, `pick`, `approval` | conversation |
| | | `stop`, `dispute`, `forget`, `correction` | memory |
| | | `name_own_face`, `refuse_name` and `remove_reference`, what a person says of [their own face](../media/recognition.md#where-references-come-from) | media |
| | | `save_place`, `rename_place`, `remove_place`: a [saved place](../location/README.md#place-resolution) of a unit | location |
| | `unplaced-events` | `event`, `woken_utterance`, `roster_observation`, `reading` from a source | the source's area |
| `presence` | `positions`, `stays`, `trips`, `places`, `times-together`, [`statistics`](../location/README.md#the-map-read) | none | location |
| | `activity` | none | people |
| `files` | `documents`, with their `revisions` as a sub-collection | `publish`, `revise`, `restore`, `archive`, `delete` | documents |
| | `exports`, what the computer made | none | computer |
| | `attachments`, the [files people sent](../media/custody.md#files-people-sent) in rooms | none | media |
| | `media`, the pictures and videos, with the `marks` on a picture as its sub-collection, and what Nora generated; the bytes of one, and those a person [sends in](../web/chat.md#pictures-files-and-voice), under their [blob key](conventions.md#paths-and-methods); a person's own [`references`](../media/recognition.md#where-references-come-from), read by them alone | none | media |
| `management` | `identities`, `accounts`, `links`, [`proofs`](../web/sign-in.md#passkeys-and-the-second-factor), `sessions`, [`client-sign-ins`](callers.md#client-sign-in), `rooms`, with their `members` as a sub-collection, `resources`, `statements`, `subjects`, `people`, `changes`, [`settings`](../system/settings.md), [`doctrine-layers`, `configuration-changes`](../web/control-panel.md#behaviour), [`connections`](../system/connections.md), [`set-up-steps`](../system/connections.md#set-up-from-nothing), [`instances`](../web/control-panel.md#the-area) | `register`, `profile`, `set_nickname`, `mark_agent`, `unmark_agent`, [`await_account`, `claim_account`](../identity/linking.md#the-first-account), [`link_code`](../identity/linking.md#carrying-a-code), `link`, `approve_link`, `refuse_link`, `unlink`, `grant`, `retract`, `suspend`, `rename_room`, `end_session`, `add_proof`, `remove_proof`, [`turn_off_recognition`, `turn_on_recognition`](../media/recognition.md#boundaries), [`acknowledge_recognition`](../media/consent.md#whose-yes-it-takes), [`turn_off_social_reading`, `turn_on_social_reading`](../identity/identity.md#social-consent), [`turn_on_feature`, `turn_off_feature`](../web/control-panel.md#behaviour), [`set_setting`, `unset_setting`](../system/settings.md#a-change) for any other setting, [`put_aside_step`, `take_up_step`](../system/connections.md#set-up-from-nothing), [`add_unit`, `add_space`, `add_room`, `change_resource`, `move_resource`, `remove_resource`, `restore_resource`](../identity/resources.md#added-and-discovered), [`give_credential`, `accept_account`, `leave_connecting`, `pause_connection`, `resume_connection`, `disconnect`](../system/connections.md), [`relink`](../platform/whatsapp.md#linking-again) | people |
| | [`passes`, `pass-counts`, `usage`, `prices`](../web/control-panel.md#what-she-did-and-used), what she did, what it took and what a model costs | [`set_price`, `unset_price`](../web/control-panel.md#what-she-did-and-used) | the shared runtime |
| | [`notified-devices`](../web/chat.md#notifications), each read by its person alone | `add_notified_device`, `renew_notified_device`, `remove_notified_device` | conversation |
| `system` | `health`, with the `interruptions` of a part as its sub-collection, `installations`, `setups`, `tools`, `skills`, `queues`; [`own-credentials`](../system/connections.md#credentials), what the process of one connection is handed, on the private door alone; `page-faults` and `page-visits`, only [reported](conventions.md#paths-and-methods) | `reload`, `pause`, `resume`, `maintain`, `clear_halt` | the shared runtime |
| `platform` | `own-accounts`, Nora's on the platform; `rooms`, `members`; `activity`, who is online or in a voice room | `send`, `edit`, `react`, `withdraw`, `poll`, `vote`, `show_typing`, `relink`, [`operate`](../platform/administration.md) | the shared runtime |
| `sources` | `posts` and their `comments`; `profiles`, `stories`, `mentions`, `follow-requests` | [`engage`, `relate`, `publish`](../social/actions.md#risk-tiers-and-canonical-tool-surface) | social |
| | `places` and `memberships` at the position provider | `refresh`, a position | location |
| `voice` | `connections`, at the controller; `venue-sessions` | `join`, `leave`, `say`, `play` and `stop` one sound, `pause`, `resume`, `set_volume` | voice |
| | `call-offers`, what a call is for whoever may start one; `calls`, a person's [live call](../voice/live-call.md#parts), at the public door and at the call host; `live-passes`, the main process's end of one, for the call host alone; each is one line that is open while the call lasts | none | voice |
| | `lists`, one for each player | `add`, `go_past`, `put_next`, `remove`, `clear`, `pause`, `resume`, `set_volume`; `playback_event`, from the controller | voice |
| `music` | `lists`, one for a unit; `songs`, with their loudness; the sound of a song on the caller's list, under its [blob key](conventions.md#paths-and-methods) | `add`, `go_past`, `pause`, `resume`, `put_next`, `remove`, `play_on` a device, `stop_on` it, `report` | music |
| `computer` | `terminals`, `files` | `run`, `write`, `edit`, `import`, `browse`; `cancel`, which ends a command or a browser | computer |

A name in code type is the word the path, the notices, the queries and the operations use, by
the [rules for names](conventions.md#names). The [contract document](conventions.md#versions)
holds each one's shape.

## Reading

- Attachments, exports and documents are read for one room by its id in `management`. A room the
  caller may not view answers as one that does not exist.
- For a person, `graph` and `presence` are read under the [query
  engine](../cognition/query-engine.md#authority)'s member and subject authorities. A lesson is read by
  the operator, under the operator authority, one unit at a time, with the revision a correction must name.
- A thread is one of Nora's own [presentations](../cognition/graph.md#presentations),
  so it is a resource of `graph`. A page is not.
- **Holdings** are what Nora holds: the items and aggregates her beliefs stand on, what was said,
  shared, seen or counted, and her claims and intentions. A row is in them only when the member
  authority admits it, and a line between two rows only when both ends are admitted: nothing new
  decides who sees a row. What people said in a direct room reaches its holder as a row whose words
  stay in that room, and the answer says so, apart from words not sent.
- **Holdings are listed, to draw them over time**: those of a window, or all that are open. A row's
  shape says what it is, in one word of a closed set and never a table's name, when, who said or
  did it, whose, where and what it rests on, and carries no words; the words are read by id.
- **Holdings are queried, to find and follow them**, by [retrieval](../cognition/retrieval.md): from
  `words`, holdings named by id, or both, in one unit. It walks the graph's
  [edges](../cognition/graph.md#rows-edges-and-two-axes) as far as they are admitted, the nearest first.
  Derived rows come before single items: claims, intentions, exchanges and, in a query alone, the
  entities that rows are about. Each comes with its words by the rule above, its basis, what is inferred
  also with confidence and reasoning, and the way that led to it, which passes only through rows this
  read may give. The answer says whether all was looked through or which bound stopped it. A query from a
  row it gave walks on from there, so search, lineage and neighbourhood are one read.
- **Situations** are the unit's [situations](../cognition/claims.md#situations) that have not ended,
  what people owe each other among them, under the member authority: listed without the
  [quiet](../cognition/claims.md#how-a-claim-ends) ones, or queried by `words` or an entity, which finds
  those too. Each tells its words and [label](../cognition/claims.md#the-label), its sort, its span or
  due day, who owes it to whom, its confidence, the open intentions joined to it and the ids of its
  evidence, and has the same id in *holdings*, where a query leads back to its sources. *Claims* are
  another read: the caller's own profile, under the subject authority. Someone else's facts, traits and
  guesses are in none of the three.
- **What is kept back leaves no trace in them.** The authority, and for an MCP client [what may
  leave](clients.md#mcp), narrow rows and evidence before any is ranked, counted, given a place or
  called complete. What is kept back is never told as unknown, takes no place, and never leaves a page
  short with a cursor to more. Where clearance fails the answer is *unavailable*; another failed read
  makes it [partial with its cause, or unavailable](../cognition/query-engine.md#more-is-not-unread);
  never empty or zero.
- **A holding says something by itself, or it is no row.** One that only holds another is told
  as that one: a conversation of a single message as the message, a message that is only a picture
  as the picture. Lines to it lead there, and its id answers with the other, still admitted by
  itself. What says nothing, such as a message taken back or a count of no answers, is left out; a
  removal stays, so that a reader knows words it holds are gone. The words of a row about messages,
  such as a conversation, a reaction or an edit, are read from those messages under the same rule,
  and a conversation carries the title of the newest live claim about it that the reader may see.
  What a message was sent with is told beside its words, by its kind and what it shows, never by the
  marker Nora reads it by. What is stored, and what Nora herself reads, stays as it is.
- **The unit bounds the whole answer.** What someone wrote or owns is found in the unit it belongs to,
  and is not a way to see it from another.
- A person's position is returned by one read only, the [map read](../location/README.md#the-map-read).
  A saved place's own point is returned with it.
- *Places* are those people saved for the units the caller belongs to, and the provider's of
  the circles the caller shares now. Any other does not exist for them, in the list, by its id or
  in what an operation answers. An operation changes a unit's place alone, never the provider's,
  which is no such place to it.
- In `system`, a person's *health* is what Nora [recorded of each of her
  parts](../web/status.md) that is switched on: whether it works, since when it does not, and
  what was interrupted before. It is told from readings of the source itself, never from people's
  accounts. A state that began longer ago than the list looks back has no beginning there, and its
  interruption has. Whoever holds a management action anywhere in the instance reads all of it, each
  the same; any other person signed in reads [less of it](../web/status.md#who-sees-what) in the same
  shape: what they are not shown is empty, a part not shown does not exist, and of interruptions they
  find nothing. The operator's is measured in the process that is asked, at the moment it is asked.
- In `system`, *tools* and *skills* are what [people read of
  her](../agent/skills.md#what-people-read-of-her): the tools switched on here and the authored
  skills, the same for every person signed in, and with a unit the skills she learned there that
  this person may see.
- *Installations* has one item, what this instance offers and allows, such as the zone its days are
  in, how far back the map goes and what may be [sent in](../web/chat.md#pictures-files-and-voice).
  What is switched off is empty. It names the web app's [features](../web/control-panel.md#behaviour)
  that are on and, the one part that differs between people, the [other
  agents](../web/control-panel.md#the-area) the asker may be led to. It names no setting, inner host
  or version, and never says whether a credential is there. Ways to sign in are read before anybody
  is signed in, so they are a [sign-in step](conventions.md#paths-and-methods) and not here.
- For an [MCP client](clients.md#mcp), reads are closed unless opened and follow non-private
  views. In `graph`: everything but `messages`, which are the person's own private chats; its `rooms`
  tell the ids and units the other reads are asked by. In `system`: only the everyone-signed-in view
  of `health` (no administrator reasons, no `interruptions`, neither the location nor the online-activity
  part), `installations` without other agents, `tools`, and `skills` (authored, and those learned
  within the person's clearance and the MCP limits: none that rests on an internal row, as her deeds
  are); `setups`, `queues`, `own-credentials` and process-changing operations stay closed. In `files`:
  only metadata-stripped copies, never original video ([custody](../media/custody.md)), of `attachments`
  the list and not the file, of `media` what was sent in shared rooms; `references` stay person-only
  and picture `marks` browser-session-only ([recognition](../media/recognition.md#where-references-come-from)).
  In `music`: the list without which device is playing, never song audio, and list operations alone
  where granted (`play_on`, `stop_on` and `report` stay closed).
- *Setups* has one item, for whoever holds a management action on the instance: what is
  still [missing](../system/connections.md#set-up-from-nothing), which optional parts are on, the host facts that may be
  told, and the version that runs. *Connections* are read by whoever may manage credentials and *settings*,
  *doctrine layers*, *passes*, *pass counts*, *usage* and *prices* by whoever may manage settings. *Configuration changes*
  are read by both, each only those they could make: of settings and prices with manage settings, of connections with manage
  credentials, and nothing tells that there are others. A *doctrine layer* tells which version
  of it runs and nothing of what it says; a *configuration change* tells what was changed, when, by whom and how it ended,
  and of a setting or a price from what to what. None names a credential, and to anybody else each reads as
  nothing found.
- In `system`, *page faults* are told and never read: a page of the web app says that it broke,
  in closed lists and numbers with no room for anyone's words. The door keeps none, and passes them,
  without who sent them or from where, to the error service her own errors go to, only where the
  operator switched that on. *Page visits*, how long a page took, are told alike and go among the door's own
  traces where that is switched on.
- In `management`, *identities* are the caller and [whom they
  see](../identity/access.md#who-sees-whom), each with how that person chose to be drawn, which
  *profile* changes for its own holder alone. *Rooms* are the group rooms the caller may view, all of
  them or those where they see one person, and a room's *members* the people on its member list, told
  with the time that list was last seen whole. Where no such time is known the page is not complete,
  so nobody is taken to have left. *Resources* are those within the caller's [management
  reach](../identity/access.md#reading-access): whoever is allowed a management action there reads
  them, and whoever may manage rooms there also how each is set, what waits for a sign from inside
  and what was taken away. *Statements* are those standing on one of them, read by holders of manage
  grants or delegate there. *Subjects* are their holders within one resource and what *resources*
  shows beneath it, parent by parent, each with every statement of theirs there that the same rule
  shows: a page counts holders and never cuts one. *People* are those within the same bounds, whether
  they hold anything or not. *Changes* are the statements given and taken back on one resource, or
  within it, newest first, for whoever reads its statements. [Reading
  access](../identity/access.md#reading-access) says who is among all these and what is told. *Links*
  are the link requests still open between an account of the caller's and another: each holder sees
  both accounts as they are [shown](../identity/linking.md#in-the-portal), what the link would do, who
  has approved and until when. Nobody else is told there is one.
- *Register* makes an identity of its own of one account that a room's member list shows, for whoever
  manages members in that room. An account not on that list reads as none, also where Nora knows it from elsewhere.
- *Suspend* is the [operator's at the host](../identity/access.md#scoped-authority) alone, on the
  private door: no statement gives it to anybody, and the public door does not know the kind.
- *Grant* writes one statement, an allow or a deny, for one subject on one resource, and
  *retract* takes back what somebody wrote of it, a management action included. Once an allow was
  taken back, the answer names each asked action that something still allows, and not what or where.
  That, and the revision for the next change, is told once: sent again or read back, an operation
  answers its outcome and reason alone. The [notice](conventions.md#live-changes) of a changed
  statement goes only to those who may read such a statement there, when it is written.

## Telling Nora something

Everything a person does that Nora should know of is one `intake` operation that records an
[item](../cognition/graph.md#five-kinds) as theirs: a message, a pick, a stop, an approved draft, a
dispute, a request to forget. Where code can settle it, such as a
[stop](../web/threads.md#what-a-person-can-do), it has taken effect when the operation completes.
Where it needs meaning, the operation is complete once the record is durable; Nora takes it up, and
what she does about it is read where it lands, never from the operation.

- **One way in, not one handler.** The door establishes the caller and hands the
  operation to the area that owns its kind. That area recognises a repeat, records it and
  carries it out; `intake` keeps [no record of its own](conventions.md#operations).
- **Files go before the message.** Their bytes are sent to `files`, and the `message`
  operation names them by key ([pictures, files and
  voice](../web/chat.md#pictures-files-and-voice)).
- A bridge and a collector use the same contract. An event may also reach it over the
  durable queue; the route changes how surely it arrives, never what it means.
- What another system sent is translated into Nora's own typed event before it is
  submitted. Its native shape goes no further than the process that received it.
- A caller may submit only the kinds it is registered or granted for. A person submits only as
  themselves. Each operation kind declares whether an [MCP client](clients.md#mcp) may be
  granted it; silence means no, and `message`, `approval`, `pick`, `forget`, `correction`,
  `name_own_face`, `refuse_name`, `remove_reference` and all of `management` stay closed to MCP.
  Marked [chat administration](../identity/administration.md#where-it-is-asked) is never carried
  out from the portal room. A [service](callers.md#her-services) submits only events of its own source
  and never a person's kind: its event names the platform account that acted, and Nora resolves who
  that is. A correction is the operator's alone: it retires a [lesson](../cognition/learning.md), and
  is recorded as theirs.
- An event of an admitted source that cannot be placed is recorded as unplaced, never dropped and
  never guessed into a room. What comes from any other source is refused and recorded nowhere, as an
  utterance from a [guild with no voice room](../voice/README.md#the-room-it-is-bound-to) is.

## Between Nora's own parts

`platform`, `sources`, `voice` and `computer` connect Nora's own processes; a person reaches only
their [venue](#sound) part of `voice` and their own [live call](../voice/live-call.md#parts). They follow
the same conventions, so a bridge in any language is checked by the same suite. No contract calls back
up: a bridge never reads the graph, and what it needs arrives in the operation it was given.

- **Each says beforehand what it does not offer.** A bridge whose platform has no votes lists
  `vote` as *unsupported* in its document, so Nora offers none there.
- **Each serves `system` for itself**: its health, its queues and what is set aside. Whether it lives
  and is ready stays at the root, for the deployment.
- On `platform`, *complete* rests on the platform's own answer that it took it. The
  [act](../cognition/acts.md) counts, and is shown to a person, only once observe has recorded it.
- `show_typing` is a [report](conventions.md#operations) of where Nora is now: only the latest is kept, in memory.
- **A bridge and a reader know no id of Nora's.** What they read is named by the platform's own
  word, so it is asked for by a [query](conventions.md#paths-and-methods), and an operation names
  the same way, in its body, what it is about. So the `comments` of a post are a query of their own,
  and never lie below the post in a path.
- A social write passes the [action boundary](../social/actions.md), which checks it again for
  itself. **Every social write goes through the social writer**, the public reply included, so one
  halt and one count hold for the account. While a halt stands each answers *rejected* with the
  halt as its reason. It is read in the writer's health, and the operator clears it there, through
  `system`. A message in a room is no social write and goes on.
- Reading back an *uncertain* social write asks the platform whether the state it wanted holds.
- The computer's file bytes and what a command wrote are read under their [blob
  key](conventions.md#paths-and-methods); a browser is a stream that `browse` opens.
- **The admission projection is not in the API.** It is a file the publisher leaves for each
  bridge, because a bridge has to know who is admitted while Nora is away.
- **What turns one input into one output and keeps nothing**, such as speech to text, the embedder or
  the face recogniser, is a model behind an adapter, not a part of the API. So is all software Nora
  runs but did not write. Each keeps the protocol its kind has.
- **What a platform sends to an address of ours**, a webhook or the call that wakes a stopped
  Nora, speaks the sender's protocol up to the process that takes it.

## Sound

- A controller tells the process that owns its connection what happened, such as a track that ended, as
  a `playback_event` carrying the event's own identity, the playback and the [connection's
  generation](../voice/README.md#the-controller). It is applied once, however often it is sent.
- A [player](../voice/music.md) has the same words as the [group's music](../web/music.md) for the
  same things, and is another player with a list of its own.
- Words the wake gate heard are an `intake` operation of the wake gate's, a [woken
  utterance](../voice/README.md#hearing), which voice places and records. It is never a `message`: that
  names no sender, because its caller is the sender, and a service is never a person.
- A live stream of sound, like the computer's browser connection, is opened by an operation and
  belongs to the caller that opened it. Its frames are its own, and it ends when the caller's access does.
- A person may join and leave a venue they may view, send their own microphone and hear the rest. They
  hold none of a controller's operations.

Building, deploying and restarting Nora belong to the deployment, never to the API.

A new subject joins the contract it fits. A new contract is a change to these tables.
