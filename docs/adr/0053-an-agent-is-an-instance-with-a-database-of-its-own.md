---
class: adr
subject: An agent is an instance with a database, a sign-in and processes of its own; one host may hold several
owns: []
---

# 0053 · An agent is an instance with a database of its own

- **Status:** proposed
- **Date:** 2026-12-28
- **Index:** none until built

## Context

Nora is one agent today. The operator wants a second one on the same host, for another purpose, with
its own name and accounts, which may sit in the same Discord server and even the same channel.

The registry has a level between the installation and its units, the *workspace*. It was meant for a group
of units under one operator, carries access statements alone, and no live statement stands on one. Of 222
tables, 111 name a unit. The table of messages names neither an account nor an agent, so two agents in one
channel would share its rows. A private chat is keyed on the person alone.

The operator asked whether each agent could be a separate configuration with a separate database in the
same PostgreSQL container, like a named profile of the AWS command line.

Three facts of the present design decide what can be shared:

- A rebuild of the grant store deletes every grant its own record does not have. Two agents on one Keto would
  each withdraw the other's access.
- Kratos holds one record for each person under an id that Nora makes, and is bound to one web origin. Nora
  suspends it, and merges two when accounts are linked. On one Kratos, either act at one agent would change
  the person at the other, whose bindings are in another database.
- The issuer is each Nora's own already, and a token names the one Nora it is for.

## Decision

1. **An instance is one agent, whole**, and replaces the workspace as the top of the resource tree.
2. **Each has its own database and database user in the shared PostgreSQL server**, and its own main process,
   public door, bridges, queue, Kratos, Keto and Hydra. No table names the instance.
3. **Each has its own address on its own host name**, and people sign in to each.
4. **Shared are** the PostgreSQL server, the release, and the helpers that keep nothing between calls.
5. **A name chooses the instance** in every command, with a default.
6. **One is added at the host by one command**, never through a door.
7. **What a bot says wakes nobody**, unless somebody registered that bot and allowed it.

## Consequences

- Isolation is the database's, not a filter's. An agent can be backed up, moved or deleted alone.
- No existing table changes for it, and a bridge goes on serving one account.
- Two agents share a channel without a special case.

**Worse**

- **Memory.** On the operator's host the main process takes about 0.53 GB, the public door 0.27 GB, the three
  identity services 0.13 GB and a Discord or Signal bridge about 0.4 GB, once for each agent.
- **Connections.** 84 of PostgreSQL's 100 are in use with one agent, 73 of them by what each agent has for
  itself. The limit has to rise before a second starts.
- **A person signs in, and adds a passkey, at each agent.**
- **Nothing sees two agents at once.** No page adds them up, and an account given to both is noticed only
  where the platform reports a second reader.
- **Adding an agent needs somebody at the host.**

## Rejected

- **One database with an instance column.** 111 tables, private chats and messages would need it, and one
  forgotten filter shows one agent's memory to another.
- **One main process for all instances.** It saves about half a gigabyte for each agent, and puts every
  agent's memory in one process and every agent's load on the others.
- **One sign-in for all.** It needs a directory of people and accounts that every agent reads and writes, and
  settles by it who may suspend whom.
- **A PostgreSQL server for each.** It costs more memory and isolates little that the database user does not.
- **Adding one from the web app.** The app would have to start containers, which is control of the host.

Reopen the shared sign-in if several agents are meant for the same people and signing in to each is what they
complain of: the issuer could then sign them in at the others, as it does for an app. Reopen the single process
if the memory of a host decides how many agents it can hold.
