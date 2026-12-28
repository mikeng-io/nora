---
class: adr
subject: An agent is an instance with a database, a sign-in and processes of its own; one host may hold several
owns: []
---

# 0053 · An agent is an instance with a database of its own

- **Status:** accepted (operator, 2026-12-28)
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
- Kratos in its open-source form [keeps no tenants apart](https://github.com/ory/kratos/discussions/3056); that comes with
  its [paid licence](https://www.ory.com/docs/self-hosted/oel). It holds one record for each person under an id that Nora makes. Nora
  suspends it, and merges two when accounts are linked. On one Kratos, either act at one agent would change
  the person at the other, whose bindings are in another database.
- The issuer is each Nora's own already, and a token names the one Nora it is for.

## Decision

1. **An instance is one agent, whole**, and replaces the workspace as the top of the resource tree.
2. **Each has its own database, with database users of its own, in the shared PostgreSQL server**, its own bucket and
   key in the shared object store, its own users and key prefix in the shared Redis, and its own main process,
   public door, bridges, Kratos, Keto and Hydra. No table names the instance.
3. **Each has its own address on its own host name**, and people sign in to each.
4. **Shared are** the servers of PostgreSQL, Redis and the object store, the release, and the helpers that keep nothing between calls.
5. **A name chooses the instance** in every command, with a default.
6. **One is added by one command of the deployment**, never through a door.
7. **What a bot or another agent says wakes nobody.**
8. **An installation is prepared for a second agent once, by a command of its own.** It gives the first agent users of
   its own and makes room on the servers. It only goes forward: each step looks at what is there, and the same command goes
   on after a stop. Adding an agent refuses until that is done, and touches no other.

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
- **A full Redis or PostgreSQL stops every agent**, since memory and connections are shared.
- **Adding an agent needs somebody at the host.**

## Rejected

- **One database with an instance column.** 111 tables, private chats and messages would need it, and one
  forgotten filter shows one agent's memory to another.
- **One main process for all instances.** It saves about half a gigabyte for each agent, and puts every
  agent's memory in one process and every agent's load on the others.
- **One sign-in for all.** It needs a directory of people and accounts that every agent reads and writes, and
  settles by it who may suspend whom.
- **A numbered Redis database for each.** Redis calls the numbers a
  [namespace](https://redis.io/docs/latest/commands/select/), and its users are held to key patterns and not to a number. So a
  prefix that each user is held to keeps two agents apart, and a number does not.
- **A Redis for each.** It would keep one agent's backlog from filling another's memory. The operator chose one
  server to run.
- **A PostgreSQL server for each.** It costs more memory and isolates little that the database user does not.
- **Preparing within the first `add`, with a way back.** Roles, the owner of the tables, two servers, a file and every
  container are no transaction. The way back had to guess where a run had stopped, and failed where a server was down.
- **Adding one from the web app.** The app would have to start containers, which is control of the host.

Reopen the shared sign-in if several agents are meant for the same people and signing in to each is what they
complain of: the issuer could then sign them in at the others, as it does for an app. Reopen the single process
if the memory of a host decides how many agents it can hold.
