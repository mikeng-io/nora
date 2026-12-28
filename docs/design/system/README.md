---
class: design
subject: "the whole system: the processes Nora is made of, the stores they share and how they connect"
owns:
  - main process: "the one process that takes in events, runs both loops and delivers; called Nora wherever no other process is meant"
  - instance: "one agent, whole: a name, a character, accounts, people, groups, settings and memory, with processes and a database that no other agent uses"
  - installation: "what runs on one host: one instance, or several side by side"
  - optional part: "a process an instance may leave out, whose absence removes a capability or makes its reads unavailable and never stops the rest"
area: system
links:
  - {to: docs/design/cognition/README.md, rel: uses}
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/api/README.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
  - {to: docs/operations/exposure.md, rel: uses}
---

# System

Nora is one mind in one process, with everything that needs its own credentials, its own
runtime or its own trust kept in a process beside it. This page is the map: which
processes there are, what each holds, and what passes between them. How she thinks is
[cognition](../cognition/README.md); every part below links the bundle that defines it. How she is set up is
[settings](settings.md), and what she is connected to is [connections](connections.md).

```mermaid
flowchart TB
    accTitle: The processes and stores of Nora
    accDescr: People reach Nora through chat platforms, a voice channel and the portal. A bridge per platform hands events to the main process, through a queue or through the private door of her API. The portal calls the public door, a separate process. The main process, the public door, the collector and analytics share one PostgreSQL database. The main process calls models, the computer, the web reader and helpers for embedding, speech and faces. The public door asks the face recogniser about a picture somebody opened, and passes a live call's sound and pictures to the call host, which calls the main process and a speech model.

    People(["People"]) --> Platforms["Chat platforms"]
    People --> Portal["Portal<br>in the browser"]
    People --> VoiceRoom["Voice channel"]

    Platforms <--> Bridges["Bridges<br>one per platform"]
    VoiceRoom <--> Audio["Audio controller,<br>wake gate, speech to text"]
    Portal <--> Door["Public door<br>of Nora's API"]

    Bridges -->|"events, by queue or intake"| Nora["Main process<br>ingest, engagement loop,<br>reflection loop, delivery"]
    Nora -->|"acts"| Bridges
    Audio <--> Nora
    Door <-->|"a call's sound and pictures"| CallHost["Call host"]
    CallHost <--> Nora
    CallHost <--> Speech["Speech model"]

    Nora <--> DB[("PostgreSQL<br>record, Cognitive Graph,<br>operations")]
    Door <--> DB
    Nora <--> Objects[("Object store<br>media and files")]
    Door --> Objects
    Door -.->|"current circles"| Collector
    Nora -.->|"current circles"| Collector
    Door <--> Ory["Identity services"]
    Nora <--> Ory

    Collector["Position collector"] --> DB
    Analytics["Analytics"] <--> DB

    Nora --> Models["Model endpoints"]
    Nora --> Helpers["Embedder,<br>face recogniser"]
    Door -->|"faces in an opened picture"| Helpers
    Nora --> Reader["Web reader"]
    Nora --> Computer["Computer<br>untrusted machine"]
```

## Processes

| process | is responsible for | defined in |
|---|---|---|
| **main process** | taking in events, both loops, tools, delivery, and the private door of her API | [cognition](../cognition/README.md), [agent](../agent/README.md) |
| **bridge**, one per platform | one platform account: its session, its traffic, its media until handed over | [platform](../platform/README.md) |
| **Telegram receiver**, only where nothing runs between messages | recording what Telegram posts, and starting the main process for it | [telegram](../platform/telegram.md#where-nothing-runs-between-messages) |
| **projection publisher** | the read-only copy of who and where is admitted, which every bridge checks before it captures | [platform](../platform/README.md#inbound) |
| **public door** | Nora's API for people: sign-in, reads, operations and change notices | [callers](../api/callers.md#two-doors-one-api) |
| **portal** | the pages, running wholly in the browser as a caller of the public door | [web](../web/README.md) |
| **file server** | sending the portal's files and passing its calls on to the public door, from a network where it reaches nothing else | [web](../web/README.md#parts) |
| **identity services** | sessions and credentials, who may do what, and client sign-ins | [identity](../identity/README.md), [sign-in](../web/sign-in.md) |
| **position collector** | reading where people are, as the only holder of that provider's credentials | [presence](../presence/README.md) |
| **social writer** | the one way to a like or another act on a social network: its own allowlist, ceilings and halt, kept through restarts; the platform's bridge performs it | [social actions](../social/actions.md) |
| **analytics** | folding what was recorded into counts and baselines that can be recomputed | [observation](../cognition/observation.md#aggregates) |
| **audio controller**, **wake gate**, **speech to text** | the voice connection and its sound; hearing the wake phrase; turning one woken utterance into text | [voice](../voice/README.md) |
| **call host** | the sound and the camera's pictures of a [live call](../voice/live-call.md#parts), between its page and a model that hears and speaks | [live call](../voice/live-call.md) |
| **computer** | commands, files and a browser for content nobody vouches for | [computer](../computer/README.md) |
| **web reader** | fetching a public page, with no way out but the outbound gateway | [public web](../social/public-web.md) |
| **embedder**, **face recogniser** | turning text or a picture into numbers, holding nothing between calls | [retrieval](../cognition/retrieval.md), [recognition](../media/recognition.md) |

The models she thinks with, the chat platforms and the search and map providers are
outside the system. Which of them an instance uses is a [setting](settings.md) or a
[connection](connections.md) of it.

## Instances

An **instance** is one agent, whole. An **installation** is what runs on one host: one instance,
or several side by side. Everything else on this page describes one instance.

| each instance has its own | the instances of an installation share |
|---|---|
| name, address and [character](../agent/doctrine.md#placement-by-source-of-truth-not-topic) | the release they run |
| main process, public door and bridges | the servers of PostgreSQL, the queue and the object store |
| database, bucket and part of the queue, which only its own processes can open | the helpers that keep nothing between calls: embedder, face recogniser, speech to text, web reader, outbound gateway |
| [connections](connections.md) with their credentials, and [settings](settings.md) | law and practice, which no instance may loosen |
| people, access, groups and memory, and the identity services that keep them | |
| [optional parts](#required-and-optional) that hold an account or keep something, where it has them | |

- **What one holds, no other can read.** Each database, each bucket and each part of the
  queue opens for its own users and refuses every other. So no row says whose it is, and no query can return another agent's memory.
- **A person is known to each by itself**, signs in to each and is let in by each. Suspending somebody,
  or linking two of their accounts, at one agent says nothing to another.
- **Two agents may be in one server, and in one channel.** Each has its own account there, and its own
  room for the channel with its own access, settings and memory. What an agent says
  [wakes no other](../identity/registration.md#bots-and-agents).
- **No instance's process reaches another's.** Each has a network of its own for its identity services and its private
  door, and nothing shared stands on it. A shared server or helper is met on a further network for each instance that holds only it
  and the processes that call it, so it reaches none of what is unguarded inside. One that is taken over still sees and can falsify what every
  instance hands it, so an instance may have its own.
- **A shared server can be full for all.** One agent's backlog or load can then hold up another's, which is the price of
  sharing. What each takes is measured by itself.
- **An account belongs to one instance.** Nothing looks across two databases, so an account given to two is
  noticed only where the platform tells its bridge of a second reader.
- **A name chooses the instance**, as a named profile does in other command lines. Every command takes one,
  at the host and [from elsewhere](../api/callers.md#the-command-line); without one it means the default instance.
- **Each has an address of its own, on a host name of its own.** A port is not enough, because a browser gives
  a cookie to every port of a host. A session or a token of one is nobody at another: its cookies
  name the host alone, a cookie set for the domain above it is not read, and a passkey is made for that host and not for the domain above it.
- **What one needs is the same everywhere**: a database, a bucket, a part of a queue, identity services, an address and its
  inside secrets. How they are made is the deployment's: containers on one host, a stack of a cloud.
- **So one is added where Nora is deployed, by one command of that deployment**, which prints its [set-up
  link](connections.md#set-up-from-nothing). No door can do it, for whoever starts processes controls the host, and a page would
  have to know every deployment.
- **The first agent is made ready once, by a command of its own, before another may be added.** Alone it may open every
  part of the shared servers; beside another it has users of its own like the rest. That change only goes forward and may be
  stopped anywhere. Adding, stopping or deleting one never stops or changes an agent that runs.
- **All run one release**, and each brings its own database up to it.
- **Taking one away stops it.** Deleting what it holds is a second act, which names it.

## Stores

| store | holds | who uses it |
|---|---|---|
| **PostgreSQL** | the record of what happened, the [Cognitive Graph](../cognition/storage.md), access, documents, jobs and operations | the main process, the public door, the collector and analytics; a bridge only to record its own [acts](../platform/README.md#outbound) and to check what each one answers |
| **master key** | the key that opens the [credentials](connections.md#credentials) PostgreSQL holds sealed | the main process alone |
| **object store** | the bytes of media and files, named by their hash | the main process and the public door |
| **queue** | events a bridge has captured and Nora has not finished with | bridges write it, the main process reads it |
| **a bridge's journal** | events captured and not yet handed over, and the platform session | that bridge alone |
| **the computer's workspaces** | files a scope's work leaves for its next turn | the computer alone |

PostgreSQL and the object store cannot be rebuilt, so they are backed up together. The queue
and the journals hold what is on its way to PostgreSQL, and search indexes and counts are
rebuilt from it. The master key is backed up apart from both. The identity services keep sessions, credentials and permissions in
databases of their own on the same server.

**The database holds one memory, the graph.** Tables of an earlier model of memory are no part of Nora: no process writes them and nothing
new reads them. They are removed once a verified backup holds them, and a replay of the time before the graph goes with them.

## How a message becomes an answer

1. A **bridge** receives it, checks the room and sender against the admission projection,
   writes it to its journal and hands it over.
2. The **main process** records it, with who said it and in which room, and records the
   work it owes in the same step.
3. The **engagement loop** starts a fresh pass from the graph. It answers, acts or stays
   silent, and the guards run on whatever leaves.
4. The reply is an act: the bridge performs it once and says whether it is confirmed.
5. Later the **reflection loop** reads what happened, revises what Nora believes and
   settles what she had promised.

Not everything begins with a message. At a rhythm of her own Nora also
[looks around](../cognition/reflection.md#looking-around) with what she wants, and what she then decides to do
takes the same path from step 3.

A message written in the portal takes the same path from step 2: the public door records it
with the turn it is owed, and the main process answers it. In a [live call](../voice/live-call.md#parts)
the public door passes sound and pictures to the call host, which asks the main process for all that is
known, looked up, guarded and recorded.

## Rules between processes

- **One writer for one mind.** Only the main process runs the loops. Other processes add
  what they observed or what a person did; none of them writes what Nora believes.
- **Stored, not called.** What passes between the main process and the public door, the
  collector or analytics is in the database, so each can stop without the others. The
  public door and the main process never call each other; a live call's sound and
  pictures, which cannot be stored first, go from the door to the call host. The main process may ask the
  collector to read now; the position still arrives through the database. The one thing
  read from the collector directly, by both, is who shares a location circle at this moment,
  which is never stored as current and is unavailable while the collector is down.
- **A session has one holder.** A chat account's session is held by its bridge, a voice
  connection by the audio controller, a live call's line to its model by the call host, and only the collector reads the position provider.
  No credential of Nora's enters the computer.
- **Untrusted work runs apart.** Commands, scripts and browsed pages run in the computer,
  and a page Nora is asked to read is fetched by the web reader. Neither can reach her
  stores. An address the main process opens itself, for a picture or a link preview, may
  only be a public one.
- **One door faces the internet.** People come in through the public door, behind the file
  server that sends them the pages. The private
  door, the stores and the helpers are reachable only inside the instance's own network
  ([exposure](../../operations/exposure.md)).

## Required and optional

The main process, PostgreSQL and the identity services are what makes a Nora. With these alone she
runs, connected to nothing, until somebody [sets her up](connections.md#set-up-from-nothing). People then
reach her through the public door or a bridge. A bridge needs the projection publisher and, unless it
hands over by `intake`, the queue. The rest are **optional parts**.

| left out | what follows |
|---|---|
| a platform's bridge, or its [connection](connections.md) | she is not on that platform |
| the public door, the portal and its file server | she is met only in chat |
| the collector, voice or the computer | that capability is absent, and she does not offer it |
| the call host | nobody can call her; she is written to as always |
| the web reader | pages are read through the configured search provider, or not at all |
| the embedder | search is by words, not by meaning |
| the face recogniser | she names nobody in pictures |
| the social writer | she likes nothing on a social network and answers no public mention |
| analytics | patterns over what happened are not counted |

An optional part that is installed and down is different from one left out: its reads are
unavailable, which is never the same as finding nothing.

## Why this shape

- **One mind in one process** keeps every belief and commitment under one set of admission
  rules. Splitting the loops into services would need a second owner for each.
- **Bridges apart** keep a platform's session and a voice connection alive while Nora is
  replaced, and stop one platform's failure from reaching the others.
- **The public door apart** means a flood from the internet can take down the door, never
  her conversations.
- **The database between processes, not calls,** makes every hand-over durable and leaves
  one place to read what happened.
- **A database for each instance, not a column in every table.** With a column, one forgotten filter shows
  one agent's memory to another. Apart, there is nothing to forget, and one can be backed up, moved or
  deleted alone. The price is a main process and its helpers' connections once for each agent.
