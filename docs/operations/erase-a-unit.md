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
2. **Start Nora again**, so that nothing she still holds in memory writes for the unit, and the database learns what left
   `policy.toml`.
3. **[Make a backup](backup-and-upgrade.md#take-a-backup).** It is the only way back, and a restore brings back
   everything of that moment, not this unit alone.
4. **Have Redis ready to take one more login**, for Nora's own may not delete what arrived. It is made for the erasing
   alone, while Redis runs on. The program that makes it stands in the image; in a checkout it is `scripts/nora_host.py`:

   ```bash
   mkdir -p "$HOME/nora-host"
   docker cp nora:/app/host/. "$HOME/nora-host"
   python3 "$HOME/nora-host/nora_host.py" instance eraser on > /dev/null && echo READY
   python3 "$HOME/nora-host/nora_host.py" instance eraser off
   ```

   Where it says that Redis takes no more logins as it runs, Redis has to be started anew once, and never again for this.
   The program has made ready what that start reads. Write `NORA_ADDED_AGENTS=1` into the `.env` beside
   `docker-compose.yml`. Where [Redis still lacks its loading rights](bridge-operations.md#before-redis-first-starts-with-its-loading-rights),
   follow that step, whose last command starts it anew. Everywhere else:

   ```bash
   bash
   set -euo pipefail
   cd "$HOME/workspace/nora"
   exec 9>>/tmp/nora-deploy.lock
   flock -w 900 9
   docker compose up -d --no-deps redis
   exit
   ```

   Redis keeps what it holds, and the bridges what arrives in those seconds. Then repeat the first four lines.

**A Discord server in which another unit has or had a room too:** this command erases neither of the two, and names the
server. What Nora keeps of a server says no unit, so nobody can tell whose it is.

## Try it on a copy first

**No unit is erased for real before this has ended well.** It runs the whole command against the backup you just made, in a
database server of its own without a network. The copy has an empty folder for files and no queue, so no file and no
arrival can go: how many there are, only the count below tells. It needs as much free disk as the database.

```bash
bash
set -euo pipefail
umask 077
BACKUP="$HOME/backups/nora-20260101T000000Z"   # the set you just made
UNIT="<key>"
OTHER="<the key of a unit that stays>"
cd "$HOME/workspace/nora"
TRIAL="$HOME/nora-trial"
mkdir "$TRIAL"
cp -p config.toml identity.toml policy.toml "$TRIAL/"
awk '/^\[/ {part = $1}
  part == "[store]" && /^data_dir *=/ {$0 = "data_dir = \"/tmp/trial\""}
  part == "[media.rustfs]" && /^enabled *=/ {$0 = "enabled = false"}
  {print}' config.toml > "$TRIAL/config.toml"
docker run -d --name nora-trial --network none --shm-size 1g -e POSTGRES_USER=nora -e POSTGRES_DB=nora \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" "$(docker inspect -f '{{.Config.Image}}' nora-db-1)" > /dev/null
until docker exec nora-trial pg_isready -q -h 127.0.0.1 -U nora; do sleep 1; done
docker exec -i nora-trial psql -U nora -d postgres -q < "$BACKUP/globals.sql"
scripts/restore_database.sh rehearsal --container nora-trial --dump "$BACKUP/nora.dump" < /dev/null
MEDIA_ENCRYPTION_KEY="$(openssl rand -base64 32)"
export MEDIA_ENCRYPTION_KEY
try() {
  docker run --rm "$1" --network container:nora-trial -e MEDIA_ENCRYPTION_KEY \
    -e DATABASE_URL=postgresql+asyncpg://nora:none@127.0.0.1:5432/nora \
    -v "$TRIAL/config.toml:/app/config.toml:ro" -v "$TRIAL/identity.toml:/app/identity.toml:ro" \
    -v "$TRIAL/policy.toml:/app/policy.toml:ro" "$(docker inspect -f '{{.Image}}' nora)" units erase "${@:2}"
}
try -i "$OTHER" > "$TRIAL/before" || true   # it says why that one is not erased
try -it "$UNIT" --yes
try -i "$OTHER" > "$TRIAL/after" || true
awk 'FNR == 1 {file++; counts = 1}
  /^files:/ {counts = 0}
  counts && /^  [a-z_]+: / {n = $2 + $4; if (file == 1) was[$1] = n; else is[$1] = n}
  END {for (t in was) if (is[t] + 0 < was[t]) {print "FEWER in", t, was[t], "->", is[t] + 0; fewer = 1}
    if (!was["messages:"]) {print "NOTHING COMPARED"; exit}
    if (!fewer) print "NOTHING OF THE OTHER UNIT IS MISSING"}' "$TRIAL/before" "$TRIAL/after"
```

`role "nora" already exists` is expected. It has ended well when the command says `erased:` and the last line says that nothing
of the other unit is missing. What the two counts of the other unit may do:

| in the counts | |
|---|---|
| a table with more rows, more files of its own, fewer that others have too, less that stays | right: what both had is the other's alone now |
| other sums in the first line | right: they follow from the tables |
| `FEWER in revision_blob` | right: [settings files](#what-goes-that-others-may-miss) that had both |
| `FEWER in managed_operation` or `audit_log_target` | right where somebody changed something in both, or a place of the other's became this one's: of that, where it was goes |
| `FEWER in` any other table | stop, and erase nothing |
| `refused:` or an error at the unit that goes | stop: mend what it says, make a new backup and try again |

A step
that fails closes the shell. Remove the copy afterwards, in any case:

```bash
docker rm -fv nora-trial
rm -r "$HOME/nora-trial"
```

## Erase it

In a shell of its own, have the queue's login made; its password is neither shown nor written down. Then count. This changes
nothing, and shows no word and no name:

```bash
bash
NORA_REDIS_ERASER_PASSWORD="$(python3 "$HOME/nora-host/nora_host.py" instance eraser on)"
export NORA_REDIS_ERASER_PASSWORD
docker exec -it -e NORA_REDIS_ERASER_PASSWORD nora uv run --no-sync python -m nora units erase <key>
```

It tells per table how many rows and earlier versions there are, how many files are the unit's own and how many others
have too, what stays, and why it would refuse: the primary unit, a unit with a room or server in it, one whose Discord
server another unit has or had a room in, one that a settings file still names, or a login that may not do all of it.
An installation with [a login for each process](configuration.md) gives this command the login that migrates, because no other one gets past the tables that refuse a deletion. Put its
address into the shell so that it is neither shown nor in the history, and add `-e DATABASE_URL`, without a value, to
both commands:

```bash
read -rsp "The owner's address: " DATABASE_URL && export DATABASE_URL
```

Then erase:

```bash
docker exec -it -e NORA_REDIS_ERASER_PASSWORD nora uv run --no-sync python -m nora units erase <key> --yes
```

It asks for the key once more. Nora goes on meanwhile: each step is a small transaction. Stop it whenever you like and
repeat the command; it goes on from what is left. At the end it counts again. What is still there it says, and fails.
`nothing of the unit is left in the database` it says only when that count is zero and nothing stays of which nobody can
tell whose it is. A file somebody sent within the last hour is kept that long, so repeat the command later when it says
so.

700,000 rows with 1.1 million earlier versions took four minutes on a busy laptop. No single step was longer than two
seconds, and nothing that was written meanwhile waited longer than 0.2 seconds.

Once it has said `erased:`, take the queue's login away again, and leave the shell, so that no secret stays in it. Redis runs on:

```bash
python3 "$HOME/nora-host/nora_host.py" instance eraser off
rm -r "$HOME/nora-host"
exit
```

## A room that was another unit's too

There each row is looked at by itself. It goes when it says this unit, or when it was written while this unit had the room.
That is known from what `policy.toml` said at each start, from the earlier versions of the rooms in the database and from
the rows of the room that say a unit. A right or a setting of the room is of whoever has the room now.

What nobody can tell apart stays. The command counts it and names its tables, before and at the end, and the record of the
erasing keeps those counts:

- rows without a unit from between the last record of the one unit in the room and the first one of the other;
- in every erasing, entries of the audit log that say themselves that their unit was not known;
- rows that say an id and no platform, where a room of another platform has the same id;
- rows without a unit in the tables that refuse every deletion: what her computer did, and her acts, from before each of
  them had its unit;
- what another unit's answers and notes in that room may repeat: Nora read what had been said there before. Those rows are
  the other unit's.

To be rid of those as well, erase the other unit too, or delete the rows by hand with somebody who can tell them.

## What goes that others may miss

Every entry of the audit log of the unit goes, and what the models used in it with them: the sums of tokens in that log are
smaller afterwards. What calls cost is counted beside it and stays.

Each earlier `policy.toml` that had the unit goes as a whole file. Who could be heard where at that time is then unknown for
the other units too.

## What stays in the database and the queue

| what | why |
|---|---|
| a message somebody also has in another unit, a picture or document that another unit has too | it is theirs |
| what a person is by themselves: name, accounts, look, consent, faces they refused | it is no unit's |
| that calls of models were made, when and what they cost, without the unit | the sums of the installation |
| who changed what kind of thing and when, without what and where | it stays known that something was changed |
| each `config.toml` and `identity.toml` of an earlier start that names the unit or a room of it, named as `revision_blob`, and the settings files as they were when accounts were taken over from them, named as `managed_operation` | they are everybody's |
| in the audit log, what she did in another unit while a room was that one's, without the room | it is the other unit's |
| in the audit log, an entry from before the database knew its unit | nobody can tell whose it is; it has no words, and goes by its age |
| that a reaction or a pin of another unit was about a message, without which one | it is theirs, and the message is gone |
| what somebody asked under a public Instagram post | no unit is known of it |
| in the queue, that each of its messages arrived: a key of the platform's own ids of room, message and sometimes sender, and no text | so that a bridge that sends its journal again brings none of it back |
| one operation that this key was erased, when and how many rows | so that somebody can know it later |

What another unit learned by itself stays there, also when it was said in this one too; the count tells how many
such things there are.

## What the command does not reach

- **The unit's computer.** The command prints its name and its scope. On its host, archives apart, remove it with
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
