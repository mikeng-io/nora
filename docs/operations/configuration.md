---
class: operations
subject: how Nora is configured, the files, keys and settings the deployment owns
owns: []
links:
  - {to: docs/design/obs/README.md, rel: uses}
---

# Configuration and credential delivery

`config.toml` carries deployment settings, `identity.toml` people, `policy.toml`
trust, and private `secret.toml` credential values. In the file backend, identity
and policy reload every three seconds after validation. Config and secrets require controlled restart or
recreation. They are not hot reloaded. See the
[contract amendment](../adr/0033-private-secrets-and-model-endpoints.md) (DEC-325).

A `policy.toml` that lists no conversation is a first set-up only, where nothing was ever
allowed. A reload to it is refused while the running policy has conversations. With a
platform on, Nora does not start on it where an earlier file listed rooms, so what waits
for her keeps waiting; a restarting publisher keeps the last confirmed rooms for a day,
then withholds the list, and is unready throughout. To stop listening somewhere, switch
that platform off.

Doctrine, dreamer content, runtime skills and every other application file come from the image;
the deploy refuses a bind mount of doctrine or dreamer content. OAuth refresh state and platform
registrations are persistent data and survive image replacement.

## Retired keys

A key that no code reads any more may stay in a `config.toml`. Nora starts, ignores
it and each load writes one warning to stderr that names it, never its value. Delete it during ordinary
configuration maintenance. The list is `REMOVED_KEYS` in
[`nora/config/common.py`](../../nora/config/common.py). Any other unknown key is refused at start.

## Public agent identity

The identity Markdown at `<doctrine.dir>/core/identity.md` owns `display_name` and
`source_repository`. The name labels both the served identity and runtime
transcripts. Change it with a restart: a live rename retains the last good
prompt until the runtime labels can change together. Machine `[agent].name`,
transport accounts, memory peers and wake triggers are separate identities and
do not change with a public rename. The former `[doctrine].display_name` setting
is one of the [retired keys](#retired-keys).
Public provenance does not reveal private instructions or prove which build runs.

## Source and schema

```toml
# secret.toml, private owner, mode 0600
[credentials]
PRIMARY_KEY = "operator-supplied-value"
NORA_BRIDGE_TOKEN = "operator-supplied-value"
```

Existing `*_env` fields remain explicit references. A present process variable wins
even when empty; an absent variable falls back to the file. Required empty values
fail without displaying values. No automatic `NORA_` prefix or global environment
mutation is used. `nora config validate` validates settings without secrets/network.
It also refuses a `[doctrine]` or `[dreamer]` `dir` that the installed version does not have.
Do not pass secret values to `nora config set` or store them in config.toml.

Local Python consumers read the sibling secret file. Container consumers receive
native environment projections. `.env` participates only in deployment paths that
load it; host precedence is process environment, then legacy `.env`, then secret.
To retire `.env` overrides, remove the corresponding assignments under the deploy
lock after backup and validation. Empty assignments remain overrides.

## Settings in the database

`[settings] source` says where the declared settings are held: `file`, the default, or
`database`. They are listed with their meaning in `nora/config/settings.py`: her main model and
how much she thinks, the time zone, the quiet before she reflects, search, voice, pictures, and
whether she reads social networks, follows positions or speaks up by herself. Every other key
stays in `config.toml`, whatever `source` says. An installation on AWS stays on `file`: its work door
refuses to start with `database`.

To move an installation:

1. On a release host, update the installed `komodo_deploy.py` first, as [below](#host-migration-and-installed-files). An older
   one refuses every release of a host whose file no longer names the settings.
2. `nora settings import` stores what `config.toml` says of each declared setting, all of them or
   none. A second import changes nothing. A setting that the file does not name stays as it is in
   the database, one from an earlier import too.
3. `nora settings compare` prints each one that differs. It ends with 0 when none does, 3 when
   some do, and 1 when it could not compare. Go on only at 0: that also finds a value stored
   earlier which the file no longer names. One that this release does not declare is reported too:
   nothing reads it, and the operation `unset_setting` takes it away once the database holds the
   settings.
4. Set `source = "database"`, take the declared settings out of the file and start again. One left
   there with the stored value does no harm. With another value the start is refused, and the
   message names the keys.

The provider and model of `[model_routes.lesson_check]`, `[model_routes.judge]`,
`[model_routes.dreamer]` and `[model_routes.vision]` are declared settings that a host may already
have in its file. With `source = "database"` what the file says of one holds until a value of it is
stored: the start logs a warning with its name, and the web app shows it as held at the host. To
change it there, run `nora settings import` and take it out of the file. Once a value is stored,
another one in the file refuses the start as for every setting, and it is set back only once the
file no longer names it.

To go back, put the settings into the file again and set `source = "file"`.

Whoever may manage settings then changes them through the API, with the `management` operations
`set_setting` and `unset_setting`. The public door has no credentials, so it records what is asked
and the running Nora checks it, stores it and answers. While she is stopped nothing is changed: a
request that she does not take within 30 seconds is never carried out, nor one that she took and
could not finish within two minutes.

A process reads them once, at its start. Nora herself looks again every second and takes up at
once whether she speaks up by herself, the one setting declared so; switched on, she begins within
`[heartbeat] tick_seconds`. A value that the running release no longer allows is logged by its name
and the default holds, or, for a setting that guards something, the value that keeps it shut. A
database that cannot be read stops the start.

A new installation has no model, and starts: Nora logs `no model is set` and answers nobody. Once both a
provider and a model are set she begins again by herself, as the same process, so nothing has to be
restarted. A model alone is enough where `[llm] base_url` names an address. She starts so only while no start on
record had a model: with stored settings that are gone, or were never imported, the start is refused.
With `source = "file"` a model is always demanded.

So restart every service after a change that counts at the next start, not Nora alone: the public door
goes by the time zone and by whether positions are on, the analytics service by the time zone, the
position collector by whether positions are on. The
collector is the one exception, and only towards off: it asks the database before each look and before
it keeps a position, so nothing more is taken once `presence.enabled` is off there, also while the
database cannot be read. Its status then reads as not working until the services are started again.
Switching it on needs that start, and the Life360 credentials in the collector's own environment:
Nora has none of them and cannot check. Without them the collector stops at its start and says so.

`nora config validate`, `nora migrate`, the checks before a release, the bridges, the Telegram
receiver and the call host read the file alone. None of them uses a declared setting, and in
`database` mode they leave out each rule that asks for one, such as that `[social.linkedin]` needs
`[social] enabled`. So a change of the file that goes against a stored setting passes there and is
refused by Nora's start. Two more things are found only there:

- where the file still has `[llm] base_url` and names no provider, the release check does not ask
  for the main model's key, because it cannot know who answers it;
- a stored value that goes against the other keys under the rules of a new release, such as a
  provider that no longer fits. The release passes its checks, and Nora stops at her start.

`nora config set` refuses a declared setting in that mode, and `unset`
takes it out of the file alone.

## Her time zone

`[cognition] timezone` is the zone Nora lives in, by its name in the tz database, such as
`Europe/London`. An unknown name there stops the start. Where the setting is left out, the
variable `TZ` of the service decides, and where that is empty or unknown, Hong Kong. So give every
service the same `TZ`, as the Compose files do.

`[analytics] tz_name` is the zone the location summaries count days and hours in. Leave it out, and
it is the zone above, also where that is held in the database. A name written there wins.

An older copy of `config.example.toml` says `UTC` in both places. That counts as chosen: take the
two lines out to follow `TZ`.

A new zone counts from the next start. Counts and days that are already stored stay cut in the old
zone, and nothing is migrated. The location summaries are the one exception: at its next start the
analytics service makes them again in the new zone, from the positions that are still kept, which
are those of the last `[presence] retention_days`.

The same holds for what Nora noted for a whole day, such as a dinner on Friday evening. It is kept
as that day's midnight in the zone of the time: Hong Kong, whatever the setting said, up to release
8.0.149. In another zone such a note then reads as an hour, or as the day before, and a later change
of it drops «evening». Tell her the day again where it matters. With Hong Kong set, nothing differs.

A repeating reminder keeps the zone it was made in, so «every day at 09:00» goes on at nine in the
old zone. Ask her to set it again.

## File access

A room or server's `persons` lists its users. Use `"*"` to allow anyone to
speak and view there. A declared channel can widen its server's listing.
`[dm] persons` registers direct rooms in the primary unit. A private chat cannot
be listed as a room: the file is refused. Incoming private messages are not yet
recorded or answered. `[admin] persons`
grants speak, view and management of people and access on the instance, plus private
conversation. It gives neither *manage settings* nor *manage credentials*: nobody holds those
until somebody grants them.
Both tables take named identity ids. File edits are the only way to write grants
in file mode.

Mark one unit with `primary = true` when the policy has several units and a
private or admin listing. A single unit becomes primary when either listing has
people and the unit is unmarked. With no mark and no such listing there is no
primary unit. Only the effective primary unit accepts `direct_tools`, a list of
tool-server names for its direct rooms. Changing the effective primary requires
a restart. Listings and direct-room tools reload live when the primary stays
the same.

`name` in a unit's table is what the web app calls that group. Without one it shows the
unit's key made readable: `board-games` is "Board games". The name decides nothing, and
Nora's own words keep to the key.

`tells_across_rooms = true` in a unit's table lets Nora tell everybody in that unit what people typed in any
of its group rooms, also those who are not in the room; it suits a workplace. It is off unless set, and
reloads live. A guest in a room closes it there. Everything else stays as without it, and so does what the
web app shows ([principle 10](../design/principles.md#who-may-know-what)). WhatsApp and Instagram do not say
what was typed, so nothing from there is told; nor is what was said before Nora began to mark it.

Set `suspended = true` under `[persons.<id>]` in `identity.toml` to hold that
identity's access. The change reloads live. Its accounts still resolve, and
file access and outbound direct-address allowlists refuse it.

## Managed identity and access

`[identity] backend = "file"` is the default. Managed installations select
`backend = "managed"`; person/account bindings and scoped access then use the
managed services rather than file authority. Room destinations and topology
retain their declared configuration. Backend selection is a restart boundary,
not an identity-file hot reload. See the
[identity contract](../design/identity/README.md).

Set `[identity.managed] deploy_ory = true` to enable the installed Ory services.
It defaults to false and can be enabled while the backend is still `file`.
The installed URLs are `http://kratos:4434` (admin) and `http://kratos:4433`
(public). The
[issuer](ory.md#the-issuer) is installed with them only where `hydra_admin_url` names the host
`hydra` exactly: `http://hydra:4445`. Which
services can reach those listeners, the trust that rests on, and the
authenticated-gateway path (`kratos_admin_key_env`) are in
[Ory](ory.md#installed-release-services). Store the database password and four Kratos secrets
in private `secret.toml` as shown in the example. Before selecting `managed`, add
`NORA_ACCESS_READER_DB_PASSWORD`: without it the bridges'
[access list](ory.md#the-bridges-access-list) could admit nobody, so the wrapper refuses to start
the deployment.

`[identity.managed] fresh_proof_seconds` (default 300, from 30 to 900) is how
recent a person's [fresh proof](../design/web/sign-in.md#fresh-proof) must be before
a management act. Kratos records when each proof in a session was made, and Nora when one was
given again within it; a person with a second factor or a passkey must have used it within that
window.

Before rolling back to a release that predates this key, set it to false, apply
with the current wrapper to remove the Ory containers and network, and then
remove the key. The [installed Ory procedure](ory.md#installed-release-services)
covers network membership, Postgres backup and moving the databases.

Production authority handoff requires operator approval and a validated data
handoff, in addition to configuration. Follow the
[managed activation and recovery prerequisites](runbook.md#managed-identity-activation-and-recovery).

### A member list that is read no more

A rule under `[[identity.onboarding.collections]]` reads one member list again and again. After a rule is taken
away, what its list gave stays: its people keep the room, and a room with somebody unknown on that list stays
[closed to what was said elsewhere](../design/identity/registration.md#roster-synchronisation). A rule that only got
another `scope` needs nothing for the rooms that the new scope still covers.

To take the list away, send it once more, empty and whole, as the service that read it. Do it while the service still
stands in `[identity.provisioning]` with that scope and no rule reads that collection any more, at any scope: the empty
list would stand for the other rule's until its next read. Everybody who was let in by this list alone loses the room at
once; whoever was let in by hand stays. `scope`, `collection` and `platform` are those of the rule, and `audience` is
`room` for a room. The token is the value of the variable that the service names under `token_env`:

```bash
curl -sS http://127.0.0.1:9100/app/v1/management/rosters \
  -H "Authorization: Bearer $NORA_COMMUNITY_PROVISIONING_TOKEN" -H 'Content-Type: application/json' -d '{
    "operation_id": "take-away-'"$(date +%s)"'", "platform": "discord", "collection": "123456789012345678",
    "scope": {"kind": "unit", "id": "generated-unit"}, "audience": "collection",
    "members": [], "complete": true, "observed_ms": '"$(date +%s)"'000}'
```

`complete` is the answer once it is done.

Which lists there are, and which was read last long ago, is told by this read. `unnamed` is how many on it are unknown;
it is empty until the list was counted:

```bash
docker exec nora-db-1 psql -U nora -d nora -c "SELECT service, collection, scope_kind, scope_id, unnamed, updated_at
  FROM managed_observation ORDER BY updated_at"
```

### The circles of the presence service

Under managed identity with `[presence] enabled = true`, set `[presence] managed_circle_ids`
to the circles the presence service should track. When it is empty, the presence
service refuses to start (`managed presence requires explicit circle selection`).

## The database connection

Nora needs **PostgreSQL 18 or newer**; Compose brings it. On an older server she does not start, changes nothing and
says so, and the release before still runs with that database.

An installation that says nothing migrates at every start, keeps connections in a
pool and does not check who the server is. Three settings change that.

| setting | default | meaning |
|---|---|---|
| `[store] migrate_at_start` | `true` | `false`: no process migrates; each only reads the schema's revision when it starts |
| `[store] keep_connections` | `true` | `false`: a connection closes after use, and one used for recorded work or a Telegram call when that ends, so none stays open while a process is idle, and one the server ended is never used again. The pool's limit still holds |
| `?sslmode=verify-full` at the end of the database address | absent | the server must prove its certificate and its name, or Nora does not connect |

The two `[store]` settings hold for Nora, presence, analytics, the Discord
bridge and, for its pools, the public door, which never migrates. Where
connections are kept, one that the server dropped fails the next use, and the use
after that opens a new one. Asking before every use would hide that failure and
cost every use a round trip, so Nora does not ask; closing after use avoids both
the failure and the question, at the cost of opening a connection. The Signal and
Telegram bridges read no `config.toml`: set `NORA_STORE_MIGRATE_AT_START` and
`NORA_STORE_KEEP_CONNECTIONS` to `true` or `false` in their environment.

**Migrations as a step of the deploy.** Run `nora migrate` with a role that may
change the schema, before the new processes start. It brings the schema to this
build's revision and ends; two at once wait for each other. A process whose
schema is behind refuses to start and names the command. One whose schema is
**ahead** starts and logs a warning, because a deploy migrates first and old
processes may still start until they are replaced. A migration must therefore
keep what the previous build reads and writes. The public door never migrates, and
applies the same rule to being ready: ready with one warning on a schema that is
ahead, not ready on one that is behind. Replace it in the same deploy as Nora: until
then it writes, and forgets, as the previous build does.

**The server's certificate.** The check is part of the address, so every process
that is given the address makes it, the WhatsApp and Instagram bridges included:

```
postgresql+asyncpg://nora:<password>@db.example.com/nora?sslmode=verify-full
```

It uses the system's certificate authorities; the WhatsApp bridge uses the list
that Node carries. To trust only one authority, add
`&sslrootcert=/path/to/authority.pem`, a file that process can read. Nora, its
commands and the Python bridges refuse an address with any other `sslmode`, and
one that says `ssl=`. The WhatsApp and Instagram bridges do not: their drivers
accept a weaker one, so give them the same address. Leave out
`sslrootcert=system`, which the WhatsApp bridge reads as a file's name. That
bridge does not start with `NODE_TLS_REJECT_UNAUTHORIZED=0` beside an `sslmode`.

In the user name, the password, the database name and the parameters, write `@` as
`%40` and `#` as `%23`; in the password also `/` as `%2F` and `?` as `%3F`, which the
drivers of the WhatsApp and Instagram bridges read as its end. Nora refuses an address she cannot read, without repeating any of it.

**What stays open with `keep_connections = false`.** The public door's change
stream listens on one connection. The WhatsApp bridge
closes an idle connection after 10 s. The Instagram bridge keeps one for
30 minutes unless its own address also says `&pool_max_conn_idle_time=10s`.

## Credentials given while she runs

With `[custody]` the [API](../design/system/connections.md) takes the key of a model provider, of search or of maps,
and the bot token of Telegram or Discord, tries it and uses it without a restart. Without `[custody]` nothing changes:
the host's files hold every credential. **A key the host holds always counts first**, so take it out there for a given one to be used.
Nora's own passwords and the other processes' keys stay at the host.

**Where the host's values stand, and how a change is taken up:**

- **On a release host** in `secret.toml` or `.env`. Every change here is taken up by [deploying the stack
  anew](platforms.md#5-apply-a-change-through-the-release-wrapper), which recreates `nora` and `public-door` with it.
- **With Compose alone** in `.env`, for Compose reads no `secret.toml` and says nothing of a value that stands only there.
  This recreates her. Leave the second file out where you run no Telegram; where you do, she loses without it what
  Telegram's bridge knows her by:

  ```bash
  docker compose -f docker-compose.yml -f deploy/telegram-bridge/compose.yaml up -d --force-recreate nora
  ```

  The public door is not in that file, as it comes with a release. Start your own [`nora
  public-door`](#the-public-api-door) again.

`docker restart` reads none of these files again.

1. **The master key.** Run it inside `nora`, whose user must own the file. It refuses to replace one that is there.

   ```bash
   docker exec nora uv run --no-sync python -m nora auth master-key /app/state/master-key
   ```

   Of all containers only `nora` mounts the whole of `state/`. Copy the file to where the backups of the database
   are not ([backup](backup-and-upgrade.md)). Without it every given credential has to be given again.
2. **`config.toml`**: `[custody]` as in the example, with the `public_key` that was printed. Nora does not start where the
   key cannot be read or the two do not belong together.
3. **The door's own database login**, [below](#a-database-login-for-each-process). Until then the door has every
   right on the database, and only the seal keeps it from reading a credential.
4. **Take it up** as above, Nora and the door in one go.

**A bot's token** is asked for by its bridge, on Nora's private door. Which bridges ask depends on the Compose file:

- **With the [public one](../../deploy/public/README.md)** both Telegram's and Discord's do, and `nora init` makes all of this
  by itself.
- **With the root `docker-compose.yml`** Telegram's alone does, from its overlay, and [not on a release
  host](runbook.md#4b-2-telegram-telegram-bridge). Discord's takes `DISCORD_BOT_TOKEN` from the host there.
- **With Discord voice** the token stays at the host under either, since the audio controller reads it there alone.

By hand, for Telegram:

1. Run `nora auth service`. Put the credential into `.env` as `TELEGRAM_BRIDGE_CONNECTION_CREDENTIAL`, and the recogniser
   as `NORA_SERVICE_TELEGRAM_BRIDGE`.
2. In `.env` set `TELEGRAM_BRIDGE_CONNECTION_URL=http://nora:9110` and leave `TELEGRAM_BOT_TOKEN` empty.
3. In `config.toml`:

   ```toml
   [api]
   private_host = "0.0.0.0"

   [api.services.telegram-bridge]
   contracts = ["system"]
   collections = ["system.own-credentials"]
   connection = "telegram"
   recogniser_env = "NORA_SERVICE_TELEGRAM_BRIDGE"
   ```

4. Recreate both:

   ```bash
   docker compose -f docker-compose.yml -f deploy/telegram-bridge/compose.yaml up -d --force-recreate nora telegram-bridge
   ```

For Discord under the public file write `DISCORD` and `discord` for `TELEGRAM` and `telegram` throughout, and recreate with
`docker compose up -d --force-recreate nora discord-bridge` in its folder.

Without `private_host` the bridge cannot reach Nora. It then waits, looks healthy, and warns in its log that Nora does not
say how the connection stands. **`private_host` opens the door for more than the bridge:** every container on a network of
`nora`'s can then reach port 9110, which are those of the networks `nora`, `embedder`, `face-recogniser` and
`firecrawl-front`. It stays closed to the host and the internet, and every path asks for the operator's bearer or a
registered service's credential ([exposure](exposure.md)).

**The way back.** What was given stays sealed in the database and is not copied to the host.

1. Put each key back where the host's values stand, and a bot's token into `.env`.
2. Take `[custody]` and all of `[api.services.telegram-bridge]` and `[api.services.discord-bridge]` out of `config.toml`,
   and `private_host` too unless a bridge, the wake gate or the call host needs it. Do this before going back to an earlier
   release: one that does not know them refuses them and does not start.
3. Take it up as above, and with a bot by the command that recreates both. The bridge goes on with the given token
   until it is recreated.

With `[custody]` still on, a token that is back in `.env` is the one the bridge uses. Nora then takes no other for it,
and what was given can still be paused or disconnected.

**Another master key.** Write it beside the present one, name it as `master_key_file` with its `public_key`, name
the present one as `former_key_file`, and take it up as above. Nora locks every credential anew as she starts and logs how
many. Then take `former_key_file` out, take that up too, and delete the old file.

## A database login for each process

Unless told otherwise every process uses the login `nora`, a superuser that owns the tables. This makes one for each
instead, which reads and writes rows and cannot change the schema. Only the door may add a credential and only `nora` may open one.

```bash
docker exec nora uv run --no-sync python -m nora auth database-logins
```

It prints an address for each process once. Put the lines into `.env`; on a release host they may stand under
`[credentials]` in `secret.toml` instead. A process whose line is there uses it once it is recreated; the others stay as they are.
Going back is taking the line out.

- **On a release host** deploy the stack anew.
- **With Compose alone** name the processes whose lines you put in. `nora` and `telegram-bridge` take [both
  files](#credentials-given-while-she-runs), the rest one:

  ```bash
  docker compose up -d --force-recreate presence analytics
  ```

`--renew` makes new passwords for all of them. Both need the owner's address: once `nora` has a login of its own, add
`-e DATABASE_URL=<the owner's address>` after `exec`.

- **`NORA_MAIN_DATABASE_URL` needs a migration step of its own.** With it Nora cannot migrate at her start. Put the
  owner's address beside it as `NORA_OWNER_DATABASE_URL`: the release wrapper then migrates with it before it replaces
  anything, and with Compose alone [`nora instance up`](instances.md#releases) does. No process is given that line. Without it, leave
  `NORA_MAIN_DATABASE_URL` out.
- The other processes cannot migrate either. After a release with a migration they restart until `nora` has done it.
- Commands that repair or import the graph need the owner's address.

## The public API door

`[api.public]` configures `nora public-door`, a process that serves Nora's public
API door on its own from the same image. It is off unless `enabled = true`. The
command refuses to start, and opens no port, unless `[identity] backend =
"managed"`, `portal_origin` and the four `[identity.managed]` URLs are set, the
variable `[store] database_url_env` names resolves and the doctrine loads. The
refusal names the setting. `python -m nora.app.public_door_process` is the same
command without loading the rest of Nora, so it listens sooner; it also takes `--host`
and `--port`, which go before the file's. The portal's pages reach the door through
[the server of their files](../../deploy/portal/README.md).

An installed release runs the door and that server while `enabled = true`, and
[verifies and updates them](../../deploy/komodo/README.md#the-web-app-and-its-door) like
Nora herself. It listens where the release says, so `host` and `port` below are not
used there. Its container has a read-only disk and none of Nora's folders, so an
`[obs.tracing]` exporter that writes files writes none for it.

| key | default | meaning |
|---|---|---|
| `enabled` | `false` | whether the command serves the door, and whether an installed release runs it with the web app |
| `host`, `port` | `127.0.0.1`, `9111` | where it listens; port 0 lets the system choose |
| `portal_origin` | none | the portal's exact origin; a browser's change, upload or stream is accepted only from it |
| `url` | none | Nora's own public URL, an origin without a final slash; set, it turns on [client sign-ins](#client-sign-ins) |
| `issuer_url` | the same as `url` | her issuer's origin, exactly as the issuer's own metadata states it: the portal's, or [one of its own](ory.md#two-addresses) |
| `pool_size` | `10` | the most connections its requests use, with no overflow |
| `statement_timeout_seconds` | `5` | how long one statement may run, and how long a read waits for a connection |
| `live_changes` | `true` | `false`: the door serves no change stream, `GET /v1/changes` is not found, and it holds no listening connection. For a door that is paid for by the second, where every open page would hold one |

It holds at most `pool_size + 14` database connections: the requests' pool, four for
what is asked about people and access, four for recording that a sign-in code was
asked for, three for the locks of people whose passkeys or choices are being
changed, and one each for the change stream's listener, readiness and the lock an
account change holds. It runs no migration: it is ready only while its database's
schema is not behind its image, and Kratos (admin and public) answers. `GET`
or `HEAD` on `/live` and `/ready` answer anyone at its root and name nothing; while
it is not ready, every other request has it ask them once more, and is unavailable when
one still does not answer. Policy and identity reload as
they do in Nora. It records the circle audiences it serves, as Nora does. It keeps
metrics but does not serve them.

Its requests are traced where `[obs.tracing]` says, as the service `public-door`: one
span for each, named by its route. A span holds the method, the route's template, the
status, the time and the door's own address, and nothing the caller sent: no header,
query, id, body or person. What a request asks of the database and Kratos stands
under it, without values. The door joins no trace a caller names. `/live`, `/ready` and
requests refused while it is not ready have no span. The span of a file or of the live
stream `/v1/changes` leaves when that ends, for the stream within an hour. A collector that is away holds up no request. It can
make a stop up to 6 s longer, after the port is closed.

While `[media.recognition]` is enabled the door asks the face recogniser itself about a
picture somebody opened, at the same `url`, so its process must reach that address: in
Compose, by joining the `face-recogniser` network. Where it cannot, a picture's marks give
the names already known without their places.

It works beside a running Nora that shares its database and loads the same
settings. It records and she acts:

- **Sign-in codes.** Both steps are served while `[otp]` is enabled and its
  `secret_env` resolves, under Nora's key and caps, and are unavailable otherwise.
  The door records that a code was asked for; the Nora that holds the account's
  platform makes the code and sends it. A code asked for while she is away is sent
  if she is back while 30 seconds of the code's lifetime are left, or half of a
  lifetime shorter than a minute; after that the request lapses unsent.
- **A platform's own sign-in.** `[identity.managed] sign_in_providers = ["discord", "telegram"]`
  lets people sign in with a Discord or Telegram account Nora holds; it is empty by default, and
  both steps are then unavailable. For Discord the deployment's Kratos needs
  [its part](ory.md#signing-in-with-discord) first. The door gives Kratos the accounts itself, at
  its start and every minute. For [Telegram](ory.md#signing-in-with-telegram) the door needs a client:
  the credentials `AUTH_TELEGRAM_ID` and `AUTH_TELEGRAM_SECRET`, or those that
  `telegram_client_id_env` and `telegram_client_secret_env` name. Without both it is not offered.
- **Passkeys.** They are offered while the deployment's Kratos has them switched on for
  `portal_origin` ([settings](ory.md#kratos)). Nora has no switch of her own for them.
- **Portal messages.** A message is recorded with the turn it is owed, and her work
  runner answers it. Every Nora runs these turns; no setting turns them off. They
  need a primary unit in the policy, and without one a message is unavailable and
  is not recorded; one recorded before waits until the policy has one again. She
  answers portal messages one at a time, whoever sent them, so a long answer keeps
  the others waiting. While she is stopped a message is kept, its `answer` reads
  `waiting`, and she answers it when she is back. If she is killed in the middle of
  an answer, it reads `working` until her lease on it ends (`[bridges]
  lease_seconds`), and then it is answered.

- **Cards.** With `[cards] enabled = true`, Nora can put a [card](../design/web/cards.md)
  beside her words in the portal. It is off by default and needs `[api.public]` enabled.
  Off, her tools and instructions are unchanged, and the door still shows the cards of
  earlier lines. A place on a card is looked up through `[route]`; without it, a card
  that names one is left out and her words go alone.
- **Offers.** With `[cards] enabled = true`, Nora can put a choice to people of a room,
  and the door takes their picks. The door records a pick itself; the Nora that is
  running ends the intention once everyone asked has picked.
- **Drafts.** With `[cards] enabled = true`, Nora can propose the words for another
  room, the door serves them to the person who asked, and the Nora that is running
  sends them once that person approves. It is off by default and needs `[api.public]`
  enabled: without the door nobody could approve one. Off, she has neither tool, her
  other tools and instructions are unchanged, and the door still shows a person their
  earlier drafts but takes no approval. A draft waits 24 hours; an approved one that
  has not left within 10 minutes is reported as not sent. While it is on, a draft
  is removed 30 days after it ended.

**Crash reports of the web app** go to Sentry only when `[obs.errors]` has both
`enabled = true` and `page_faults = true`, and the variable its `dsn_env` names
resolves for the door. All of it is off by default. The web app sends a report to the
door either way and gets the same answer; while this is off, the door lets it go. What
goes to Sentry is the kind of error, how it was noticed, the file, line and column in
the web app's own code, the page's pattern without the record it showed, the version,
the browser and its major version, the language, whether the device was online, and
`environment`. Who sent it, their address and their browser's own line do not, nor the
host's name. Sentry sees the connection come from Nora, and each report tells it not to
put that address in the event. At most 30 wait to be sent: more are dropped, and so is
what is left one second into a stop. This switches on no error reporting for the door
itself.

**How long the web app's pages take** is traced only when `[obs.tracing]` has both
`enabled = true` and `page_visits = true`; it is off by default, and the door reads it when it starts.
Then the door puts the requests of one page visit into one trace, and turns the report the page sends
once it has settled into spans of the service `portal`. They hold the page's pattern, the routes it
asked, times and statuses, and never who it was, an address or a record's id. The web app sends
the report either way and gets the same answer; while this is off, the door lets it go.
[Reading one](observability.md#a-page-visit-of-the-web-app) is in observability.

Restart both processes together when the key in `[otp] secret_env` changes. A door
whose key differs from hers refuses every code she sends.

The key adds something for somebody who has taken over the door. With it and the
shared database, they can work out a code that is still valid and sign in as the
person it was sent to. The door's access to Kratos's admin address already lets
them open a session for anyone.

At most 4 music searches, 4 checks of a whole file and 8 reads of a piece run at once,
each kind in threads of its own; one that finds no thread free within 10 s is
unavailable. A file over 512 KB is checked before it is first sent, a smaller one each
time. Someone who asks for many different files at once can fill the check threads, so
new downloads by others may wait or be unavailable, while running ones go on. Thousands
of connections held open at once fill the threads of the pieces too, and can stall or
break off a running download. A client that takes nothing of a file for 60 s is let go, on Linux only. The
kernel sees a client move in steps, so one that takes under a few KB a second can be let
go too. Stopping the door breaks off the files it is sending; a client asks again for the
part it lacks.

What it does not do:

- It makes and sends no sign-in code, and answers no message.
- Files' bytes come only from `[media.rustfs]`. Without it, its keys or the media
  key they are unavailable; the door never reads or makes a media folder. With
  [`region`](#files-in-amazon-s3), a door without the media key or an AWS sign-in does not start.
- It never lists a Discord server's channels itself. It takes them from the database,
  where a running Nora stores them and says when she last read them whole. While that is
  under a minute old the door serves the server's rooms, and a channel added, renamed or
  removed shows within about 15 seconds, or 25 while the bridge hangs on another server,
  and never later than a minute after the bridge last read the old one. Without it, as when Nora or her bridge has been
  down for a minute, every read that needs rooms answers unavailable, for every platform,
  until she lists the server again; the log says so once, naming no server.

Run exactly one of these processes. Locks on an operation's identity are kept in
one process, so with a second door, or a Nora writing beside it, the same operation
id can be taken twice across the two, and a change of access made in Nora can show
here up to a minute late.

### Telling a device that Nora wrote

A person can let a browser tell them that Nora wrote to the portal while they are not looking
([how it works](../design/web/chat.md#notifications)). It is off until you turn it on:

1. Run `nora auth notifications` on the host. It prints a key pair once and stores nothing.
2. Put the public key in `config.toml`, and the private key in `secret.toml` as
   `NORA_NOTIFICATIONS_KEY`:

   ```toml
   [api.notifications]
   enabled = true
   public_key = "<the public key>"
   private_key_env = "NORA_NOTIFICATIONS_KEY"
   ```

3. Restart Nora and the public door. The deployment's check refuses a private key that is
   missing or does not belong to the public one. A Nora that starts with one all the same says
   so once in her log, tells no device and forgets none. The check and the start both refuse
   notifications without `[identity] backend = "managed"`, or with an `[api.public] portal_origin`
   that is not `https`.

**What leaves the installation.** Every browser has a push service that its maker runs, such as
Google's, Mozilla's or Apple's. That service learns that this device got a notice from your
portal's address, and when. The notice itself is empty: no word, name, room or count.

Nora sends, never the door, so the machine she runs on must reach those services over `https`.
She connects to public addresses only and follows no redirect. A new key pair ends every
registration, and each person turns notifications on again. A line older than an hour is not told
any more, so turning notifications off and on, or a long stop, rings nobody for old lines.

### Client sign-ins

They are off until the [issuer](ory.md#the-issuer), Ory Hydra, is installed. The installed one
lets the command line and MCP clients register themselves, and a person approves each on a page of the
portal. A door with them off refuses every client's token, answers `GET /v1/management/client-sign-ins`
as unavailable and names no issuer.

They need `[api.public] url` and `[identity.managed] hydra_admin_url`, Hydra's private
admin address; the door does not start with one of the two alone. Give Nora the same file:
suspending a person, unlinking an account or merging two people ends their client sign-ins
at once, Hydra away or not, and with `hydra_admin_url` she then clears them from Hydra,
trying again every `[identity.onboarding] retry_seconds` until it is done. The log says how
many are still owed. The door is ready without Hydra: only a client's token, the list and
`end_session` for a client sign-in are then `unavailable`, and `end_session` can be sent
again once Hydra is back.

- `url` is what every token names as its audience. Changing it ends the use of every token
  issued before, and they stay in the list until they are ended.
- Hydra's `urls.self.issuer` is `issuer_url`. Its `urls.login`, `urls.consent`,
  `urls.device.verification` and `urls.device.success` are the portal's pages
  `/sign-in/issuer/login`, `consent`, `code` and `approved`, and its
  `webfinger.oidc_discovery.client_registration_url` is `/oauth2/register` at `issuer_url`, as in
  `deploy/ory/hydra/hydra.dev.yaml`. An installation is told them by itself. Its admin address is
  reached by Nora and the door only.
- An access token lives an hour, Hydra's default. The door refuses one that lives longer.
- The door answers `GET /.well-known/oauth-protected-resource`, by which a client given only
  `url` finds the issuer. The proxy in front must let that path through to the door.

### Apps

An [app](../design/api/callers.md#apps), such as a game on a site of its own, learns from the same
issuer who somebody is, and nothing more. There is none by default. Each is one entry, named by its
client id at the issuer:

```toml
[api.apps.example-game]
name = "Example Game"
url = "https://game.example/enter"
redirect_url = "https://game.example/enter/back"
stay_seconds = 43200

[api.apps.example-game.discord]
application_id = "100000000000000001"
public_key = "64 hex digits"
```

| key | meaning |
|---|---|
| `name` | what people read in the portal's menu, which names each app |
| `url` | where that leads, in a new tab: best the address at which the app begins its sign-in |
| `redirect_url` | the one address people are sent back to |
| `stay_seconds` | how long the app lets somebody stay, 300 to 86400; 3600 unless set. Its token lives as long, and [by it the app asks](ory.md#letting-an-app-know-who-somebody-is) whether they are still in |
| `discord` | only where Discord shows the app as an Activity: that application's `application_id` and `public_key`, both public and both under General Information in Discord's developer portal. By the key Nora checks [who opened the app inside Discord](ory.md#an-app-inside-discord). Without it nobody comes in to the app that way, and no two apps may name one application |

- It needs `[api.public] url`, and the issuer at `portal_origin` or on an `https` host of its own,
  neither the portal's nor that of `url` on another port. The pages that hand somebody on lead nowhere else.
- Both addresses are `https`, or `http` on this machine to try one.
- **Each app has a host of its own**, and never the portal's or the issuer's, on another port either: a browser gives a
  cookie to every port of a host. To try both on one machine, open one at `localhost` and the other at
  `127.0.0.1`. The issuer makes the number an app is
  told out of the host and port of `redirect_url`, so two apps on one would be told the same, and one
  that moves meets everybody as a stranger.
- The issuer must hold the same client, which [one command](ory.md#letting-an-app-know-who-somebody-is)
  registers: public, `pairwise`, the grant `authorization_code`, the
  response `code`, the scope `openid`, that one redirect address, `stay_seconds` as the lifetime of its
  access token (none for an hour), and no audience or other lifetimes of its own. Nora refuses a client that is registered with anything else, whatever it asks.

The public door reads the entries when it starts, and so does Nora: give both the same file.

### What the status read shows

`GET /v1/system/health` tells of the parts this file switches on: each enabled
`[platforms]` entry, her work on messages where one of them has `mode = "bridge"`, `[presence]`,
online activity where Discord or `[online]` is on, and always the model that `[llm]` answers people
with. Social reading is not among them yet.
Everyone signed in may read it, and [sees less of it](../design/web/status.md#who-sees-what) than
whoever holds a management action. Her work on messages is what `/health` calls `bridge`: that they
are taken up and worked on. While the model fails it still reads `ok`, and `model` is the part that
says so.

`model` is told [from her own turns](../design/web/status.md#whether-her-model-answers) and costs no
call. It is `unavailable` when three minutes after the first failed turn no answer has come. A model
that hangs is known to fail only when `[llm] timeout_seconds` is over, and one whose gateway answers
400 to everything is not told of. A key that is turned away (401) and an account without money (402) are told
within a minute, to managers with the reason `refused`; so are a 400 with Google's `API_KEY_INVALID` or Alibaba's
`Arrearage`, and a 429 with a code of OpenAI's or Anthropic's for money that is used up. A 403 has that reason after the
three minutes, once a second message met one too, unless its code names the model. A wrong key at xAI and a limit one set oneself at Anthropic come
as a 400 like any other, so they are not told of. Without a key, or while it is paused, it is `unavailable`
from the start on. From a start on it is `unknown` with the reason `not_asked` until the first call ends, and
while no model is chosen `unavailable` with `no_model`.

The door must be given the same file as Nora, or it tells of other parts than she runs. It reads only
the `source_health` rows: the list looks one day back, so a state older than that has
`since: null`, and a part's interruptions go back 90 days.

After four missed readings a part that was well reads `unknown`, at the earliest after five
minutes. The pace is the one set now (`[presence] cadence_*`), so changing it also changes which
gaps of the past are told as `unknown`.

`[memory.retention] horizon_days.source_health` also shortens what that read can tell:

| `horizon_days.source_health` | the status read |
|---|---|
| unset | rows are never removed; it tells of up to 90 days |
| 90 or more | the same 90 days, and the table stops growing |
| fewer than 90 | each sweep moves a part's `first_recorded_at` up; nothing is said of the days before it, neither that a part worked nor that it did not |

## Live calls

`[live_call]` lets the people it names [talk with Nora aloud](../design/voice/live-call.md)
from their own conversation in the web app. It is off by default, and off, the web app shows no
trace of it. **A call sends the person's voice, and the camera's pictures while it is on, to the
speech model's provider** (`Google` or `Alibaba Cloud`), with what Nora is told at its beginning
and what she looks up in it.

| key | default | meaning |
|---|---|---|
| `enabled` | `false` | whether there are calls, and whether an installed release runs the call host |
| `people` | none | the person ids that may call; nobody else is offered one |
| `recognition` | `false` | whether she is told by name who the camera shows, as [`[media.recognition]`](../design/media/recognition.md) lets her |
| `provider` | `google` | speech model provider: `google` (Vertex AI Gemini Live) or `qwen` (QwenCloud Omni Realtime) |
| `model`, `location` | `gemini-3.8-live` / `asia-south1` (`google`), `qwen3.8-omni-flash-realtime` / `ap-southeast-1` (`qwen`) | the speech model and region where it runs |
| `voice`, `language` | `Aoede` (`google`) / `Kiki` (`qwen`), `yue-HK` | how she sounds; `language` applies to `google` (`qwen` follows `voice` and instructions) |
| `api_key_env` | `QWEN_CLOUD_API_KEY` | credential name in `secret.toml` when `provider = "qwen"` |
| `quiet_seconds`, `notice_seconds` | `30`, `10` | a call in which nobody speaks ends after so long; the page says so that long before |
| `longest_seconds` | `600` | a call ends after so long, whatever happens in it |
| `host_url`, `nora_url` | `http://call-host:9114`, `http://nora:9110` | where the call host answers the public door, and Nora the call host |
| `door_credential_env`, `door_recogniser_env`, `credential_env` | `CALL_HOST_DOOR_CREDENTIAL`, `CALL_HOST_DOOR_RECOGNISER`, `CALL_HOST_CREDENTIAL` | the names of the credentials below |

It needs `[api.public]`, either a sign-in in `[google_cloud]` (`provider = "google"`) or
`QWEN_CLOUD_API_KEY` in `secret.toml` (`provider = "qwen"`), and an entry for the call host on the
private door. It cannot be on with `[content_checks]`: her words are heard as she makes them.

1. Run `nora auth service` twice and put the four values into `secret.toml`: one pair as
   `CALL_HOST_DOOR_CREDENTIAL` and `CALL_HOST_DOOR_RECOGNISER`, the other as
   `CALL_HOST_CREDENTIAL` and `NORA_SERVICE_CALL_HOST`.
2. In `config.toml`:

   ```toml
   [api]
   private_host = "0.0.0.0"

   [api.services.call-host]
   contracts = ["voice"]
   collections = ["voice.live-passes"]
   recogniser_env = "NORA_SERVICE_CALL_HOST"

   [live_call]
   enabled = true
   people = ["<person id>"]
   ```
3. Validate and deploy. Nora, the public door and the call host all read these at their start, so
   all three are remade. Read back: the phone button stands beside the message box of a named
   person and of nobody else, and `nora_call_host_calls_total{reason="hung_up"}` rises on the
   call host's `/metrics` after a call.

To switch it off, set `enabled = false` and deploy; the call host is then removed. Lines of past
calls stay in the conversation.

Outside a release the call host is `python -m nora.app.call_host_process --config config.toml`,
from the same image. It reads no database and holds nothing after a call. The prices are Google's,
by the minute of sound and by picture; `nora_call_host_tokens_total` counts what was charged for.

## Model endpoints

A release knows four providers by itself, so none of them needs a table:

| name | address | variable of its key |
|---|---|---|
| `openai` | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| `anthropic` | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |

Name one as `[llm] provider` or in a route, or choose it in the web app. A key is demanded only of
one that is used. A `[providers.<name>]` table of the same name without `base_url`, `api` and
`region` adds to it, such as `headers` or `accepts`; with any of them it stands alone. One is not
offered while another table sends the variable of its key to another address, such as `[llm]` with
`base_url` of a proxy and `api_key_env = "OPENAI_API_KEY"`: give the proxy's key a name of its own to
use both.

Every other provider has a table:

```toml
[providers.primary]
base_url = "https://gateway.example.invalid/v1"
api_key_env = "PRIMARY_KEY"
api = "openai-chat-completions"
# Optional: headers = { "x-custom" = "value" }, session_header = "x-session-id",
#           accepts = ["image", "audio", "video"]

[providers.secondary]
base_url = "https://inference.example.invalid/v1"
api_key_env = "SECONDARY_KEY"
api = "openai-chat-completions"

[llm]
provider = "primary"
model = "chat-model"
# Keep existing token, timeout, reasoning and loop budgets.

[model_routes.dreamer]
provider = "secondary"
model = "background-model"
```

Provider names are arbitrary. Models are opaque endpoint IDs. Without provider,
a route uses the default endpoint; without model it uses the existing purpose
model or default model on that endpoint. Selecting another provider requires an
explicit model. Unknown providers and active unsupported formats are rejected.
OpenAI-compatible providers may declare optional static `headers` (credential
headers such as `Authorization`, `Proxy-Authorization`, `x-api-key`, `api-key`,
`x-goog-api-key`, `x-auth-token`, and `Cookie` are refused — put keys in
`api_key_env` / `secret.toml`), a per-request opaque `session_header` name, and
`accepts` (any subset of `"image"`, `"audio"`, `"video"`; default is all three). Any
endpoint works through legacy `[llm]` `base_url`/`api_key_env` or a named
provider. There is no fallback routing. `anthropic-messages`, `openai-responses`
and `openresponses` are inactive format examples, not supported transports.

Route purposes: tag, proactive, summons, browse, vision,
speech_format, reaction, standing, judge, lesson_check, dreamer,
subagent, eval_judge. The judge does the lesson check where `lesson_check` leaves its provider or
model open, and `[judge] model` where neither names one. The model of the lesson check has to differ
from the one she reflects with. A start compares the whole names. Setting one in the web app or over the
API also refuses two names that differ only in what stands before the last `/`. Image generation keeps its
existing OAuth provider lanes. Media describers (`[media.describe.<modality>]`)
inherit `[model_routes.vision]` (or `[llm]`) when `provider` is empty, or select
any declared `[providers.<name>]` whose `accepts` includes that modality;
provider names that neither the file nor the release knows are refused at start. Host model
measurement scripts accept `--config` to select the same purpose routes; explicit
legacy endpoint flags remain available without that option.

### Amazon Bedrock

A provider may be one AWS Region's Bedrock instead of an address with a key:

```toml
[providers.aws]
api = "bedrock-converse"
region = "ap-southeast-1"

[llm]
provider = "aws"
model = "global.amazon.ergo-1.0"
reasoning_effort = "low"
max_tokens = 16000

[dreamer]
reasoning_effort = "low"
max_tokens = 16000
```

It takes no `base_url` and no `api_key_env`: AWS's own sign-in chain is used (a
role, a profile, or AWS's environment variables), and Nora refuses to start
when that chain finds nothing. The key files of AWS's first tools (`~/.boto`,
`/etc/boto.cfg` and the one `AWS_CREDENTIAL_FILE` names) are not read, nor are model
definitions added in `AWS_DATA_PATH` or `~/.aws/models`. That sign-in decides which AWS
account pays, and the account may keep prompts if it logs model invocations. AWS's proxy and CA
variables are honoured. Its endpoint overrides are not: requests go only to the
configured Region's own Bedrock address.

A model is named by its inference profile id. A `global.` profile may process a
request in any AWS Region that supports the model. From `ap-southeast-1` both
models below offer only that.

It carries the purposes that run an agent: tag, proactive, summons, dreamer,
subagent and lesson_check. When the default provider is Bedrock, reactions,
model speech formatting, browsing and media comprehension must each be off or
routed to an `openai-chat-completions` provider. Reading pictures, audio and
video is not available on Bedrock: with comprehension off, asking Nora to read
one answers unavailable unless `[model_routes.vision]` names such a provider.

What each model accepts, with the AWS page for each fact, is in
`nora/agent/bedrock_models.py`. A setting a model does not accept stops the
start:

- **Nova 2 Lite**: conversation turns need `reasoning_effort = "none"`; elsewhere
  `low` and `medium` work too. At most 64000 output tokens, and a temperature
  from 0 to 1. Nora asks AWS to [keep the start of a
  prompt](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html) for five
  minutes, and pays less for what it reads there again.
- **Ergo 1.0**: `max_tokens` from 8192 to 131072,
  any effort but `none`, and the effort changes nothing. Its temperature is never
  sent. A summons takes `[llm] reasoning_effort`, so it cannot run on Ergo while
  the conversation runs on Nova. AWS's pages do not say that it can be made to call a
  tool, which a conversation needs; it was seen to, each time it was asked.

## Claims without a title

`[cognition.reviser]` gives stored claims the [title, summary, attribute and value](../design/cognition/claims.md#the-label)
they lack. It is off unless `enabled = true`. On, it asks the reflection's own model
about at most ten claims at a time, only while no reflection pass runs or waits. It never
changes what a claim says.

| key | default | meaning |
|---|---|---|
| `enabled` | `false` | whether Nora does this by herself |
| `pause_seconds` | `60` | the pause between two calls; it doubles with each failed call, to an hour, and is ten minutes when no claim is due |
| `max_tokens` | `20000` | the longest answer to one call, the thinking of the model included; one that is cut off counts as none |

`nora memory revise-claims` does the same by hand. It prints how many claims, calls and
tokens it comes to and changes nothing, unless `--apply` is given. Then up to
`--parallel` calls, at most 4, are under way at once and `--per-minute` starts are made a
minute. Each batch is stored by itself, so the same command goes on after a stop. The counters
`nora_claim_reviser_claims_total`, `nora_claim_reviser_calls_total` and
`nora_claim_reviser_tokens_total` tell what the standing one did.

`[memory.index] search_titles` lets a search also read a claim's title, attribute and
value, and puts a claim matched so before one whose note only mentions the words. It is
`false` until recall has been measured with it.

## Old situations without an end

`nora memory end-situations` gives situations that are over [their end](../design/cognition/claims.md#situations),
in two steps. Nothing runs it by itself.

1. `--find PLAN` asks the reflection's model what each open situation tells of, and
   changes nothing in the memory. It prints counts. It writes the plan, which holds ids and
   times, and beside it `<plan>.examples.txt` with up to 20 situations in full, both
   readable by their owner alone. Keep them on the host.
2. `--apply PLAN` writes the ends once somebody has read the examples. A situation that
   changed since is left as it is. `--undo PLAN` takes back what was written, from
   `<plan>.applied.json`; after that the plan can be applied again.

## Open plans that do not say their day

`nora memory date-plans` gives an open plan [its day](../design/cognition/claims.md#situations) where
its own words name one, in the same two steps. Run it after `revise-claims`, which says which
situations are plans. `--find PLAN` asks the reflection's model, prints counts with why the others
stay, and writes up to 20 examples with the day each would get; `--apply PLAN` writes the days and
`--undo PLAN` takes them back. A day that is past, a day without its month that is not the nearest,
and a date such as 3/4 are left alone. Hours are not taken from old notes.

## Open matters that are one

`nora memory join-matters` hangs open matters that turn out to be [one](../design/cognition/claims.md#one-matter-one-situation)
under one of them, in the same two steps. Run it after `revise-claims`, which says which
situations are matters. `--find PLAN` asks the reflection's model, prints counts and writes
every group by name to `<plan>.examples.txt`; `--apply PLAN` writes the links and `--undo PLAN`
takes them back. Nothing is merged or deleted, and nothing runs it by itself.

## Notes that begin with a copied header

`nora memory clean-notes` takes the header of a rendered row, such as "Do not share. Room …",
off notes whose writer copied it. No model is asked. `--find PLAN` prints counts and writes each
note before and after to the plan, which only its owner may read; keep it on the host. `--apply
PLAN` writes them where they stand, and leaves one that changed since as it is. `--undo PLAN`
puts back what was there.

## Files in Amazon S3

Files go to a folder beside the record, to an S3 service reached by `endpoint` and a key, or
to a bucket of Amazon S3 reached as the machine's own role:

```toml
[media.rustfs]
enabled = true
region = "ap-southeast-1"
bucket = "my-nora-files"
```

No AWS key is written anywhere: `access_key_env` and `secret_key_env` are not read, and
Nora signs in the way AWS's library does, renewing credentials that end. That library takes
keys in the environment (`AWS_ACCESS_KEY_ID`) and in the shared files of the user she runs as
(`~/.aws`) before the machine's role, so leave none there. The older `~/.boto` and
`/etc/boto.cfg` are not read.

- **It is all or nothing.** `region` without `enabled` or `bucket`, beside `endpoint`, with an
  ARN for a bucket, or while `[media] enabled` is false, is refused. No media key, no sign-in,
  or a bucket that is missing, refused or in another region stops the start with the reason.
  Nora never makes the bucket and never writes files to her disk instead.
- **When the bucket goes away later,** a message is kept without its picture, reading a file is
  unavailable, and both work again when it is back.
- **A store that does not answer is given up,** at the start and for each file, after 2 attempts:
  20 s to connect to each of the name's addresses (at most 8), or for an upload that stops
  moving, and 60 s for an answer. That is about 2 minutes for a silent store, and just over 5
  when no address can be reached.
- **Requests go only to the region's own address over TLS.** An address, a proxy, acceleration, a
  FIPS or dual-stack address, a folder of address rules (`AWS_DATA_PATH`) or a certificate
  authority set in the environment or an AWS profile changes nothing, and a bucket made again in
  another region is not followed there. A machine that reaches S3 only through a proxy or with
  a private authority cannot use this.
- **Signing in is the exception.** Where it calls AWS itself (web identity, an assumed role,
  single sign-on), it uses `HTTPS_PROXY` and trusts `AWS_CA_BUNDLE`, so set neither unless you
  mean that.
- **On an EC2 instance,** name `169.254.169.254` in `NO_PROXY` when `HTTP_PROXY` is set. The
  library asks for the instance's role through that proxy otherwise.

[A CloudFormation stack](../../deploy/aws/README.md) makes the bucket and both sets of rights described here.

What the role needs, and nothing else:

- `s3:ListBucket` and `s3:ListBucketMultipartUploads` on the bucket, and `s3:GetObject`,
  `s3:PutObject`, `s3:DeleteObject` and `s3:AbortMultipartUpload` on what is in it. Without
  `ListBucket` the start is refused, and a file that is missing could not be told from one that
  is refused. The two about multipart uploads clear what was left of a file that never came
  whole; without them that step fails, is told in the log, and the rest of the cleaning goes on.
- The condition `aws:ResourceAccount` with your account's number on each of them, so that a
  bucket of the same name in somebody else's account is never used.

The public door reads files and takes in what people send in the portal, so its own role needs
only `s3:ListBucket`, `s3:GetObject`, `s3:PutObject` and `s3:AbortMultipartUpload`; it deletes
nothing. Give nobody else the right to write or delete, and keep these roles away from anything that runs
code you do not trust.

What the bucket needs:

- All public access blocked, and a policy that denies requests where `aws:SecureTransport` is
  false.
- S3's own default encryption is enough, because Nora encrypts each file before it leaves.
- Versioning never turned on, and no Object Lock, replication or backup copy. With any of
  them a file Nora deleted still exists.
- No lifecycle rule that expires or archives files: Nora would still name what is gone or
  cannot be read at once.

What it shows to others:

- Whoever may read S3 in the account can fetch the files, but not open them without the media
  key. Keep that key away from them.
- A file's name in the bucket is the hash of its content. Whoever can list the bucket can tell
  that a file they already know is in it, and when it was stored.
- For a record of who asked for what, turn on S3 access logs or CloudTrail data events, kept in
  another bucket.

Moving to a bucket does not copy the files already held elsewhere.

## The queue that starts her work on AWS

Where Nora runs as [`nora work-door`](work-door.md), nothing of hers looks for work. With this
table, `work-door` and `nora public-door` tell an Amazon SQS queue of each piece of work they
record; the queue then starts the function that asks the work door. `nora run` never uses it, and
without it nothing is sent.

```toml
[work_queue]
queue = "arn:aws:sqs:ap-southeast-1:123456789012:nora-work.fifo"
schedule_role = "arn:aws:iam::123456789012:role/nora-schedule"
```

Both or neither. The queue is a FIFO queue in one of AWS's ordinary regions, and its ARN names the
region. The schedules are made in that region, in the group `default`.

- **Work due now** is one message, `{"kind": …, "key": …}`, which is what `POST /work` takes. Its
  group is `kind:key`, and each has an id of its own, so the queue needs no content-based
  deduplication.
- **Work due later** is a one-time schedule that puts the same message on the queue and deletes
  itself. It runs at the next full minute, and AWS may take up to a minute more.
- **AWS gets 2 seconds** for all that one write sends. A nudge that fails is logged and dropped,
  and the write stands. Have something ask for `{"kind": "sweep"}` at intervals to find that work.
- The queue hands over one message at a time (batch size 1); the work door refuses more.

What the role of `work-door`, and that of `public-door`, needs for it:

| action | on |
|---|---|
| `sqs:SendMessage` | the queue |
| `scheduler:CreateSchedule` | `arn:aws:scheduler:<region>:<account>:schedule/default/*` |
| `iam:PassRole`, where `iam:PassedToService` is `scheduler.amazonaws.com` | `schedule_role` |

What `schedule_role` needs: `sqs:SendMessage` on the queue, and a trust policy that lets
`scheduler.amazonaws.com` assume it where `aws:SourceAccount` is your account. A queue encrypted
with a key of your own also needs `kms:GenerateDataKey` and `kms:Decrypt` on that key for all
three roles; SQS's own encryption needs nothing.

Nora signs in as she does for [files](#files-in-amazon-s3). A room's id and a unit's name stand in
the message, and a schedule's name holds only a hash of them.

## Her traces on AWS

On AWS, `nora work-door` and `nora public-door` can send their traces to a log group of yours,
with no collector in between. Nothing changes without `aws_log_group`.

```toml
[obs.tracing]
enabled = true
exporter = "otlp_http"
endpoint = "https://xray.ap-southeast-1.amazonaws.com/v1/traces"
aws_log_group = "/nora/spans"
```

The address names the region, and each request is signed for it as the process's own role. The log
stream is the name of the process: `nora`, `public-door` or `telegram-receiver`. X-Ray makes it.
You make the log group, in the same region, because X-Ray refuses spans for one that is not there.

- **Before each answer,** the process sends the spans it holds, since AWS may freeze it afterwards.
  That waits for at most 2 seconds. Spans that cannot be sent are logged and dropped, and the work
  stands. A stream's own span ends with the stream, so it leaves with the next answer.
- **About 0.5 GB for a thousand replies,** by one measurement of 0.5 MB for a reply. Most of it is the
  text of SQL statements, which shows the slow one.
- **No words leave.** A span says which call it was, how long it took, how many tokens it used and
  how it ended. What people wrote, what Nora said and the text of errors stay behind. A start is
  refused while `OTEL_SEMCONV_STABILITY_OPT_IN` holds a `gen_ai` value, which would let them out.
- **What does leave:** a group's chat id stands on nearly every span, and the unit's name on some,
  with the ids of messages and passes, and the host of a link that Nora opened.

What the role of each process needs for it:

| action | on |
|---|---|
| `xray:PutTraceSegments` | `*` |
| `logs:PutLogEvents`, `logs:CreateLogStream` | `arn:aws:logs:<region>:<account>:log-group:<name>` and the same with `:*` |

Leave the function's own active tracing off: AWS would keep its part of a trace somewhere else.

## Video reads and message reactions

Video reads default to 30-second windows, at most 30 windows (15 minutes), in
batches of three model calls. The timeout uses the number of sequential batches
and the time left in the turn. Explicit `[media.describe.video] chunk_seconds`
and `chunk_max` values override these defaults. Partial reads name the missing
intervals. Automatic Instagram and summons reads retain their separate 90-second admission
limit. These bounds do not guarantee a provider response within the timeout.
The per-read concurrency is not a process-wide provider cap; aggregate fan-out
and measurement limits are documented in
[the media design](../design/media/reading.md).

`message_send` with `reaction` and `reply_to` lets the agent choose an emoji
for a message in its visible transcript. A confirmed reaction can complete a
turn without text. It is recorded as a reaction on that message, and does not
become a fictitious chat message.
This action is separate from automatic progress reactions and the optional GIF
picker; neither setting enables or chooses the agent's reaction.

## Consumer and delivery map

| Old reference | New source | Process / delivery | Verification |
|---|---|---|---|
| llm.api_key_env and model keys | credentials referenced by named providers; model_routes | Nora SDK/raw clients, CLI and subjects; projected aliases | focused route tests, functional model occasion |
| DATABASE_URL / store.database_url_env | credentials / legacy derived Postgres URL | Nora, presence, analytics; native Compose URL and aliases | store health plus a read-only store operation |
| POSTGRES_PASSWORD | credentials | db native POSTGRES_PASSWORD | native DB readiness and read-only query |
| RUSTFS_ROOT_USER/PASSWORD | credentials | RustFS native env; Nora custody refs | generated synthetic blob write/read/remove under operator scope |
| DISCORD_CLIENT_ID/SECRET | credentials | Kratos, for [signing in with Discord](ory.md#signing-in-with-discord) | a sign-in with Discord |
| NORA_BRIDGE_TOKEN / NORA_BRIDGE_API_TOKEN | credentials | Nora, for the Instagram bridge's social addresses (that bridge reads API_TOKEN first, TOKEN is the fallback, so both are one value); Nora's own `/app/v1/bridge/`; the sound an audio controller sends the wake gate | `/app/v1/bridge/health` answers with it |
| `<PLATFORM>_BRIDGE_CREDENTIAL` / `[platforms.<name>] credential_env` | credentials, printed by `nora auth service` | Nora only: what that bridge knows her by. One credential for two bridges stops her start | Nora starts, and the platform is live in `nora get health` |
| `<PLATFORM>_BRIDGE_RECOGNISER` | credentials: the recogniser printed beside it | that bridge only, as `NORA_BRIDGE_RECOGNISER`; without it the bridge captures but `/ready` is 503, and with a malformed one it does not start | `/ready` answers 200 |
| `<PLATFORM>_BRIDGE_PROJECTION_CREDENTIAL`, `<PLATFORM>_BRIDGE_PROJECTION_RECOGNISER` | credentials: a second such pair | the projection publisher, and that bridge as `NORA_BRIDGE_PROJECTION_RECOGNISER`; it opens Nora's own accounts and the rooms, nothing else | the publisher's `/health` is not stale |
| `<PLATFORM>_BRIDGE_OPERATOR_RECOGNISER` | credentials, optional, of a pair of its own for each bridge | that bridge, as `NORA_BRIDGE_OPERATOR_RECOGNISER`: recognises an operator who reads its health by hand | `system/health` answers that credential |
| VOICE_CONTROLLER_CREDENTIAL / `[speech.tts] controller_credential_env`, VOICE_CONTROLLER_RECOGNISER | credentials: a pair printed by `nora auth service` | the process with the Discord connection (discord-bridge, or Nora in direct mode) has the credential, each audio controller the recogniser | the controller's `/ready` answers 200, and a reply is heard |
| VOICE_OWNER_CREDENTIAL, VOICE_OWNER_RECOGNISER | credentials: a second such pair | each audio controller has the credential and reports with it to VOICE_OWNER_URL; discord-bridge has the recogniser, or in direct mode a service in `[api.services]` | the next song starts by itself |
| VOICE_WAKE_CREDENTIAL | credentials; its recogniser is the one `[api.services.voice-wake]` names | the wake gate alone | its `/ready` answers 200, and `nora_wake_utterances_total{outcome="complete"}` rises after a woken utterance |
| CALL_HOST_DOOR_CREDENTIAL, CALL_HOST_DOOR_RECOGNISER | credentials: a pair printed by `nora auth service` | with [`[live_call]`](#live-calls) enabled, the public door has the credential and the call host the recogniser; without them the release is refused | a call opens |
| CALL_HOST_CREDENTIAL | credentials: a second such pair; its recogniser is the one `[api.services.call-host]` names | the call host alone | a call opens |
| QWEN_CLOUD_API_KEY / `[live_call] api_key_env` | credentials | with `[live_call] provider = "qwen"`, the call host alone; never Nora or the public door | a call opens |
| VOICE_CONTROLLER_OPERATOR_RECOGNISER | credentials, optional, of a pair of its own | each audio controller: recognises an operator who reads its health by hand | `system/health` answers that credential |
| SOCIAL_BRIDGE_CREDENTIAL / `[social.accounts] credential_env`, SOCIAL_BRIDGE_RECOGNISER | credentials: a pair printed by `nora auth service` | with `[social.accounts]` enabled, Nora has the credential and the social bridge the recogniser; without them the release is refused | X answers a read |
| ACCOUNTS_SANDBOX_CREDENTIAL, ACCOUNTS_SANDBOX_RECOGNISER | credentials: a second such pair | the social bridge has the credential, the [accounts sandbox](../../deploy/accounts-sandbox/README.md) on the host the recogniser; never Nora | the bridge's `/health` says `"sandbox": "ok"` after a read |
| NORA_SOCIAL_WRITE_TOKEN, NORA_SOCIAL_ACTION_SECRET | credentials | Nora and the social write bridge ([runbook](runbook.md#the-social-write-bridge)) | an act reaches the bridge |
| NORA_SOCIAL_RECOVERY_TOKEN, NORA_INSTAGRAM_WRITE_TOKEN | credentials | the social write bridge alone, and instagram-bridge the second; never Nora | the halt can be read; instagram-bridge logs `social writes` enabled |
| NORA_OPERATOR_TOKEN | credentials | Nora only (private API door on 127.0.0.1:9110, which stays closed while this is empty and no service is registered); a value in a service credential's form stops the start | `nora get health` inside the container |
| each `[api.services.<name>].recogniser_env` | credentials: the recogniser `nora auth service` prints, never the credential, which goes to that service alone | Nora only (recognises that service on the private API door); a missing, malformed or shared one stops the start | the service's authenticated read on the private door |
| NORA_NOTIFICATIONS_KEY / `[api.notifications] private_key_env` | credentials: the private key `nora auth notifications` prints | Nora only (signs the notices to devices); the deployment's check refuses a missing or foreign one while notifications are on, and Nora runs without notices | a notice reaches a test browser |
| `<PLATFORM>_BRIDGE_INTAKE_CREDENTIAL`, `<PLATFORM>_BRIDGE_INTAKE_RECOGNISER` | credentials: one pair per enabled bridged platform printed by `nora auth service` | the bridge holds the credential to post events to Nora's private door `POST /v1/intake/operations`; Nora holds the recogniser | a bridge event arrives in `bridge_event` |
| TELEGRAM_WEBHOOK_SECRET | credentials | `nora work-door` with `[platforms.telegram] webhook`, and Telegram, which sends it with each call | a call without it is answered 401 |
| TELEGRAM_BOT_TOKEN | credentials | telegram-bridge, or `nora work-door` with `[platforms.telegram] webhook`: the bot's whole Telegram credential, carried in every Bot API request path | its `system/health` part `sign-in` is ok |
| *_BRIDGE_ACCOUNT_KEY | deployment env (opaque id, not a credential) | per-platform stream legs shared by each bridge's NORA_BRIDGE_ACCOUNT_KEY and the projection publisher's <PLATFORM>_BRIDGE_ACCOUNT_KEY | artifact account_key equals the configured leg |
| LIFE360_* and maps refs | credentials | presence and configured Nora geocoding; scoped aliases | collector authenticated refresh/readback |
| GOOGLE_OAUTH_*, Tavily/Exa, Steam, Giphy, MiniMax | credentials | Nora integration constructors / explicit native env | enabled integration's read-only functional operation |
| GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON | credentials (inline JSON or host `.json` canonicalized by `secret_delivery`) | Nora Vertex AI image generation and Gemini TTS (`[google_cloud]`); projected via `secret_delivery` | signed JWT token mint + Vertex image/TTS smoke test |
| NORA_OTP_*, MEDIA_ENCRYPTION_KEY | credentials | Nora; the public API door receives NORA_OTP_SECRET and the media key | OTP round trip / synthetic media round trip |
| SENTRY_DSN, LANGFUSE_OTLP_HEADERS | credentials | configured observability readers | accepted synthetic event / authenticated trace read |
| `[providers.<name>] api_key_env` | credentials | named OpenAI-compatible model and media providers; projected via `secret_delivery` | synthetic request transport test; authorized media readback |
| XAI_OAUTH_REFRESH_TOKEN, OPENAI_CODEX_REFRESH_TOKEN | credentials bootstrap only | Nora; existing state/*.json current chain | OAuth contract and keeper tests; state file retained |
| NORA_COMPUTER_TOKEN | credentials | host lifecycle resolves only this key; forwards only COMPUTERD_TOKEN | authenticated computer lifecycle status, then existing command canary |
| operational script credential reads | common resolver | host-local Python process | synthetic/offline input tests; never print resolved mappings |

Each process compares only the credentials it holds itself, so one that is used for two callers in
different processes is noticed by nobody: print a new pair for each row.

Existing Compose owns native image mappings; `scripts/secret_delivery.py` adds
configured aliases to Nora, presence and analytics. The public API door is given the
names the file gives for what it reads: the database, `[obs]`, `[media.rustfs]` and the
media key, `[otp] secret_env`, `[presence] directory_key_env` and `[identity.managed]`. The installed Komodo
wrapper writes private `compose.env` and `compose.json` into `.secret-delivery/`
beside itself (normally `/etc/komodo/nora-deploy/.secret-delivery/`). Its control
directory must be writable and shared at the same path on the host and in
Periphery; the credential source runtime can remain read-only. Direct helper
calls default to `<runtime>/.secret-delivery/` and may select an explicit
`output_directory` instead. The generated directory is mode 0700 and its files
mode 0600. Do not publish Compose config,
Docker inspect environments, generated files or diagnostics. Native infra remains
outside the release-owned image cohort. No shared secret-file mounts are added.

## Platform bridges and the admission projection

To connect, verify or disconnect a single platform on a release host, see
[platforms.md](platforms.md).

Each `[platforms.<p>]` section carries `mode`, `account_key`, `base_url` and
`enabled`. `mode = "bridge"` selects the durable deployment shape — the
standalone `<p>-bridge` process owns the platform session, inbound arrives
over Nora's private door (`POST /v1/intake/operations`) into PostgreSQL, and
the app runs work through `[bridges]` (`lease_seconds`). Any platform with
`mode = "bridge"` needs its `intake_recogniser_env` resolved at boot (or an
explicit `[api.services]` intake entry for that account), and containerized
bridges targeting `http://nora:9110` need `[api] private_host = "0.0.0.0"`.
`mode = "direct"`, which only Signal and Discord have, keeps the in-process
adapter. Never run a direct adapter and a bridge on the same account — that is
two sessions on one registration. WhatsApp and Instagram have only the bridge,
also where the line is left out: Nora refuses `"direct"` there at her start and
says what to write.
`[platforms.telegram]` has only the bridge mode and is off by default; its
bridge holds the bot token (`TELEGRAM_BOT_TOKEN`), so the app never does
([runbook](runbook.md#4b-2-telegram-telegram-bridge)). The one exception is
`webhook = true`, for `nora work-door` alone, where Telegram
[calls her](work-door.md#let-telegram-call-her).

`account_key` is the explicit opaque stream leg. It is configured per
platform AND delivered by env — `<PLATFORM>_BRIDGE_ACCOUNT_KEY` on the
`bridge-projection` publisher and on each bridge — and the env leg must
equal the configured leg when the platform is enabled; a mismatch publishes
a deny artifact instead of a guessed grant. It is an identifier, not a
credential: it lives in `.env`, never in `secret.toml`.

`bridge-projection` is one long-lived process (`entry.py --all`) mounting
`config.toml`, `policy.toml` and `identity.toml` read-only — never
`secret.toml` — and writing `{platform}.json` into the named
`bridge-projection` volume every bridge mounts read-only. It has no
`depends_on` on the app: it keeps publishing while Nora is stopped.
It finds a platform's bridge at `<PLATFORM>_BRIDGE_BASE_URL`, then
`NORA_BRIDGE_BASE_URL`, then the configured `base_url`.

## Host migration and installed files

Native Komodo `nora-releases` owns deployment.
The installed wrapper lives outside the fetched clone. Under its existing shared
deployment lock, back up and replace the installed `komodo_deploy.py` together
with sibling `secret_delivery.py`; retain `verify-deploy.py` and the wrapper's
existing controls. Before updating the installed computer `deploy/computer/nora-computer`,
install this tree's public `scripts/secret_delivery.py` at the runtime root's
`scripts/secret_delivery.py` (relative to the caller: `../../scripts/secret_delivery.py`).
The Komodo sibling copy alone does not install the host admin helper. Then update
the installed computer script from this tree.
Validate `python3 -c "import tomllib"` in Periphery and the host, then compile
the candidate installed scripts before enabling them. Python 3.11+ is required;
if the installed Periphery lacks it, update/rebuild its existing image first; source merge alone
changes none of these installed files. Keep their existing ownership/access.

One repeatable migration command, run first without `--apply`:

```sh
python3 scripts/secret_delivery.py --runtime-root "$HOME/workspace/nora"
# Only after the dry-run succeeds, while holding the installed deploy lock:
python3 scripts/secret_delivery.py --runtime-root "$HOME/workspace/nora" --apply
```

Dry run parses all assignments and the candidate TOML without printing values.
Apply selects configured credential references and native service credentials; general
deployment variables such as TZ remain in .env. It makes a private backup
of config, legacy env, previous secret and the entire
state directory, then atomically writes mode-0600 secret.toml. It retains .env
and leaves all OAuth state untouched. Unsupported dotenv interpolation/encoding
fails for private reconciliation. This command is host-local, not a deployment.

After credential assignments are retired from `.env`, use the installed helper
for host DB reads and other Compose exec operations. These examples require
Python 3.11+ and the helper installed at the runtime root as described above;
installing only the Komodo sibling copy is insufficient:

```sh
python3 "$HOME/workspace/nora/scripts/secret_delivery.py" \
  --runtime-root "$HOME/workspace/nora" --compose-exec -T db \
  psql -U nora -d nora -Atc 'select count(*) from computer_events'
```

`--compose-exec` consumes all remaining arguments and cannot be combined with
`--apply`. It runs `docker compose exec` in the runtime directory, resolving process
environment > `.env` > `secret.toml` (present-empty values win) into the child
environment only. It preserves stdin and exit status, writes no delivery artifacts,
and prints no credential values. The computer lifecycle sync uses the same mode;
its timeout, SQL pipeline and successful-SQL-only offset marking remain intact.
Install both files before retiring overrides, then prove `sync-events --all` and
the DB read on the host. This mode does not validate or deploy configuration;
the Komodo prepare/apply-release path remains the deployment path.

Bare Compose commands (including `logs`, `ps`, and the Makefile
`build`/`up`/`stop`/`logs`/`ps` recipes) are standalone `.env` workflows:
the runtime `.env` must supply the variables required by Compose interpolation.
They do not read `secret.toml`. The helper supports exec only; it is not a
deployment, logs or status CLI. Native Komodo owns application deployment after
cutover; use its installed procedure for recreation and rollback.

Validate settings using the candidate image through the existing network-disabled
wrapper validator. Generate private delivery with `secret_delivery.prepare` in an
isolated mode-0700 candidate runtime and inspect only service/key names, never
values. Validate `docker compose config --quiet` against generated inputs with
output captured privately. Preserve the deployed runtime path and bind mounts.

Write a mode-0600 `config-reload.json` beside the installed wrapper with
`{"files":["secret.toml"]}` (include config.toml when changed), then use native
DeployStack after releasing the outer lock. The wrapper acquires its normal lock,
validates, reconciles and force-recreates credential readers. Editing host .env
alone never changes the environment of an old container. New secret contents
change effective Compose service inputs; the explicit reload handles boot-time
changes even where effective inputs compare equal.

OAuth login now defaults to secret.toml beside --config. Explicit --env-file
retains legacy output. Remove any old bootstrap override before using the new
login value; otherwise the explicit environment precedence wins. Restart through
native Stack. Never copy current rotating tokens into TOML or delete state.
Same bootstrap bytes keep the existing state fingerprint association.

## Secret-free functional readback and recovery

Record image cohort, receipt, process StartedAt and config staleness first. From
inside each recreated reader, load settings and print only provider names, model
IDs, API format and whether required credential references resolve to nonempty
values. Never print the config object, URLs with embedded authentication, secret
mappings, hashes or Docker environments. A fresh Python file read alone proves
neither process configuration nor functional behavior: require StartedAt after
promotion and a relevant successful operation from the running process.

Also verify the relevant actual paths after a change:
Nora model occasion and its trace/model route, read-only DB query, authenticated
bridge read, presence refresh if enabled, portal login, computer status, and
image OAuth keeper refresh outcome without any paid image generation. Check
keeper metrics and current-chain persistence; health alone cannot prove these.
Offline tests do not prove live success.

On failure restore backed-up private files under the installed lock and recreate
only affected readers through native Stack. Keep current OAuth state unless a
separate coordinated state recovery is required: restoring old rotating state
can replay a spent token. Backup scope includes state; restoring it is not an
automatic part of config rollback. Preserve native DB/object-store data paths.

## Local Qwen Cantonese transcription

Voice notes select `speech.stt.model`; wake utterances independently select
`speech.wake.stt_model`. Either accepts `qwen3-asr-hk-0.6b`; existing defaults
remain Whisper noise detection and SenseVoice respectively. The shared
`[speech.stt.qwen] device = "cpu"` defaults to CPU; `"vulkan"` explicitly
requires the physical Radeon render device. It never silently falls back.
The STT service warms the wake engine and Qwen when either role selects it.
An explicit CLI `--model` retains its legacy preload override.

The existing STT image contains same-ABI CPU and Vulkan llama.cpp builds at
`78ffbaa18533c2ed51eab2ef5ae0702330efc3e9`. It verifies the pinned Q8 decoder
and audio projector before loading, using the persistent Hugging Face cache.
Qwen uses mandatory standalone FSMN VAD: valid no-speech returns empty text;
a failed detector, worker or incomplete response fails transcription. Native
Traditional Chinese bypasses OpenCC. VAD-padded speech is partitioned into
contiguous windows of at most thirty seconds. Cuts prefer detected pauses,
then quiet audio frames when VAD spans a pause; no synthetic word timestamps
are returned. `speech.stt.timeout_seconds` bounds queued Qwen work and inference.
Cold model downloads use a separate bounded startup warmup. Audio stays local.

Before GPU activation, refresh the **installed** `komodo_deploy.py` helper
beside the installed verifier using the host migration procedure above; compare
its bytes with the reviewed release source. A repository update alone does not
refresh that helper. Under the existing deployment lock, validate the candidate
private config before changing either selector. The helper derives a non-secret
render-node overlay and numeric supplementary group after image/config validation,
then resolves and validates effective Compose again before recreation. Credential
projection stays credential-only. CPU/legacy selections require no GPU device.
The STT memory limit remains eight GiB with no swap. Activation/config edits and
owned-service recreation are separate operator-authorized deployment actions.
