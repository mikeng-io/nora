---
class: operations
subject: how Nora is operated day to day and recovered when something breaks
owns: []
---

# Nora operator runbook

Content filters default to `[content_checks] enabled = false`. To restore the
retained phone/UUID/coordinate, place/person-name and location audience checks,
set `enabled = true` in the deployment-owned config and restart through the
normal validated deployment procedure. This does not toggle credential or
doctrine protection, or grant a room/unit access. No live config is changed by
the source change. See [the decision](../adr/0030-content-filters-are-disabled-by-default-and-reversible.md).

All example names, account IDs, nicknames and room mappings in this file are
synthetic pseudonyms; replace them with your own installation values.

Operational scenarios and reference commands. SSH examples use `nora-host`, an
alias you configure for your deployment host (see
[Deployment documentation](github.md#deployment-documentation)). Paths under `~/workspace/` are example installation paths; substitute
your own. Loopback addresses refer to the host where each command runs.

Deployment, config recreation and rollback follow
[the nora-deploy skill](../../.agents/skills/nora-deploy/SKILL.md): the
[native Stack](../../deploy/komodo/README.md) owns code, doctrine and recreation.
Never rebuild, retag or recreate the application from the host checkout.

The [deployment ownership map](../../deploy/README.md#ownership-and-entry-points)
identifies the application, infrastructure, observability and computer entry points.
Project `nora` is shared: do not use project-wide teardown or orphan removal
to clean up retired services.

Host exec examples require the [installed secret-delivery helper](configuration.md#host-migration-and-installed-files).
Bare Compose commands below require a runtime `.env` sufficient for Compose
interpolation. Native Komodo owns application deployment.

## 1. "Nora is silent — is she broken or just quiet?"

Silence is the default behavior. Tags, proactive passes and
scheduled delivery can all produce replies; each has its own health signals.
To tell "quiet" from "broken":

1. Check the silent failure rate:
   `nora_silent_failures_total{audience="tag"} / nora_tags_total`, scraped
   from `GET /metrics`. **Target < 1%** (spec E.6) — this is the escape hatch for
   "invisible when broken": failures stay invisible to the group but must stay *visible*
   to the operator. A sustained rise above 1% means tags are failing, not that nobody
   tagged her.

   The graph clock publishes due reminders as `intention_due` occurrences in
   `graph_stimulus`. The proactive poller records the delivery attempt in
   `graph_stimulus_claim`. A busy room leaves its due occurrence available for
   the next poll. Inspect due occurrences and their proactive claim state to
   distinguish a backlog from a completed turn. A rise in
   `nora_proactive_stimulus_parked_total` reports occurrences parked at
   their tenth failed pass, about nine hours after they were due. Until then a
   failed one rests twice as long after each try and is not a backlog. One held
   back by who is in the room is no failure: it is looked at every five minutes
   and never parked, and the `pass_id` of its claim begins with `held:`. `stopped:` marks
   one whose process ended in the turn; it counts nothing and is tried at once.
   `unread:` marks a reflection's input given back because rights or membership could not be
   read: `deferred` counts those tries, each longer apart, and the input is never parked for them.

   ```bash
   curl -s http://127.0.0.1:9100/metrics \
     | grep -E 'nora_silent_failures_total\{audience="tag"|nora_tags_total'
   ```

2. Check `GET /health` — `503` means a required health check failed;
   `200` can still include a platform that is away:

   ```bash
   curl -s http://127.0.0.1:9100/health | python -m json.tool
   ```

   Look at `platforms.<name>.connected`, `store.reachable` and
   `omniroute.last_success_at`. Any of those false/stale explains real silence: a
   platform's stream dropped, the DB is unreachable, or the LLM hasn't answered
   recently.

   **`bridge`** says whether what the bridges hand her is read and worked on. While `ok` is
   false she hears nobody, even with every platform connected: `redis unavailable`, or
   `work unavailable` and `reading unavailable` while the database or the queue is away. She
   goes on by herself once it is back, with everything that waited. `not running` needs a
   restart. The backlog gauges are absent while nothing measures them.

   **Check `platforms` first, not `sse`.** `sse` is Signal's block and only Signal's;
   it is kept top-level because `/health` is additive-only — removing a key is a
   breaking change for anything reading it. `nora_last_event_age_seconds`
   stays unlabelled and Signal's for the same reason. `platforms` has one entry per ENABLED platform. One that is away
   (`connected: false`, or `degraded`, with the reason in `detail`) does not make the HTTP status fail
   while another is live, so inspect those fields even on 200. A platform that is not enabled is ABSENT from
   `platforms` entirely; a platform that is enabled and has never connected is present
   with `connected: false`. Those are different facts and the block distinguishes them.

   **`platforms.<name>.state`** is the platform's liveness (`live`, `degraded`,
   `disabled`; also `nora_platform_state{platform,state}`). A platform whose
   identity could not be resolved (a logged-out or still-starting bridge) is
   `degraded` ALONE: it hears and sends nothing, the other platforms serve, and
   Nora re-resolves it in the background (every 5 s, backing off to 5 min)
   and promotes it to `live` without a restart. Re-pairing the bridge is the
   whole fix. A platform that is degraded, signed out or reconnecting never makes `/health`
   `503` alone; no live platform at all does (docs/design/platform/README.md). A refused credential
   (401/403), a missing bridge bearer or Redis URL, or an unknown `mode`
   still stops startup: those are configuration, not availability.

   ```jsonc
   "platforms": {
     "signal":  {"connected": true,  "last_event_age_seconds": 4.2,  "account": "+852…"},
     "discord": {"connected": false, "last_event_age_seconds": null, "account": "1504…"}
   }
   ```

   **Per-platform liveness, from the metrics endpoint:**

   ```bash
   curl -s http://127.0.0.1:9100/metrics | grep nora_adapter_last_event_age_seconds
   ```

   `nora_adapter_last_event_age_seconds{platform="…"}` is seconds since that
   platform last showed a sign of life — a delivered message, or the gateway
   connecting/resuming. One series per enabled adapter.

   **Alert on the series being ABSENT, not only on it being large.** A
   prometheus label-child is created on first write, so a platform that has
   never once been alive publishes nothing at all — and `grep` returning
   nothing reads as "no problem" when it means "no instrument". Use
   `absent(nora_adapter_last_event_age_seconds{platform="discord"})` alongside
   any staleness threshold.

   The two platforms' ages do NOT mean the same thing. Signal's ticks on every
   SSE envelope, receipts and typing included, so a large age means WEDGED.
   Discord's ticks on messages and on connect/resume, so in a quiet channel a
   large age can simply mean nobody talked — pair it with
   `platforms.discord.connected` from `/health` before concluding anything.

   The older `nora_last_event_age_seconds` (unlabelled) still exists and is
   still **Signal's alone**. It was deliberately not relabelled: `/health`'s
   `sse` block and this series are the pair a Signal-era dashboard already
   watches, and adding a label changes a series' identity. Read the labelled one
   for anything platform-specific; the unlabelled one is a compatibility
   surface, not the general answer.

   **Signal's age counts the keep-alive.** signal-cli sends a `:` comment line about
   every 18 seconds; `SignalListener` advances `last_event_at` on it without
   reaching `on_event`, as the WhatsApp and Instagram heartbeats do, so an age over
   900 seconds on any platform means a silent socket, not a quiet room. The same
   clock feeds `state_of`'s `stale`. What it cannot see: a signal-cli that stays
   connected, keeps sending its keep-alive and delivers no message. That reads as
   alive, exactly as a quiet room does; only a message or a failing send shows it.

   After a restart the labelled `signal` series is absent until the first SSE
   envelope arrives, because `__main__` skips a `None` age and Prometheus creates a
   labelled series on first observation. Absence here means «no event yet», never
   «not instrumented».

   **If every room-scoped tool answers «I can't check» on Discord** — `location_read`,
   `member_list`, `member_search` all `unavailable`, while `/health` shows
   `platforms.discord.connected: true` and messages are clearly arriving — the
   roster read is failing, not the gateway. It has its own failure modes and
   they are invisible in `/health`:

   ```bash
   docker logs nora | grep nora.discord.roster   # JSON lines on stdout
   ```

   - `roster read forbidden for guild …` → the **GUILD_MEMBERS privileged
     intent** is off for the application in the Discord Developer Portal. This
     is the single most likely Discord misconfiguration and nothing else
     surfaces it: the gateway is healthy, messages flow, and only the REST
     members endpoint 403s.
   - `has at least 1000 members — this roster does not paginate` → the guild is
     too large for the current unpaginated read, and every room-scoped tool
     stays `unavailable` there until pagination lands.
   - `is not '<guild_id>/<channel_id>'` → a malformed `id` in `policy.toml`.

   All three degrade honestly (R-5) rather than guessing — which is exactly why
   they are indistinguishable from the guard working correctly without reading
   the log.

3. Check whether she is **refusing on purpose**. Deny-by-default means a correct,
   healthy Nora can be completely silent because `policy.toml` does not list the room or
   the person. Both refusals are counted, so this is one command:

   ```bash
   curl -s http://127.0.0.1:9100/metrics | grep -E 'nora_denied_(conversations|senders)_total'
   ```

   - `nora_denied_conversations_total` rising → the conversation is not in `policy.toml`,
     or the message was private: none is recorded or answered yet (the log line says
     which, and never carries the number).
     Nothing from it is recorded either (the room gate runs before the audit write), so
     the audit DB will show no trace of it at all. Run `nora groups` to see the group's
     name beside the id you need to add.

     The trace of one message ends in the span `ingest`, which says how it ended. For
     all of them, every ambient message reports its ending on `nora_ingest_outcomes_total`, labelled by platform,
     conversation type and outcome — that counter is where «what happened to the
     messages» is answered, and it is the one that distinguishes an ordinary recorded
     message from a tag, a refusal, or a dropped audit write:

     ```bash
     curl -s http://127.0.0.1:9100/metrics | grep '^nora_ingest_outcomes_total'
     ```
   - `nora_denied_senders_total` rising → the room is allowed but the sender is not in
     that entry's `persons` list. The message **is** audited, so it is visible in
     `messages`; it just was not answered.

4. Check whether she is answering but **remembering nothing**:

   ```bash
   curl -s http://127.0.0.1:9100/metrics | grep nora_unmapped_senders_total
   ```

   A rising count means senders are resolving to no person in `identity.toml`. This one
   is deceptive: Nora still replies and still addresses them by their Signal profile
   name, so she looks completely normal while nothing they say enters memory. If you have
   edited `identity.toml`, check `nora_config_reloads_total{file="identity.toml"}`.
   A valid edit applies within three seconds; `refused` keeps the last good version.

5. Check whether she still knows **who she is**. This one does not make her silent — it
   makes her answer *herself*, which is worse:

   ```bash
   curl -s http://127.0.0.1:9100/metrics | grep -E 'nora_identity_aliases|nora_identity_enrichment_degraded_total'
   ```

   `nora_identity_aliases{platform="signal"}` is the number of id forms Nora recognises
   as her own. **Alert on `== 1`.** One means enrichment produced nothing beyond the
   phone number in `platforms.signal.account`, so R-12 ("never treat my own message as a
   tag") has collapsed from a set-membership test to a plain string equality — and a
   self-send arriving under her ACI would be handled as somebody else's tag.
   A healthy Signal start reads **3**: phone, ACI, PNI. A `username` is never a
   matchable identity on any platform: a handle its owner can rename, and that
   somebody else can then claim, must never resolve a person. The
   `..._degraded_total` counter's `reason` label says which half failed: `unreachable`
   (the daemon), `no_self_contact_row` or `no_phone_number_identity` (the daemon answered
   but not in the shape we parse — suspect a signal-cli upgrade).

   Both series exist so that a fallback to the phone number alone is never
   invisible: signal-cli does not serve `GET /api/v1/accounts` (see "Facts that
   cost hours to learn" below).

If the silent-failure rate is low, `/health` is `200`, neither denial counter is moving,
and `nora_identity_aliases` is above 1, the tag path shows no failure. Check the
proactive and scheduled paths before concluding she is quiet.

## 2. "A doctrine edit broke her"

Production Stack `nora-releases` uses image-baked doctrine and Dreamer. A host
`git pull` changes neither. Ship corrections through the release path below.

## 3. "Rollback"

The normal path is the installed Komodo Stack `nora-releases`. A fix merges to
master; every releasable push prepares patch metadata and enables exact-head
auto-merge after required checks. Release-please publishes the merged metadata;
minor and major are owner dispatches, and a breaking range ships with its host
change in the notes (`nora-release`). Publication triggers `release-images.yml`;
a complete image build commits `compose.json` and `release.json` to `deployments`.
The enabled `nora-release-poll` Procedure calls `DeployStackIfChanged` every ten
minutes. The installed wrapper deploys and writes `release-deploy.json`.

Rollback: revert the selecting commit on `deployments`, then wait for the poller
or run native `DeployStack` manually. The wrapper refuses only an identical failed
fingerprint and does not enforce version order. This does **not** roll back the
database schema (migrations upgrade to head on startup) or host config. Check
compatibility before selecting an older bundle; otherwise roll forward or use a
coordinated database restore (section 9). Preserve failed-attempt evidence;
see [Komodo recovery](../../deploy/komodo/README.md#failure-and-recovery).

`~/workspace/nora` is still the live runtime root for private config, `.env`,
`data/` and `state/`; database, RustFS, Prometheus, Alertmanager and embedder still
use it as their Compose root, and the computer unit's `ExecStart` points there.
**Do not delete or reset it.**

## 3b. After every Komodo deploy

Compare `deployments`' `release.json` (version, source SHA and image digests),
`/etc/komodo/nora-deploy/release-deploy.json`, all owned services' live images,
and Nora's `/app/nora/version.json` stamp. Confirm service health and zero
restarts after recreation. The wrapper performs these checks under the shared
lock; a publication workflow or a prior receipt alone is not live proof.
Unchanged image/effective service config preserves container IDs; a host bind-file
content change alone does not recreate a process. After a validated `config.toml`
edit, or an identity or policy edit whose reload reports `restart_required`, write
the scoped `config-reload.json` request under the shared lock, then release it
before native `DeployStack`. An ordinary identity or policy edit hot-reloads within
three seconds and needs no request; read its `applied` outcome (section 9). See
[the installed deploy procedure](../../.agents/skills/nora-deploy/SKILL.md) and
[the file reload contract](../../deploy/komodo/README.md#loaded-once-host-file-reload).

## 4. "An alert arrived in the Discord review channel"

SigNoz evaluates the rules in `nora-observability:deploy/signoz/alerts/rules.yaml` (`nora-observability:scripts/signoz_provision.py` puts them live; retired `deploy/prometheus/` +
`deploy/alert-bridge/` in this change) and its slack-format channel posts the
result into the review channel.
`PlatformSilent` is the SSE-silence one — no adapter event for 900 seconds — and the
rest are in `docs/operations/observability.md`'s table with the incident behind each.

For a Signal alert, inspect the current `signal-bridge` container first:

```bash
docker inspect --format '{{.State.Status}} {{.State.Health.Status}}' signal-bridge
docker logs --tail 100 signal-bridge
curl -fsS http://127.0.0.1:9100/health
```

The container healthcheck measures bridge HTTP readiness; it does not prove a
platform event reached Nora. Compare Nora's platform health with bridge logs and
the durable queue's backlog before attributing silence to either process.
Signal's transport executable lives inside this bridge. Do not start a legacy
standalone `signal-cli` against the same account store.

Then inspect Nora's logs:

```bash
docker logs --tail 100 nora
```

Look for transport failures, queue-reader failures or a process restart. A quiet
room or an empty log is insufficient evidence for recreation. If recovery needs
a restart/recreation, follow the installed [Komodo recovery procedure](../../deploy/komodo/README.md#failure-and-recovery)
for the affected service, preserving the other bridges and admission publisher.
Do not run `docker compose restart` against the installed application.

## 4b. WhatsApp (whatsapp-bridge)

The bridge (`deploy/whatsapp-bridge/`, docs/design/platform/whatsapp.md) is the
transport twin of signal-cli: same private network, same no-published-ports
posture, session on `./state/whatsapp` (chmod 700, never commit). It is only
relevant when `[platforms.whatsapp] enabled = true`.

**Linking again in the web app:** when WhatsApp signed the account out, whoever looks
after the primary unit opens *Manage → This Nora* and presses *Link again*
([how it works](../design/platform/whatsapp.md#linking-again)). The new session is kept in
`state/whatsapp/linked-<number>/`, named by `state/whatsapp/link.json`, and the bridge
restarts once with it. The first pairing, or an account whose earlier number the
bridge does not know, is done on the host as below.

**Pairing (first run, or by hand):** the QR carries a
session secret, so the pairing container runs with its log driver off (a
Compose one-off would send the QR to the container log, and from there to any
log collector). Run from the runtime root; the `whatsapp-bridge` service must
already exist, unpaired or not, because its image is the one used.

```bash
umask 077
IMG=$(docker inspect --format '{{.Config.Image}}' whatsapp-bridge)
mkdir state/whatsapp-new          # fresh and private: never reuse a directory
docker run --rm -it --log-driver none --user "$(id -u):$(id -g)" \
  -v "$PWD/state/whatsapp-new:/app/session" "$IMG" node bridge.js --pair
```

It draws a QR, a fresh one about every 20 s. On the bot number's phone:
Settings → Linked Devices → Link a device, then scan it. The phone-number
pairing code is not offered. Pairing serves no HTTP, so it runs beside the live
bridge, into an empty directory so it cannot mix with an invalidated session.

Then install the new session at the mount root, with the bridge stopped:

```bash
docker stop whatsapp-bridge
[ -n "$(ls -A state/whatsapp)" ] && cp -a state/whatsapp state/whatsapp-backup   # a re-pair
find state/whatsapp -maxdepth 1 -type f ! -name 'lid-mapping-*' -delete   # link.json too
cp -a state/whatsapp-new/. state/whatsapp/
rm -rf state/whatsapp-new
chmod 700 state/whatsapp
docker start whatsapp-bridge
```

The session files must end up owned by the service's user
(`docker exec whatsapp-bridge id -u`); on a host where the operator is another
user, `chown` them. Confirm that `whatsapp` is connected in Nora's `/health`, keep
the backup private (it holds the old credentials) and delete it once the new
session has run for a day. Losing `./state/whatsapp` loses the pairing, not
history (the audit DB is the record).

**Admitting a WhatsApp room:** get the group JID (`...@g.us`) from the audit
DB or the bridge's logs, add a `[[conversations]]` entry with
`platform = "whatsapp"` to policy.toml through
[nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change)
(a validated copy in place, then the hot-reload readback). Confirm `/health`'s
`config.policy.disk_mtime` matches the edited file. A private chat
cannot be listed; the file is refused.

| Failure | Symptom | Action |
|---|---|---|
| WhatsApp protocol update | bridge reconnect loop / messages stop | bump the Baileys pin in deploy/whatsapp-bridge/package.json, rebuild, re-pair if the session was invalidated |
| Phone offline >~14 days (operational lore, not an SLA) | device unlinked | re-pair with the command above |
| Session dir lost/corrupt | the bridge's `sign-in` is `signed_out`, and Nora's `/health` says so for `whatsapp` | re-pair (no data loss) |
| Account restricted (ban) | login throttled/rejected | stop using the number; evaluate cause (docs/design/platform/whatsapp.md, posture) |
| Network blip | transient disconnect | self-heals; the bridge reconnects with backoff |

The container healthcheck only proves the HTTP layer serves (curl exists in
the image precisely because node:24-trixie-slim ships none). The real detector is
Nora `/health`'s per-platform `last_event_age_seconds` — the bridge emits
SSE heartbeats so a dead WhatsApp socket ages that value in a quiet room,
and the `PlatformSilent` rule alerts on it (`nora-observability:deploy/signoz/alerts/rules.yaml`,
delivered to the Discord review channel; there is no host watchdog script). `dropped_events` on the bridge's
`/health` (and a WARNING in Nora's log) means inbound events were discarded
while Nora was disconnected — audit rows were lost; that is counted, never
silent.

## 4b-2. Telegram (telegram-bridge)

The bridge (`deploy/telegram-bridge/`, docs/design/platform/telegram.md) is the
bot's only reader. It is off by default and not in `docker-compose.yml`; its
service is the overlay `deploy/telegram-bridge/compose.yaml`. It publishes no
port: it long-polls the Bot API over outbound HTTPS. This version receives and
answers text; media arrives as sent and unavailable.

**Setup:**

1. In @BotFather: `/newbot`, then keep the token it prints. The token is the
   bot's whole credential: put it in `.env` as `TELEGRAM_BOT_TOKEN`, never in a
   file in the repo, a ticket or a chat.
2. In @BotFather: `/mybots` → the bot → Bot Settings → Group Privacy → Turn
   off. With privacy on, the bot receives only what is addressed to it, so the
   room's record is never complete.
3. Add the bot to the group. Open the group at `web.telegram.org/a/` and copy
   the number after `#` in the address, minus sign included (the `/k/` version
   drops part of it). The bridge cannot tell you the id: a room that is not
   admitted yet leaves no trace. Add a
   `[[conversations]]` entry with `platform = "telegram"` to policy.toml
   through [nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change).
   A group that becomes a supergroup gets a new id: list the old one in
   `also_ids`. A person who may write to her privately needs their numeric
   `user_id` (the positive number the same address shows for them) under `[[persons.<id>.telegram]]` in identity.toml and a grant.
4. Set `TELEGRAM_BRIDGE_ACCOUNT_KEY` in `.env` and the same value as
   `[platforms.telegram] account_key` in config.toml, with `enabled = true`.
   Run `nora auth service` twice: the first pair goes in `.env` as
   `TELEGRAM_BRIDGE_CREDENTIAL` and `TELEGRAM_BRIDGE_RECOGNISER`, the second as
   `TELEGRAM_BRIDGE_PROJECTION_CREDENTIAL` and
   `TELEGRAM_BRIDGE_PROJECTION_RECOGNISER`.
5. Start it with the overlay:
   `docker compose -f docker-compose.yml -f deploy/telegram-bridge/compose.yaml up -d --build telegram-bridge bridge-projection nora`.
   Nora is recreated with it, as she needs the credential and reads the new platform.

**Not on a Komodo-managed host yet.** The release pipeline neither builds this
service nor knows the overlay, so the next release would recreate
`bridge-projection` without the Telegram leg and every Telegram message would
then be refused.

| part of `system/health` | Meaning | Action |
|---|---|---|
| `sign-in`: `token_refused` | Telegram refused the bot token; the app refuses to start with it | replace `TELEGRAM_BOT_TOKEN`, recreate the bridge |
| `session`: `unreachable` | Telegram cannot be reached; retried with backoff, Telegram only degraded | wait; check the host's egress |
| `capture`: `webhook` | a webhook is set on the bot, so updates cannot be read | remove it yourself if it is not wanted (the bridge never does), recreate the bridge |
| `capture`: `second_reader` | another process reads this bot's updates | stop the other reader, recreate the bridge |
| `capture`: `admission_unavailable` | `/bridge-projection/telegram.json` is missing, unreadable or withheld (`access_unknown`); the update is held, not refused | check `bridge-projection` runs with `TELEGRAM_BRIDGE_ACCOUNT_KEY` set |
| `capture`: `standby` | another copy of the bridge holds the reader lock in `./state/bridge/telegram` | expected during a replacement; otherwise stop the other copy |
| `capture`: `journal_broken` | the journal cannot be written or read. Every bridge has this word and tries again every 10 seconds; what it has taken waits in its memory, so do not restart it. Signal's and WhatsApp's receive nothing meanwhile, and Telegram's confirms nothing | free disk or fix permissions under `./state/bridge/`; it goes on by itself, and Signal's and WhatsApp's start anew once. If it stays, the bridge's log says `interior corruption`: a line in the middle is damaged. Keep a copy of the file before you touch it |

Telegram keeps unconfirmed updates for a day; a longer stop is a gap.

## 4c. "Nora says everyone is home" — Life360 refused the collector's login

The presence collector stops recording, and every `location_read`/`location_query`
answer freezes on the last fix. In `docker logs presence`:

```
life360 auth failed: status=403 json=True
life360 read banned/refused: initial authentication failed (failures=N)
```

Read the token endpoint's body once from inside the container. If it says
`{"errorMessage":"Invalid login and password. ..."}` while the password in
`.env` is right, Life360 is refusing the **password grant** for this account.
Once an account's phone number is verified, Life360 blocks the password grant
for it (pnbruckner/life360 README). A cached token keeps working until Life360
revokes it, and every re-auth after that gets this 403. Changing the password
does not bring it back. Switch the
collector to **token mode**:

1. In a browser, sign in at <https://life360.com/login> as **Nora's** Life360
   account (the one `LIFE360_USERNAME` names), not your own.
2. Open DevTools, then Application → Storage → Cookies → `life360.com`, and copy
   the value of `LIFE360_AUTH_TOKEN`.
3. On nora-host, add it to the runtime root's `.env` (never commit it):

   ```bash
   LIFE360_AUTH_TOKEN=<the cookie value>
   ```

4. Recreate the collector: `.env` is loaded once, so use
   [nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change)'s
   scoped reload request naming `.env`, then native `DeployStack`. A plain
   `restart` keeps the old environment.

5. Read it back. `docker logs presence` shows `life360 auth: token mode`, and new
   rows land in `presence_fixes` within a cadence or two.

In token mode the password is never POSTed. When Life360 stops accepting the
token, the log reads `access token rejected — replace LIFE360_AUTH_TOKEN` and
`nora_presence_auth_alarms_total{reason="token_rejected"}` climbs. The collector
backs off rather than falling back to the password, so repeat steps 1–4. Unset
the variable to go back to password mode.

## 4c-2. "She can't open shared files" — Nora's Google sign-in

Nora has ONE Google identity (`[google]` in `config.toml`, three variables in
`.env`: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`,
`GOOGLE_OAUTH_REFRESH_TOKEN`), shared by every Google service she uses
(shared files today, docs/design/computer/external-files.md §4). API keys such as the Maps key
are separate and live with their feature.

- **Every Google service answers `unavailable`** and
  `nora_google_invalid_grant_total` is rising (or the log says `invalid_grant`):
  the refresh token is revoked or expired. A consent screen left in Testing
  expires it after 7 days; set it to In production.
- **One service answers `unavailable` and the others work**: the log says the
  sign-in "lacks the scope …". The refresh token was granted without that
  service's scope (usually a service added since the last sign-in).
- **The fix for both:** on a machine with a browser, run
  `uv run python scripts/google_auth.py` with the same client, sign in as
  the dedicated Google account configured for your deployment, approve every scope it lists, and put the printed token in
  nora-host's `.env` as `GOOGLE_OAUTH_REFRESH_TOKEN`. Then recreate the container
  (nora-deploy): `.env` is read at start.

## 4d. "The cognition loop is not healthy"

There is no health command and no cognition alert. Read the rows: `cognition_wake_outcome` (outcome,
cause, detail per wake), `cognition_session`, and `stimulus` for what waits. The gauge
`nora_stimulus_pending_age_seconds{unit}` is the oldest stimulus that could wake a unit.
Use `/app/.venv/bin/python`, not `uv run`, in the container: `uv run` installs the dev
extras over the live venv.

**What a restart does to a session (since the cut-over's PR-7).** Before it, nora had
no SIGTERM handler: `docker stop` killed the process on the spot, `App.shutdown` never
ran, and a session in flight left its wake open, holding its unit for the rest of
`[cognition] session_timeout_seconds` (3,900 s) and then counting as a failed session.
Now `nora.__main__.run_until_stopped` handles SIGTERM and SIGINT: the adapters and
loops stop (no new wake starts), a session already running gets 30 s
(`SESSION_SHUTDOWN_GRACE_SECONDS`) to finish, then it is cancelled and records its
wake `cancelled` with a `restart` detail, which frees its unit and returns its stimuli
to pending; the model client and the store close. Compose gives the `nora` service
`stop_grace_period: 75s` for that. A **second** signal ends the process at once. If
the process was killed anyway (SIGKILL after the grace, the host rebooting), the next
process **reclaims at boot**: every wake with no outcome that was recorded before it
started is recorded `cancelled` / `restart`.
A `cancelled` outcome neither counts toward the failure backoff nor strikes a
stimulus, so a restart never penalises a unit. Read the cause in
`cognition_wake_outcome`: `outcome = 'cancelled' AND detail LIKE 'restart%'`. **Not
covered:** a tag turn or a Dreamer pass in flight at the stop ends with the process, as
before; the stop does not wait out a 360 s turn.

Monitoring reload remains outside the Komodo application release path.

**Putting a rule change live.** The rules live in
`nora-observability:deploy/signoz/alerts/rules.yaml` and are APPLIED, not bind-mounted, so a rule
change is: edit the file, run the provisioner against the backend, read back.

```bash
export SIGNOZ_API_KEY=...        # the same key provision used (SigNoz UI → API Keys)
cd ~/workspace/nora-observability   # the nora-observability repo, not this one
uv run python scripts/signoz_provision.py --api http://localhost:8080
# upserts are idempotent on the rule name; list returns non-200 -> it stops, never blind-POSTs
```

**Known limits.** There is no dead-man switch (`docs/operations/observability.md`, «What this
pipeline cannot say»): nothing says so if the SigNoz backend itself stops —
`IngestionSilent` is evaluated BY the backend and cannot report its own death.

## 4e. The platform bridges and the admission projection

SigNoz's bridge rules page on retained work or uncertain actions immediately,
and on waiting/pending age above 300 seconds sustained for five minutes.
Repeated unavailable queue inspections must also persist for five minutes.
These use the existing queue gauges and inspection counter, not stream length
or metrics-endpoint health as a proxy for completed work. Read the retained
work/action before retrying; an uncertain action may already have taken effect.

**A queue entry Nora can never record is set aside.** Its platform goes on; the entry is
retained work without an event, so the rule above pages. `system` health counts it as
`set_aside` on its platform, and the log line `set_aside` has its reason. Its bytes are a
message: never print them into a log or a ticket.

```bash
docker compose exec -T db psql -U nora -d nora -c "SELECT id, platform, created_at, result,
  payload->>'stream' AS stream FROM bridge_work WHERE state = 'failed_retained' AND result ? 'set_aside'"
```

`unknown_version` or `unknown_kind` on many entries means a bridge newer than Nora: deploy
Nora, then hand them in again, the oldest first. Handing in puts the same bytes at the end of
the stream, so she answers them as a message that arrives now; then close the row, which ends
the page and keeps the evidence. A hand-in that fails leaves the row open: `-e` makes
`redis-cli` fail when Redis answers with an error.

```bash
set -o pipefail
docker compose exec -T db psql -U nora -d nora -Atc \
  "SELECT payload->'fields'->0->>1 FROM bridge_work WHERE id = $ID" | base64 -d |
  docker compose exec -T redis sh -c 'REDISCLI_AUTH="$NORA_REDIS_PRODUCER_PASSWORD" \
    redis-cli -e --user nq-producer -x XADD "$1" "*" e' sh "$STREAM" &&
docker compose exec -T db psql -U nora -d nora -c \
  "UPDATE bridge_work SET state = 'cancelled' WHERE id = $ID AND state = 'failed_retained'"
```

SigNoz deployment identity comes from each bridge image's baked
`OTEL_SERVICE_VERSION`; reused images retain their own build version. The
backend's private `NORA_DEPLOYMENT_ENVIRONMENT` names the deployment environment
for otherwise unstamped spans. Compose refuses an unset or empty value. Set it
from the deployed configuration, never from the latest application release number.

`bridge-projection` is the independent publisher every bridge reads before
capturing a message body or attachment. It is one container (`entry.py --all`)
writing `/bridge-projection/{platform}.json` into the named volume all four
bridges mount read-only. It has no `depends_on` on `nora` — it keeps
publishing while the app is stopped, by design.

App-only releases reuse the bridge and publisher image digests. Their build
fingerprints exclude generated application version stamps in `nora/__init__.py`,
`pyproject.toml` and the editable Nora package in `uv.lock`; code, dependencies
and build recipes still invalidate them. Reused images retain their original
build version and provenance.

**Three health surfaces, deliberately split.** `/live` only says the process is
up. `/ready`, which the Compose healthcheck polls, is 503 until config, policy and
identity have loaded and managed grants have answered, and again while those cannot
be read, so a deployment that breaks them is refused. It is 503 too, and names the
setting, while a server is allowed as a whole and the publisher has no credential to
ask that bridge for its rooms. `/health` says
the published files reflect current authorization truth — it reports 503 while
any platform is stale (unloaded config/policy, refused reload, a bridge that
cannot say who she is, unavailable guild directory, failed write, env/config leg
mismatch). A stale `/health` with a ready publisher is information, not a
restart candidate — the last-good or withheld file is what bridges act on.
`/metrics` on the same port exposes the shared registry.

```bash
docker compose exec nora curl -fsS http://bridge-projection:8091/health | jq .
docker compose exec nora cat /bridge-projection/signal.json | jq '{enabled, revision, rooms}'
```

**Reading the artifacts.** `enabled:false` with populated scopes is a
disabled platform's honest deny — consumers gate on `enabled` first.
`rooms` absent a room id means denied: no capture. A `revision` that stops
moving while `/health` says ok means policy stopped changing, not that the
publisher died — `generated_ms` is the write-time check.

| Failure | Symptom | Action |
|---|---|---|
| Publisher down | `/live` unreachable; bridges act on last-good files | restart `bridge-projection`; bridges keep enforcing the last published scope |
| Stale `/health` | `stale: true` + per-file detail in `/health` | read `files`/`self_stale`/`directory.stale`/`key_mismatch` in the JSON — each names its cause |
| Leg mismatch | `key_mismatch` + `enabled:false` for one platform | align `<PLATFORM>_BRIDGE_ACCOUNT_KEY` with `platforms.<p>.account_key` |
| Redis ACL refusal | bridge or app `NOPERM` on `nq:*` | the role passwords in `.env`/`secret.toml` must match the redis container's generated ACL — rotate together |
| Settings do not load | the container is unhealthy; `/health` says `settings: kept` or `withheld` | read `config load refused` or `policy/identity load refused` in its log and repair the file; the next tick republishes. `kept` ends a day after the last confirmation; from then on, and at once when `withheld`, messages are dropped and counted in `nora_bridge_access_unknown_drops_total` |
| A server allowed as a whole was never read | `/health` says `directory.stale: true`, and the log says `the bridge has not told the rooms of a server that is admitted whole`; the list on disk stays for a day after it was last confirmed, or is withheld as `server_unread` | if `/ready` names a setting, set it and recreate `bridge-projection`; otherwise see why the bridge does not answer. It asks again by itself |
| Managed grants cannot be read | the container is unhealthy; `/health` says `grants_unreadable: true`; every list is withheld at once | read `the managed grants cannot be read` in its log for the kind of error; check Keto, then `NORA_ACCESS_READER_DB_PASSWORD` and the role's [grants](ory.md#the-bridges-access-list); it asks again by itself and republishes |

## 5. "Which doctrine produced this reply?"

Every reply's log line and trace carry `doctrine_sha256` — the sha256 of the doctrine version
active for that specific tag, computed at `DoctrineStore.get()` time. Find the tag by its
`tag_id` (or by time) and read the hash straight off that line:

```bash
docker logs nora | grep doctrine_sha256 | tail -1
```

The same value is also reported live in `GET /health` (`doctrine_sha256` field) and as an
OpenTelemetry span attribute, so you can confirm whether the *current* running doctrine
matches the one that produced a given historical reply, or whether it has since been
hot-reloaded to something else.

## Note: log names

Logs come from per-stage loggers (for example `nora.ingest.audit`,
`nora.engagement.pipeline`, `nora.app.runtime`), not one fixed name: match the
JSON line's `logger` field with `"logger": "nora\.` in saved queries. The audit
write failure logs `"audit append failed"`.

## 6. Tracing

The tracing backend, its endpoint and how to read a span back are owned by
[observability](observability.md); verify after any change here, do not assume.
`headers_env = "LANGFUSE_OTLP_HEADERS"` names the credential, passed to the
container by `docker-compose.yml`.

**Design points worth not breaking:**
- The exporter is **HTTP/protobuf**, not gRPC; the gRPC exporter package is not installed.
- `headers_env` names an environment **variable**, never the value (DEC-8). There is no
  `${VAR}` interpolation in this config system.
- Compose passes `LANGFUSE_OTLP_HEADERS` with `:-` (optional), not `:?` (required),
  because **tracing is never load-bearing**: an unset credential must degrade to
  no-auth, not refuse to boot. `test_a_wrong_setting_costs_the_traces_and_never_the_process`
  pins the same property for a wrong setting.
- `trace_attributes` emits **provenance only, never message content** — there is a
  dedicated test. `doctrine_sha256` on every span is DEC-5's trace-to-prompt linkage.

**If traces stop appearing:** check the container log first. A 401 or a connection
refusal is logged there and nowhere else, precisely because tracing failures are
non-fatal — so the symptom is silence, not an error.

**Rollback:** set `exporter = "file"` in `config.toml` and restart. No data migration,
no schema change.

## 6d. "Did the transport throw away her reasoning?" — `reasoning_strip_log`

**What it watches.** Strands' Chat Completions formatter does not carry
`reasoningContent` in a multi-turn position; ADR 0011 records that transport
limitation. Every provider `nora.agent.factory` builds puts each assistant
message's reasoning back on the wire as the `reasoning` field
(`nora.agent.reasoning_carry`); the upstream reads that field and discards
`reasoning_content`. The watch judges the request the model actually formats (a
block counts as carried only when its text is in a `reasoning` field), so a
`dreamer:*` row at `low` reads `strips = 0` with `chances > 0`: that is the carry
working, not a blind instrument. A non-zero `strips` is a block the carry could
not place (a reasoning-only or redacted block), and is news.

**Read the table, not the counter.** `nora_reasoning_strip_total` exists and is
useful inside one uptime window, but it resets on every deploy, and an absent
series there means "nothing since the last restart" — never "never happened".
The durable answer is in Postgres.

```bash
docker exec nora-db psql -U nora -d nora -c "
  SELECT path, model, reasoning_effort,
         count(*)                   AS turns,
         sum(continuation_calls)    AS chances,
         sum(strip_calls)           AS strips,
         sum(stripped_blocks)       AS blocks,
         round(100.0 * sum(strip_calls) / nullif(sum(continuation_calls),0), 1)
                                    AS pct
  FROM reasoning_strip_log
  WHERE created_at > now() - interval '7 days'
  GROUP BY 1,2,3
  ORDER BY 1,2,3;"
```

`path` is one of `tag`, `heartbeat`, `proactive` or
`dreamer:<adaptor>` — every loop that speaks, plus one value per Dreamer
adaptor. **`proactive` and `dreamer:proactive` are different loops sharing a
word**: the first is a self-written reminder coming due and may speak into a
room; the second is a background research pass that holds no act verb.

**How to read it, and the four traps.**

- **`chances` is the denominator and it is the point.** `strips = 2` is a
  catastrophe at `chances = 2` and a rounding error at `chances = 200`; a
  reading without its denominator settles nothing.
- **`pct = 0` at `reasoning_effort = 'none'` means IMPOSSIBLE, not healthy.**
  A path emitting no reasoning cannot have any stripped; read each path's
  configured effort before reading its row.
- **No rows for a path is not a zero.** A row is written only for a turn that
  went MULTI-TURN, so a path with no rows had no tool-using turns in the
  window — check `nora_tool_call_log_writes_total` or the tool log before
  concluding anything.
- **`model` is the OmniRoute ALIAS and cannot see a combo repoint.** It is
  `[llm] model`, copied into the provider at startup, so when the combo behind
  `nora` is repointed upstream this column reads `nora` on both sides. The
  served model id does not reach the seam that writes these rows at all. Use
  OmniRoute's own logs for that question; use this column only for a change of
  ALIAS (a second tier, an eval run against `nora-gate`).

**`strips` is how OFTEN, `blocks` is how MUCH.** They are different questions
and the second has no other source: `strips` counts requests the transport
stripped, `blocks` counts the DISTINCT reasoning blocks lost. Two strips of one
block is a short loop re-sending the same reasoning; two strips of two blocks
is a loop that reasoned twice and lost both. `blocks < strips` is ordinary and
means re-drops; `blocks` climbing faster than `strips` means longer loops.

**After an effort or config change**, the same query with
`date_trunc('hour', created_at)` in the GROUP BY is the before/after —
`reasoning_effort` records what the request actually carried rather than what
config said. For an upstream combo repoint (the other half, and the one this
table cannot see) the before/after is the timestamp alone, read against
OmniRoute's routing log.

**Is the table growing faster than you want?** A row lands for every turn with
at least one continuation call, on every speaking path — not one per adaptor per
day, which is the Dreamer's rate alone. Check the volume and decide retention
against a number:

```bash
docker exec nora-db psql -U nora -d nora -c "
  SELECT path, count(*) FROM reasoning_strip_log
  WHERE created_at > now() - interval '1 day' GROUP BY 1 ORDER BY 2 DESC;"
```

The row is ten small columns and one index entry: on the order of 100 MB a year
at 1,000 qualifying turns a day, 10 MB at 100. There is no sweep, deliberately —
pruning is a retention judgement, and the window this table answers over is
longer than one deploy.

Nothing acts on this signal, deliberately: the drop is deterministic, and a
retry would turn a request-shape incompatibility into an apparently
intermittent one. The fix is the request shape itself (the carry above). See `docs/adr/0013-the-reasoning-strip-is-counted-in-postgres.md`.

## 7. "Where do eval results live?"

The v1 runner prints the path to the private run receipt. The
[eval SOP](eval-sop.md) owns preparation, approvals, the run and receipt
readback. Retain the receipt and exit code with the planned source revision.
Use trace readback to inspect the underlying execution evidence.

## 8. "Who is this, and which group is that?" — the control plane

`nora groups` and `nora persons pending` are read-only. Neither writes a file,
neither writes to the daemon, and both work with the Nora container **stopped**
— the 3am path is docker, an editor and these. Neither needs
`OMNIROUTE_API_KEY`; listing group ids has nothing to do with the LLM.

`nora persons recognise <person id>` writes: it says yes to face recognition for one person who has
asked for it, also after they had turned it off. Run it only when they asked: without a yes nobody is
learned or named. It is refused where people sign in, because there only they may say yes, under You.
What was learned of somebody before they turned it off stays erased.

Before `members = "included"` or `group_pictures = true`, run `nora persons recognition-check` in
Nora's container. It changes nothing and prints counts alone: how many group rooms hold an
unregistered account, by platform, and how many members would be included. A room counts by its member
list as Nora last recorded it, so one she never read says so. While such an account is there,
she [tells no name](../design/media/consent.md#who-hears-a-name) in that room; a bot nobody
registered is one too.

Nora and the public door each read `[media.recognition]` when they start. When `members` changes,
restart both together: until then one tells people that they are included while the other still asks
them, or learns them while the web app has not told them.

`nora config set/get/unset/validate/path --config <path>` is the WRITE surface (`path` prints the resolved config location):
schema-validated, atomic (tmp + rename), prints the diff, and prints a Compose
restart command without executing it. Do not run that command; apply the change
through the installed procedure (section 3b).
It never writes credential values: they stay in `secret.toml` or the environment
([configuration](configuration.md#source-and-schema)). A config edit still takes
effect only on restart.

```bash
uv run nora groups              # every group, its id, and whether policy allows it
uv run nora persons pending     # senders Nora could not map, with paste-ready stanzas
```

(`nora` is a console script declared in `pyproject.toml`; `uv run` is what puts
it on PATH from a bare shell. `uv run python -m nora …` is identical.)

**`nora groups`** answers "I cannot tell which group id is which". It prints
each group's name beside the base64 `conversation_id` you need for
`policy.toml`, marks it ALLOWED or DENIED, and emits a paste-ready
`[[conversations]]` block for the denied ones.

**`nora persons pending`** answers "who is this ACI?". It lists every sender in
the audit DB that maps to no person, correlated into **accounts** rather than
raw ids — under sealed sender the same account arrives as a phone number on one
message and an ACI on another, and filing those as two pending entries would
walk you straight into the duplicate-block startup error. Correlation uses the
group rosters as well as `listContacts`, which matters more than it sounds: on
this deployment only **3 of 83** contacts carry both a number and a uuid, while
every group member does.

**Adopting somebody is just editing the file.** Paste the stanza into
`identity.toml`; new messages resolve after hot reload. Lazy adoption runs at
the next startup and resolves their earlier audited messages so those can enter
memory. Nora never writes `identity.toml` herself (D6).

With `[identity] backend = "managed"`, neither command reads people from the files: `groups` still
shows which rooms the policy declares and says that the identity service holds who may speak, and
`pending` refuses, because accounts are [registered without an edit](../design/identity/registration.md).

```bash
$ uv run nora groups
ALLOWED  Example group
         id = <group-id-from-your-signal-daemon>
         member=yes  members=3
         policy: labelled "Example group", persons = ['example-user']
```

If the daemon is unreachable, `groups` exits 1 with the two commands to run;
`pending` still works but loses display names and says so — with no roster to
correlate against, one person's ids may appear as several entries.

## 8b. "She says the wrong version" (or can't check)

Compare the selected `deployments` branch's `release.json` version and source
SHA with `/etc/komodo/nora-deploy/release-deploy.json` and the live image stamp:

```bash
docker exec nora /app/.venv/bin/python -c \
  'import json; print(json.load(open("/app/nora/version.json")))'
```

All three must identify the selected release; also compare manifest image digests
with every owned service's running image and health. A newer GitHub Release may
still be building or awaiting the next ten-minute poll. Read publication and
Komodo failure state before claiming success; do not rebuild the host checkout.

## 8c. Deferred delivery (`compute_jobs`)

Sub-agent jobs and MiniMax video generation write the deferred-delivery
outbox when their backends are enabled. `ComputeJobPoller` polls those backends
and delivers completed work through the fire path in the originating room.
Inspect both the job row and delivery counter when a promised result is missing.

```bash
curl -s localhost:9100/metrics | grep nora_compute_jobs_delivered_total
python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T db psql -U nora -d nora -c \
  'select id, state, created_at, completed_at, error from compute_jobs
   order by created_at desc limit 10;'
```

| outcome | what happened | what to do |
|---|---|---|
| `sent` | she delivered it | nothing |
| `deferred` | a turn held the room on that tick, or the room's hold was lost before she said anything | nothing — the row is (again) `PENDING` and the next tick retries. Climbing without ever reaching `sent` means the room's slot is never freeing; read `room_hold` below, not compute |
| `failed_error` | the turn raised, **or** recovery resolved the row. `error` on the row says which: `process crashed mid-delivery` (`FIRING`) or `lost track of this job across a restart` (`PENDING`) | a row is recovered once the process that owns it is gone: at the next start after a clean stop, or within one lease (`compute_job_lease.leased_until`, 60 s) after a crash, because a backend's job registry is in-memory. A video row is adopted by another process instead. Nothing retries; the request has to be made again |
| `failed_policy` / `failed_timeout` | the fire turn itself was refused or cut off | policy refusal or turn deadline reached |

**Nothing here is retried** once she may have spoken. One job, one delivery,
ever — the same at-most-once rule reminders hold.

**The room's slot (`room_hold`).** Every path that speaks in a room — a tag, a
room command, a proactive turn, a job delivery, a lost-job notice, a relay, an
approved draft, a link notice — first holds the room through one row in `room_hold`: the room (the policy
room's `platform:primary_id`), the holder and `held_until`, on Postgres's
clock. The holder renews it every 15 s and deletes it when done, a clean stop
included. After a crash nobody deletes it: the room stays held, and its turns
wait or defer, for up to 60 s until `held_until` passes. A row whose
`held_until` is in the past is free.

```bash
python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T db psql -U nora -d nora -c \
  'select room, holder, held_until, held_until < now() as expired from room_hold;'
```

**A unit's reflection and an operation's identity (`work_hold`).** The same
shape, one row per held thing: `wake:<unit>` while a reflection pass runs in
that unit, or `operation:<digest>` while a submission on an operations path
that several owners share waits for its owner's answer (the digest hides the
id and the person). A reflection pass renews its row like a room's; a
submission does not, and holds it for at most 60 s. After a crash the unit
waits up to 60 s before any process reflects on it again, and a submission of
an identity another process holds answers *unavailable* after 5 s.

```bash
python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T db psql -U nora -d nora -c \
  'select work, holder, held_until, held_until < now() as expired from work_hold;'
```

The poller needs `[compute] enabled = true`, an enabled backend and a live fire
path. `[subagent]` needs its Dreamer model and budgets; `[video_gen]` needs the
MiniMax key and media storage. Enabling compute alone with no backend logs a
warning and starts no poller. Check the relevant backend's configuration first.

## 9. "Where does everything live?" (read this first, months later)

One tree. If it is not under `~/workspace/nora/`, Nora does not own it.

```
~/workspace/nora/
  docker-compose.yml        every service: nora, db, signal-bridge, whatsapp-bridge,
                            presence, analytics, rustfs, stt,
                            telemetry-backend overlays live in compose.d/ (nora-observability)
  deploy/signal-cli/        Dockerfile + fetch.sh (16K; the 115MB tarball is
                            fetched on demand, never committed)
  config.toml               deploy cadence: ports, models, timeouts
  identity.toml             WHO PEOPLE ARE. gitignored. One
                            [[persons.<id>.<platform>]] block per ACCOUNT — a
                            person may hold several on one platform, and they
                            all resolve to one person_id.
  policy.toml               WHO MAY TALK TO HER, AND WHERE. gitignored, deny by
                            default. She REFUSES TO START if it is missing or
                            allows nothing — running mute would be
                            indistinguishable from working (R-5).
  secret.toml               CREDENTIAL VALUES. gitignored, private to the host;
                            precedence in configuration.md.
  data/                     Nora's own state — media blobs; the record
                            store itself is the db service's Postgres volume
                            (bind-mounted into the nora container as /app/data)
  state/signal-cli/         SIGNAL ACCOUNT: identity keys, sessions, group and
                            contact caches. 1.4MB. gitignored.
```

**Four settings files, four lifetimes, on purpose** ([configuration](configuration.md)).
`config.toml` changes when the deployment changes; `identity.toml` when a human
joins; `policy.toml` when TRUST changes; `secret.toml` when credentials change.
Back up all four. Keeping them apart is what stops an allowlist from being buried among port
numbers where nobody reviews it. Both `identity.toml` and `policy.toml` are
gitignored and bind-mounted read-only into the container.

**Valid identity and policy edits hot-reload within three seconds.** Each reader
validates with its startup loaders and cross-checks, then swaps one holder. Invalid,
missing or allow-nothing policy edits keep the last good version and log WARNING.
`nora_config_reloads_total{file,outcome}` distinguishes `applied`, `refused` and
`restart_required`; `/health` reports a file stale while disk differs from the
last applied content. A change to the policy's primary unit or its
unit/workspace declarations refuses the whole reload and requires recreation.
Always validate a candidate copy, then copy it in place to preserve the mounted
inode. See [the publication contract and restart-only boundary](../design/identity/README.md).

**Storage and credentials.** Compose mounts `./data` at `/app/data` and the
whole `./state` directory at `/app/state` in Nora. Signal session material is
therefore within that mount too; do not assume the container cannot read it.
PostgreSQL uses the `db-data` named volume; RustFS blobs use `rustfs-data`.
OAuth refresh state and messaging sessions must be preserved as credentials.
Back up private `secret.toml` as well as the deployment settings; retain its mode
0600. See the [configuration contract](configuration.md) for credential lifetimes.
Optional audio-controller state is in its own named volume.

**Back up a coordinated set.** Stop writers, dump PostgreSQL and copy both bind
mounts and object storage. Keep the backup outside the checkout, access-restricted
and encrypted at rest. Record the deployed image/source revision with it. The
commands below assume the default `./data` bind source; include any configured
`NORA_DATA_HOST_ROOT` and additional external stores separately.

```bash
BACKUP="$HOME/backups/nora-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
chmod 700 "$BACKUP"
docker compose stop
docker compose start db
python3 ~/workspace/nora/scripts/secret_delivery.py --runtime-root ~/workspace/nora --compose-exec -T db pg_dump -U nora -d nora -Fc > "$BACKUP/postgres.dump"
docker compose stop db
config_files=(.env config.toml identity.toml policy.toml)
[ ! -f secret.toml ] || config_files+=(secret.toml)
tar czf "$BACKUP/config-state-data.tar.gz" "${config_files[@]}" state data
docker compose cp rustfs:/data "$BACKUP/rustfs"
# If voice is installed, preserve its desired-state volume too:
# docker compose cp voice-sidecar:/var/lib/audio-controller "$BACKUP/audio-controller"
```

Check every command's exit code and inspect the archive and dump before resuming
Komodo deployment. The Cognitive Graph lives in PostgreSQL (`db`). Back up the
computer sandbox workspace separately through
[deploy/computer/README.md](../../deploy/computer/README.md#backup-and-restore);
it is not included in this Compose dump.
A restore rehearsal on isolated storage is the verification that the set works.

**Restore:** stop the stack and use the matching image/configuration revision.
Keep the current data until the restore is verified. Restore the archive in the
installation directory, then copy the RustFS contents into its stopped service.
Restore the database with `scripts/restore_database.sh`. It makes the restored
database ready as `nora_restoring` and only then, in one step, renames the current
`nora` aside and the new one to `nora`. It never uses `pg_restore --clean`: when
the database has been migrated past the dump, `--clean` fails on objects that
migrations renamed and leaves the newer tables beside an `alembic_version` that
names the old revision. The script has two modes, named on the command line:

- **`rehearsal --container NAME`** restores into another Postgres container. Before
  touching anything it refuses when NAME is the production container, or serves
  the same Postgres server (a physical copy included), or when production cannot
  be identified.
- **`production --confirm-production CONTAINER_ID`** is this rollback. It refuses
  unless CONTAINER_ID is the production container's full Docker ID. Nothing else
  reaches production, so the rehearsal steps cannot replace the live database.

Production is the one container labelled Compose project `nora`, service `db`. The
script fixes those labels itself, so no Compose file, project setting or inherited
environment can point it elsewhere. It refuses unless exactly one container, in
any state, carries them, and that one is running. It resolves production and the
target again right before its first write and refuses if either changed. Any read
that exits non-zero refuses the run, whatever it printed.

Every writer must be stopped first: a lingering connection to `nora` refuses the run.
The containers and volumes must already exist:

```bash
tar xzf "$BACKUP/config-state-data.tar.gz"
docker compose cp "$BACKUP/rustfs/." rustfs:/data
# If saved: docker compose cp "$BACKUP/audio-controller/." voice-sidecar:/var/lib/audio-controller
docker compose start db
~/workspace/nora/scripts/restore_database.sh production \
  --confirm-production "$(docker inspect -f '{{.Id}}' nora-db-1)" --dump "$BACKUP/postgres.dump"
```

Both modes stop at the first failure and exit non-zero, never restore into a
database that still exists, and compare the restored `alembic_version` with the
dump's. A run that fails or is stopped before the renames leaves `nora` as it was; run it
again, and it drops the unfinished `nora_restoring` itself. If there is no `nora` while a
`nora_before_restore_*` exists, the script refuses and names it: rename the one that was live
back to `nora` first. **If `RESTORED` was not printed but there is a new `nora_before_restore_*`,
that one was the live database:** drop the `nora` beside it and rename it back before you run the
script again, because what was answered during the run may be in it alone. The script never
guesses, because the answers below come from there. Resume only after the script prints
`RESTORED` with the dump's revision.
The renamed database is the evidence of what was replaced; drop it once the
restore is verified.

What people answered to being [recognised](../design/media/consent.md#whose-yes-it-takes)
is carried over from the replaced database, the later answer winning, so a no given after
the dump stands. It is given to every id its person had by then: accounts linked after the
dump are separate people in it.

- **Somebody who said no is not in the dump:** the script refuses before it changes anything,
  because they would be registered anew without their no. Set `[media.recognition] members =
  "asked"`, keep it so, and run it again with `--members-asked`.
- **The dump is older than these answers:** they wait in the table `person_consent_kept`, and a
  migration takes them in when Nora of a later release first starts on that database.
- **`production` with no database to replace:** the answers are lost, and everybody the dump knows
  is turned off until they turn it on themselves. Nobody can tell who said no and is not in it, so
  keep `members = "asked"` then.

For an ordinary config rollback, keep the current OAuth rotating state; restoring
an older chain can replay a spent token. Follow [credential recovery](configuration.md#secret-free-functional-readback-and-recovery).

Resume through Komodo deployment, then verify health, account linkage
and a permitted message. Preserve the complete `state/signal-cli/` directory;
selecting individual account files can lose the device registration.

**Before a signal-cli upgrade:** create and verify a backup outside the checkout,
for example `~/backups/signal-cli-<timestamp>/signal-cli-data.tar.gz`. Store
migrations can be one-way: a backup taken before upgrading is required to return
to the previous version.

### Managed identity activation and recovery

Managed authority activation is operator-controlled. Keep file mode selected
until the integrated capability, data handoff and requested real-platform
acceptance are approved. A merged image or passing health check alone does not
switch authority or prove identity mapping. The
[configuration contract](configuration.md#managed-identity-and-access) owns the
backend and credential references; the
[managed design](../design/identity/README.md) owns identity,
consent and scope semantics.

First enable `[identity.managed] deploy_ory` while the backend is still file
and verify Kratos and Keto are healthy. Follow the
[installed Ory procedure](ory.md#installed-release-services) for the private
network, credentials and wrapper prerequisites. Rehearse the handoff on
isolated generated data and then complete the approved handoff. Preserve
canonical person IDs and retired aliases, exact account groups, memberships,
grant/restriction scopes, historical authorship and privacy preferences. Resolve
duplicates and incomplete operations before exposing dependent access. Validate
the candidate configuration and private secret delivery through the installed
procedure, then obtain operator approval for the concrete source/configuration,
backup set and scope of the switch. Do not substitute manual account reassignment
or stale file fallback for the handoff.

After the handoff, run the local
[operator bootstrap](../engineering/managed-identity-handoff.md#bootstrap-the-first-admin)
to delegate management authority to the approved canonical person at the
chosen workspace or unit. Switch the backend to managed after bootstrap.

The coordinated backup includes PostgreSQL dumps of `nora`, `kratos` and
`keto`, and of `hydra` with its system secret and pairwise salt where the
issuer is installed (with another salt every person is a stranger to every
app), the cluster globals (including role ownership and password verifiers),
and matching configuration, schema, OPL and pinned images. Stop identity
writers, provisioning and reconciliation before capture. Bindings, aliases,
consent, journals, revisions, restrictions and holds stay in one backup set.
Record locations privately. Rehearse into a fresh Postgres with roles restored
before the databases and keep the original stores intact.
Verify canonical accounts, current sessions, scoped denial and retained holds
before resuming writers; reconciliation must not clear another owner's hold.

After the approved switch, verify the running backend and current private
listener reachability in every reader. With approved accounts, exercise login
and current session checks, independent bilateral consent, the intended room/unit
permissions, rejection in a sibling scope, revocation and interrupted-operation
recovery. Report unavailable checks as unavailable. Disposable Ory contract
scripts write generated records and belong on isolated services, not production
acceptance endpoints.

Recovery restores a matching configuration and coordinated data set through the
installed deployment procedure. An image rollback does not undo migrations or
reconstruct older account ownership. Returning to file authority restores the
matching configuration and the coordinated backup taken before the switch. That
brings back the access of that day, so before restoring, record the state in force:
people, account links, grants, restrictions, suspensions, consent and privacy
preferences. After restoring, make the files match that recorded state, never a
replay of the changes, and read back what is denied as well as what is allowed. Old
TOML files are not evidence of current grants, revocations or consent. Keep writers
stopped until the chosen authority and dependent sessions agree, then repeat the
scoped read-back. Production activation, handoff and recovery require the operator's
approval; this section does not authorize host actions.

### Facts that cost hours to learn

- **`--receive-mode=on-start` is mandatory.** Without it signal-cli serves every
  JSON-RPC call correctly and never opens its websocket to Signal. It ran that
  way on the host for 61 days: `/health` green, `nora_messages_total` at `0.0`,
  not one message delivered. Under R-5 that is indistinguishable from a quiet
  group.
- **Java 25 is required** (class file version 69). Temurin 21 dies at class load.
- **`GET /api/v1/accounts` does not exist and never did.** signal-cli's `--http` mode
  serves exactly three endpoints — `POST /api/v1/rpc`, `GET /api/v1/events`,
  `GET /api/v1/check` — per `signal-cli-jsonrpc(5)`, shipped in the image:

  ```bash
  docker exec signal-bridge sh -c 'zcat /opt/signal-cli-0.14.7/man/man5/signal-cli-jsonrpc.5.gz'
  ```

  `/api/v1/accounts` answers 404. Note that `/api/v1/check`, not `/health`, is the daemon's own liveness route.
- **The JSON-RPC that actually answers "who am I".** There is no single call:
  - `listAccounts` → `-32601 Method not implemented`. It only exists in MULTI-account
    mode (daemon started with no `-a`). Ours is pinned to one account, so **no RPC
    reveals which account that is** — `platforms.signal.account` in `config.toml` is
    load-bearing, not a convenience override.
  - `listContacts` with `{"recipient": "<number>"}` → her own row, a purely local store
    read: `number`, `uuid` (her **ACI**), `username`. Only the first two are
    COLLECTED — `username` is deliberately dropped (see the alias-count note in
    §1); it is readable, not matchable.
  - `getUserStatus` with `{"recipient": ["<number>"]}` → **the PNI, not the ACI.** It
    answers a phone-number lookup, so the `uuid` it returns is the phone-number identity.
    Cross-checked against the account store, where `aciAccountData.serviceId` and
    `pniAccountData.serviceId` are two different UUIDs. Wiring only `getUserStatus` —
    the obvious one-call fix — collects the wrong UUID and still looks like it worked.
    `nora/platform/signal/self_id.py` batches both calls into one POST and keeps both.
- **Cross-check identity metrics against your private configuration.** Phone,
  ACI and PNI are three matchable identity forms, so a configured single-account
  installation normally reports `nora_identity_aliases` as 3. Signal usernames
  are not collected as matchable identities.
- **Group state can go stale on a linked device.** If `listGroups` returns `[]`
  for a group you know exists, call `sendSyncRequest` over `/api/v1/rpc`.
- **Use a dedicated Signal daemon.** Keep its account and device registration
  separate from other applications, and confirm its bind address and client
  configuration before changing it.
- **Name the linked device clearly**, using `updateAccount --device-name`, so
  an operator can distinguish it from other linked devices.
- **The account is a LINKED DEVICE**, not a standalone registration. The primary
  phone can be off for normal operation — Signal delivers to each device
  independently — but Signal unlinks devices after prolonged inactivity, and
  going standalone would require re-registering the number, which logs the phone
  out.

## 9b. "The first page after a quiet hour is slow": what stays in memory

What holds, and what does not:

- `memswap_limit` 1 MB above `mem_limit`: the service is not swapped out. Never make them
  equal. Docker tells systemd nothing about a zero, and the next `systemctl daemon-reload`
  (a package or snap update does one) then gives the running container unlimited swap.
  `stt` is still equal: the deploy script of an earlier release accepts nothing else.
- `shared_buffers`, 2 GB: the database's own cache. With no swap the kernel cannot take it.
  The files that the database reads beside it, it can.
- `mem_reservation` is a wish. Where `/sys/kernel/mm/lru_gen/enabled` is not `0x0000`, the
  kernel puts such a service last once and then takes from it all the same: on 26 December the
  database fell to half its 2 GB, and `low` in its `memory.events` counted 262,876 times. It
  has no effect at all until the parent, `system.slice`, holds the same total:
  `sudo systemctl set-property system.slice MemoryLow=3200M` (undo with `MemoryLow=0`).

What is in force, against what Docker was asked for:

```bash
for i in $(docker ps -q --no-trunc); do
  d=/sys/fs/cgroup/system.slice/docker-$i.scope
  docker inspect -f '{{.Name}} memory={{.HostConfig.Memory}} with_swap={{.HostConfig.MemorySwap}} reserved={{.HostConfig.MemoryReservation}}' "$i"
  echo "  swap allowed: $(cat $d/memory.swap.max)  protected: $(cat $d/memory.low)"
done
```

Put a lost limit back without a restart:
`docker update --memory <bytes> --memory-swap <bytes + 1048576> <name>`.

A release does not make `db`, `redis`, `embedder` or `face-recogniser` again, so changed
limits of these reach the running container only by hand, and restart nothing:

```bash
docker update --memory 4g --memory-swap 4097m --memory-reservation 2g nora-db-1
docker update --memory 512m --memory-swap 513m --memory-reservation 64m nora-redis
```

`shared_buffers` needs a restart of the database, some seconds in which Nora answers nobody.
Pick a minute when no release and no backup runs, and check that 1.5 GB is free or cache (a container made from today's Compose file has the
value already):

```bash
docker exec nora-db-1 psql -U nora -d postgres -c "ALTER SYSTEM SET shared_buffers = '2GB'"
docker exec nora-db-1 psql -U nora -d postgres -c CHECKPOINT   # so that it stops at once
docker restart --time 60 nora-db-1
until docker exec nora-db-1 pg_isready -q -h 127.0.0.1 -U nora; do sleep 1; done
docker exec nora-db-1 psql -U nora -d postgres -Atc 'SHOW shared_buffers'
curl -fsS http://127.0.0.1:9100/health > /dev/null && echo healthy
```

Nora and the others connect again by themselves; restart one only if its health does not come
back within two minutes. The way back is the same with `768MB`; if the database does not start,
put that value into the volume's `postgresql.auto.conf` and start it. A container that was made
from the Compose file takes the value on its command line before both, so change it there and
make the container again.

## 10. "The social desktop: VNC, Chrome, OpenCLI"

With `[social.accounts]` enabled none of this serves X and LinkedIn: see
[the accounts sandbox](../../deploy/accounts-sandbox/README.md). Without it, the browser runtime
behind the X and LinkedIn tools is four pieces on the
host, all systemd **user** services or user installs — none of them is the
Nora container, and Nora runs fine with all of them down (the tool answers
`unavailable`). See [Configuration](configuration.md) and [the content-filter decision](../adr/0030-content-filters-are-disabled-by-default-and-reversible.md).

The Tailscale address, the OpenCLI profile alias and the host user in the unit
names below are placeholders; the real ones are on the deploy host
(`tailscale ip -4`, `systemctl --user list-units '*-desktop*' '*-chrome*'`, `opencli profile list`).

- `nora-social-desktop.service` — `tigervncserver :2 -fg` (Xtigervnc,
  1920x1080, Openbox), VNC bound to the Tailscale interface only
  (`-interface <tailscale-ip> -localhost=0`, port 5902, `-SecurityTypes VncAuth`:
  macOS Screen Sharing cannot speak TLSVnc, and Tailscale already encrypts the
  link; `-localhost=0` must come AFTER `-interface`, which otherwise resets it
  and binds loopback only). Enabled with user
  lingering, so it starts at boot with no login. This display is NORA'S
  ONLY: nothing of the operator's runs on it.
- `nora-social-chrome.service` — headed Chrome on `DISPLAY=:2`
  (`--ozone-platform=x11`) with its OWN data folder,
  `--user-data-dir=/home/<deploy-user>/.local/share/nora-browser
  --profile-directory="Profile 1"`: one profile, signed into Chrome as Nora's
  own Google account, holding the Instagram, X and LinkedIn sessions and the
  OpenCLI extension. None of the operator's extensions or sites are in it. Never point it back at `~/.config/google-chrome`:
  that folder is the operator's browser, and a shared folder means a shared
  process, encryption key and "last used profile". The unit has `Requires=`/`After=` on the desktop
  service, so systemd already orders Chrome after `:2` exists.
- OpenCLI — install it for the deployment user and put `opencli` on PATH;
  daemon on `localhost:19825`. Register Nora's Chrome with the Browser Bridge
  extension and profile alias `nora`. If other Chrome profiles share the daemon,
  Nora must still select her own: the bridge and session probe pass
  `--profile nora` on every call (`OPENCLI_PROFILE`, default `nora`). An
  unknown or disconnected profile fails with exit 69 rather than falling back.
  After reinstalling the extension a profile gets a new id: re-alias it with
  `opencli profile list` and `opencli profile rename <id> nora`.

- `nora-social-bridge.service` — `python -m nora.infra.social` (unit in
  `deploy/social-bridge/`), the read-only HTTP seam the container calls on
  `http://host.docker.internal:19826` (the docker0 gateway — Nora's container
  is on the private `nora` compose network, not host networking). The unit
  sets `OPENCLI_BIN=/home/<deploy-user>/.local/bin/opencli` (the systemd user
  environment has no interactive PATH) and binds `127.0.0.1` + the docker0
  gateway `172.17.0.1` — loopback and docker0 are both host-internal, never a
  LAN interface, because there is no authentication on `/read`; the allowlist
  is the boundary. It runs the CHECKOUT's code, so it tracks master — an edit
  on master is a deploy here after a restart.

The host social bridge remains outside the Komodo release path.

### The social write bridge

`social_engage` and `social_relation` (off by default, `[social.actions]`) act only through
a second, authenticated bridge, the container `nora-social-write`. **It likes and unlikes.** Every
other action (save, follow, requests, comment, post) is refused as `unsupported` before Instagram
is asked, so leave `tier2_enabled` off.

**One login carries her messages, her reading and this.** The write bridge isolates who may ask
for a write, not what the session can do. A checkpoint earned by a like also stops her Instagram
messages and reads, and halting likes does not repair them: a person must log in again.

**Switching it on.** An installed release runs the bridge, from Nora's own image, while the host's
`config.toml` has `[social.actions] enabled = true`. The installed wrapper needs the version that
knows it ([release deployment](../../deploy/komodo/README.md#the-social-write-bridge)).

1. Add four values to `secret.toml`, each from its own `openssl rand -hex 32`:

   | variable | what it is |
   |---|---|
   | `NORA_SOCIAL_WRITE_TOKEN` | the bearer Nora sends to the write bridge |
   | `NORA_SOCIAL_ACTION_SECRET` | the key her per-act tokens are signed with |
   | `NORA_SOCIAL_RECOVERY_TOKEN` | clears a halt; only the write bridge holds it, never Nora |
   | `NORA_INSTAGRAM_WRITE_TOKEN` | the bearer the write bridge sends to `instagram-bridge`; not the shared bridge token |

2. In `config.toml`:

   ```toml
   [social.actions]
   enabled = true
   enabled_networks = ["instagram"]
   tier1_enabled = true
   permitted_rooms = ["<conversation id>"]
   permitted_callers = ["<person id>"]
   ```

   `write_bridge_url` already names the container. Leave `proactive_like_enabled` off until likes
   asked for have worked for a while.
3. Request a reload of `config.toml` and `secret.toml`
   ([how](../../deploy/komodo/README.md#runtime-state-and-secret-handling)) and deploy. A missing
   or repeated value refuses the deploy before anything changes, at `social-write-validation`.
   `instagram-bridge` restarts once, because it learns the new bearer.

If it fails after the containers began to change, the attempt stays recorded, and switching off
again is refused as well. Read why it failed, then clear the record under the deploy lock
([how](../../deploy/komodo/README.md#failure-and-recovery)) and deploy once more.

Switched off again, the container goes, `instagram-bridge` forgets the bearer, and the volume
`social-write-state` keeps the halt, the spent tokens and the day's count. Switching off while a like
is under way leaves the halt marker, so the account is halted when it is switched on again
(`halt_store_unreadable` below).

**A first live test** is one like and one unlike, on a post of your own test account or of a
member who agreed. The two calls to Instagram are built from how its web client is known to
behave, and nobody has confirmed them.

1. In a permitted room, as a permitted person, send `like https://www.instagram.com/p/<code>/` as
   the whole message. She says that she liked it. Look at the post in a browser: her account is
   among the likes.
2. Read `docker logs --since 5m instagram-bridge` and the halt below. Stop here on any
   `needs_human`, `writes_blocked` or `http_429`, and when she says that the outcome is unknown.
3. Check that she still answers in an Instagram chat.
4. An hour later send `unlike` with the same link, and look again.

**Limits**, for each account, for likes and unlikes separately: 10 in an hour, 30 in a day, at
least 10 s apart with up to 4 s of chance. A call that would have to stand in line is refused
(`rate_limited`), never queued. They are constants in `nora/domain/social_actions.py`, counted in
`nonces.sqlite3`, so a restart or a release opens no fresh hour or day. Her own likes have a
smaller allowance besides, `proactive_like_daily_budget`.

**What `instagram-bridge` answers.** It serves `/social` to the write bearer and nothing else to
it; the shared bearer gets 404 there.

| `instagram-bridge` answers | the act reads | what to do |
|---|---|---|
| 401 | `auth_failed` | give both containers the same `NORA_INSTAGRAM_WRITE_TOKEN` |
| 404 without a code, or 501 | `unsupported` | an action it does not perform; for a like, a post whose code is longer than 11 characters (some links to private posts), a bearer equal to the shared one, or an older bridge |
| 409, 429, or 403 with `writes_blocked` | `account_halted` | see the halt below |
| 422 | `refused` | Instagram said no; nothing happened |
| 503 with `unavailable`, or no connection | `unavailable` | nothing was sent; it is starting or reconnecting |

The routes: `POST /social/actions` with `{account, operation, canonical_target_id}` answers
`{"ok": true}`; `GET /social/state?account=&canonical_target_id=post:<code>` answers
`{"liked": bool}`. A failure is `{"error": {"code": …}}`.

**A lost answer** is settled by reading the post back: liked now is done. Otherwise it stays
uncertain and is never sent again. `GET /v1/actions/{act_id}` says what became of an act:
`in_flight`, `done`, `not_done`, `uncertain` (the platform never answered) or `unknown` (not seen
since this process started). Nora calls an act failed only on `not_done`.

**A halt** follows a checkpoint, a challenge, a login request, an action block or a 429, whether it
answers an act or a state check. It covers every verb on the account, survives a restart, and ends
only by hand. Log in again in the VNC Chrome first, then:

```bash
docker exec nora-social-write sh -c 'curl -s -H "Authorization: Bearer $NORA_SOCIAL_WRITE_TOKEN" \
  http://127.0.0.1:19827/v1/halt/primary'
docker exec nora-social-write sh -c 'curl -s -H "Authorization: Bearer $NORA_SOCIAL_WRITE_TOKEN" \
  -d "{\"recovery_token\": \"$NORA_SOCIAL_RECOVERY_TOKEN\"}" \
  http://127.0.0.1:19827/v1/halt/primary/recover'
```

An action block or a 429 (`writes_blocked`, `http_429`) also latches every write off in
`instagram-bridge`, its public replies included, as a block earned by a reply stops likes. Give
the account time, then remove `writes_blocked` from `state/instagram/comments.json` with that bridge
stopped, and only then recover here.

`halt_store_unreadable` means the stored halts cannot be trusted, so every account is halted
and `/v1/health` answers 503. There are two causes:

- `halts.json` could not be read or understood. Recovery keeps the bad file beside the new one
  as `halts.json.unreadable-*`.
- `halts.json.outstanding` was left behind. It is written before each request to Instagram and
  removed after the answer is dealt with, so it means a halt could not be written (a full or
  read-only disk) or the process died before it had the answer. Fix the disk, check the account
  in the VNC Chrome, then recover. Do not delete the file by hand.

If the marker itself cannot be written, Instagram is not asked and the act reads `unavailable`.
`nonce_store_unavailable` means a token could not be recorded as spent (a full disk, a bad
`nonces.sqlite3`); acts are refused until it can.

The virtual display is the fix, not a preference: Browser Bridge drives real
Chrome window APIs, and GNOME RDP reports zero monitors while no client is
connected, so window creation fails under RDP. RDP is optional administration,
and disconnecting it changes nothing.

**Check or restart:**

```bash
systemctl --user status nora-social-desktop nora-social-chrome nora-social-bridge
systemctl --user restart nora-social-chrome        # ordinary case — extension reconnects itself
systemctl --user restart nora-social-desktop       # display itself; Chrome is ordered after it
systemctl --user restart nora-social-bridge        # the /read seam; cheap and safe
curl -s http://127.0.0.1:19826/health              # {"ok": true} when the bridge is up
```

When `social_fetch` or `social_search` answers `unavailable`, check the
resolved `platform` in the tool log. For X or LinkedIn, check
`nora-social-bridge` with the status and health commands above, then run
`opencli doctor` (below). For Instagram, check `instagram-bridge` with
`docker compose ps instagram-bridge` and `docker compose logs instagram-bridge`.

After any Chrome restart, confirm the Browser Bridge extension reconnected with
`opencli doctor` (below) before assuming reads will work.

**Occasional visual access / login renewal:** connect a VNC viewer to
`<tailscale-ip>:5902`. VNC listens on the Tailscale interface only — not LAN,
not localhost — so the viewer machine must be on the tailnet. Disconnecting the
viewer kills nothing: Xtigervnc, Chrome and OpenCLI keep running. Use this when
a read-only probe reports `logged_in=false` for Instagram or X — log in once by
hand in that Chrome and the session persists in the profile. The VNC password
lives only in the service's private configuration — never paste it into the
repo, an issue, or a chat log.

**Keep any operator desktop separate.** Use independent browser data, VNC
displays and credentials for human browsing. Nora's services must point only at
her dedicated display and profile.

**Are the logins still alive?** `nora-session-probe.timer` (unit in
`deploy/session-probe/`) checks Chrome's Instagram, X and LinkedIn session
cookies every ~10 minutes, keeps the `instagram-bridge` cookie jar in step with
Chrome's, and alerts to the review channel when a session needs a human login
in VNC. Evidence is one JSON line per run in
`~/.local/state/nora/session-probe.jsonl`; see `deploy/session-probe/README.md`.

**Diagnose OpenCLI:**

```bash
opencli doctor     # daemon on :19825, Browser Bridge extension connectivity
```

A passing doctor plus a logged-in profile is the whole health story today —
read-only probes confirmed Instagram and X as `logged_in=true` after the Chrome
migration. Threads is not checkable at all: OpenCLI 1.8.7 has no native Threads
adapter, so Threads support is unimplemented, not broken.
