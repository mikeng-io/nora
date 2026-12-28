---
class: operations
subject: removing a unit for good, with everything Nora holds of it
owns:
  - "erasing a unit: the host command that deletes a unit's rows, their earlier versions, its files and its queued arrivals"
links:
  - {to: docs/design/identity/resources.md, rel: uses}
  - {to: docs/operations/backup-and-upgrade.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
---

# Erase a unit

Whoever runs Nora can remove a group for good: what was said, what Nora knows from it, where its people were
while they shared that with it, its files and its settings. The people stay, with their accounts, their rights and all
that belongs to their other units. Only the host can do it; no page, tool or chat can.

## Before

1. **Take its rooms and servers away.** Where the groups are in the database, that is in the web app: Manage, the group,
   each server, with which its rooms go, and each room that lies in none. After `nora registry import` it is not enough to
   take them out of `policy.toml`, and no command of the host does it. Everywhere else take them out of `policy.toml`.
   Take the unit itself out of `policy.toml`, `identity.toml` and `config.toml` too. Leave the chat with Nora's account as
   well: somebody may give her a room back that she is still in, and what is sent from it later is kept again in the
   tables of the bridges.
2. **Start Nora again**, so that nothing she still holds in memory writes for the unit.
3. **[Make a backup](backup-and-upgrade.md#take-a-backup).** It is the only way back, and a restore brings back
   everything of that moment, not this unit alone.
4. **Give this command a login of its own for the queue.** Nora's may not delete what arrived. No release creates Redis
   anew, so this is done by hand. Where [Redis still lacks its loading rights](bridge-operations.md#before-redis-first-starts-with-its-loading-rights),
   do that step first: without it what waits is lost, or comes back later. Its last command then takes the login up as
   well. Write a new password (`openssl rand -hex 32`) into the `.env` beside `docker-compose.yml` as
   `NORA_REDIS_ERASER_PASSWORD`, with that file from the release that runs, and in the shell that step describes:

   ```bash
   grep -q "user nq-eraser" docker-compose.yml && docker compose up -d --no-deps redis
   ```

   Redis keeps what it holds, and the bridges what arrives in those seconds.

## Erase it

First count. This changes nothing, and shows no word and no name:

```bash
docker exec -it nora uv run --no-sync python -m nora units erase <key>
```

It tells per table how many rows and earlier versions there are, how many files are the unit's own and how many others
have too, what stays, and why it would refuse: the primary unit, a unit with a room or server in it, one that a settings
file still names, or a login that may not do all of it. An installation with [a login for each process](configuration.md)
gives this command the login that migrates (`-e DATABASE_URL=…`), because no other one gets past the tables that refuse
a deletion. Then, with the queue's password read from where you wrote it and not typed:

```bash
export NORA_REDIS_ERASER_PASSWORD="$(sed -n 's/^NORA_REDIS_ERASER_PASSWORD=//p' .env)"
docker exec -it -e NORA_REDIS_ERASER_PASSWORD nora uv run --no-sync python -m nora units erase <key> --yes
unset NORA_REDIS_ERASER_PASSWORD
```

It asks for the key once more. Nora goes on meanwhile: each step is a small transaction. Stop it whenever you like and
repeat the command; it goes on from what is left. At the end it counts again. What is still there it says, and fails.
`nothing of the unit is left in the database` it says only when that count is zero and nothing stays of which nobody can
tell whose it is. A file somebody sent within the last hour is kept that long, so repeat the command later when it says
so.

700,000 rows with 1.1 million earlier versions took four minutes on a busy laptop. No single step was longer than two
seconds, and nothing that was written meanwhile waited longer than 0.2 seconds.

Afterwards take the password out of `.env` and create Redis anew once more, so that nobody can delete arrivals.

## A room that was another unit's too

There each row is looked at by itself. It goes when it says this unit, or when it was written while this unit had the room.
That is known from what `policy.toml` said at each start, from the earlier versions of the rooms in the database and from
the rows of the room that say a unit. A right or a setting of the room is of whoever has the room now.

What nobody can tell apart stays. The command counts it and names its tables, before and at the end, and the entry of the
erasing keeps those counts:

- rows without a unit from between the last record of the one unit in the room and the first one of the other;
- rows that say an id and no platform, where a room of another platform has the same id;
- rows without a unit in the tables that refuse every deletion: what her computer did, and her acts, from before each of
  them had its unit;
- what another unit's answers and notes in that room may repeat: Nora read what had been said there before. Those rows are
  the other unit's.

To be rid of those as well, erase the other unit too, or delete the rows by hand with somebody who can tell them.

## What stays in the database and the queue

| what | why |
|---|---|
| a message somebody also has in another unit, a picture or document that another unit has too | it is theirs |
| what a person is by themselves: name, accounts, look, consent, faces they refused | it is no unit's |
| that calls of models were made, when and what they cost, without the unit | the sums of the installation |
| who changed what kind of thing and when, without what and where | it stays known that something was changed |
| the settings files as they were when accounts were taken over from them, named as `managed_operation` | they are everybody's |
| that a reaction or a pin of another unit was about a message, without which one | it is theirs, and the message is gone |
| what somebody asked under a public Instagram post | no unit is known of it |
| in the queue, that each of its messages arrived: a key of the platform's own ids of room, message and sometimes sender, and no text | so that a bridge that sends its journal again brings none of it back |
| one entry that this key was erased, when and how many rows | so that somebody can know it later |

What another unit learned by itself stays there, also when it was said in this one too; the count tells how many
such things there are.

## What the command does not reach

- **The unit's computer.** The command prints its name. On its host, archives apart, remove it with
  `sbx rm <name>` and then `nora-computer scope revoke <scope>`; its workspace goes with it. Its
  [archives](backup-and-upgrade.md#computer-workspaces) are files of their own: delete those named after the scope.
- **The bridges' journals and files**, under `state/bridge/`. Each holds what arrived in all rooms of its platform,
  unsorted, and is read only by the bridge. Nothing in it comes back into Nora: the queue remembers that each
  message arrived.
- **Traces and logs** in the telemetry backend, until its own retention ends.
- **What providers keep** of the calls they answered, by their own terms.
- **The chat itself.** Its messages are on everybody's phones.
- **The files of the database and the queue on the disk.** Both write over what was deleted by and by. `VACUUM FULL`
  does it at once, and stops Nora for as long as it takes.
- **Backups.** The one from before holds everything. Delete it, and older ones, once nobody will ask for the unit back;
  until then the unit is not gone. A restore leaves one more copy in the database server, `nora_before_restore_…`:
  drop that too.
