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

1. **Take its rooms and servers away**, in the web app under Manage or in `policy.toml`, and take the unit itself out
   of `policy.toml`, `identity.toml` and `config.toml`. Leave the chat with Nora's account as well: a room she is still in
   may be given back to her by somebody.
2. **Start Nora again**, so that nothing she still holds in memory writes for the unit.
3. **[Make a backup](backup-and-upgrade.md#take-a-backup).** It is the only way back, and a restore brings back
   everything of that moment, not this unit alone.

## Erase it

First count. This changes nothing, and shows no word and no name:

```bash
docker exec -it nora uv run --no-sync python -m nora units erase <key>
```

It tells per table how many rows and earlier versions there are, how many files are the unit's own and how many others
have too, and why it would refuse: the primary unit, a unit with a room or server in it, or one that a setting still
names. An installation with [a login for each process](configuration.md) gives this command the login that migrates
(`docker exec -e DATABASE_URL=…`), because no other one gets past the tables that refuse a deletion. Then:

```bash
docker exec -it nora uv run --no-sync python -m nora units erase <key> --yes
```

It asks for the key once more. Nora goes on meanwhile: each step is a small transaction. Stop it whenever you like and
repeat the command; it goes on from what is left. At the end it counts again, and says `nothing of the unit is left`
only when that count is zero; otherwise it says what is still there and fails. A file somebody sent within the last
hour is kept that long, so repeat the command later when it says so.

500,000 rows with 800,000 earlier versions took three minutes on a laptop, and no single step longer than about two
seconds.

## What stays in the database and the queue

| what | why |
|---|---|
| a message somebody also has in another unit, a picture or document that another unit has too | it is theirs |
| what a person is by themselves: name, accounts, look, consent, faces they refused | it is no unit's |
| that calls of models were made, when and what they cost, without the unit | the sums of the installation |
| who changed what kind of thing and when, without what and where | it stays known that something was changed |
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
  until then the unit is not gone.
