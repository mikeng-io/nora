---
class: operations
subject: how to connect, verify and disconnect each chat platform and Discord voice
owns:
  - "platform connection: the prerequisites, per-service credentials, config, apply, checks and disconnect steps for each chat platform and Discord voice"
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/bridge-operations.md, rel: uses}
  - {to: docs/operations/runbook.md, rel: uses}
  - {to: docs/operations/work-door.md, rel: uses}
---

# Connect a platform

This guide is for an operator whose Nora already runs from a release through the installed wrapper ([Komodo procedure](../../deploy/komodo/README.md), [configuration](configuration.md)) and who wants to add one chat platform or Discord voice. For a computer of your own, see [deploy/public](../../deploy/public/README.md). To install her first, see [Install Nora](install.md).

Each chat platform runs in its own bridge container on the private `nora` Docker network. The bridge holds the platform session and speaks Nora's `platform` contract. How bridges queue events, emit telemetry and are replaced together with Nora lives in [bridge operations](bridge-operations.md).

## Shared steps

Do these for every platform you connect.

### 1. Turn on what you use

No platform needs another, and Nora starts with none. A bridge without its credential or account (a bot token, a linked account or session) waits: it is healthy, its health says `not_set_up`, and it starts nothing of the platform's. Once it is given one and restarted, Nora finds it without a restart of her own.

### 2. Create per-service credentials

Run `uv run nora auth service` (or the same command inside Nora's container) once for each pair the platform needs. Each run prints one `credential` and one `recogniser`, shown once and not stored. Never reuse a pair across two services.

Put credentials and recognisers in `secret.toml` under `[credentials]`. Every bridged platform needs three pairs: bridge, projection, and intake (`<PLATFORM>_BRIDGE_INTAKE_CREDENTIAL` / `<PLATFORM>_BRIDGE_INTAKE_RECOGNISER`), and container bridges require `[api] private_host = "0.0.0.0"` in `config.toml` so they can reach Nora's private door on the internal network. The full map of variable names, consumers and `NORA_BRIDGE_TOKEN` requirements lives in [configuration](configuration.md#consumer-and-delivery-map); do not maintain a second copy here.

A bridge without `NORA_BRIDGE_RECOGNISER` keeps capturing messages, answers `503` on `/ready`, and rejects Nora's calls. A malformed recogniser stops the bridge from starting.

### 3. Choose an `account_key`

`account_key` is an opaque stream identifier, never derived from a phone number or account id. Set the same value in two places:

- `config.toml`: `[platforms.<name>] account_key`
- `.env`: `<PLATFORM>_BRIDGE_ACCOUNT_KEY` (passed to both the bridge as `NORA_BRIDGE_ACCOUNT_KEY` and `bridge-projection`)

`signal-bridge`, `discord-bridge` and `telegram-bridge` refuse an empty value, refuse `"default"`, and require `[a-z0-9_-]`. `whatsapp-bridge` and `instagram-bridge` refuse an empty value.

### 4. Admit people and rooms

With `[identity] backend = "file"`, add people to `identity.toml` (under `[[persons.<id>.<platform>]]`) and rooms to `policy.toml` (under `[[conversations]]`). Valid edits hot-reload within three seconds; see [identity.example.toml](../../identity.example.toml) and [policy.example.toml](../../policy.example.toml) for the exact shapes.

One first edit needs a restart of Nora and of `bridge-projection`: the one that adds the first room while `[dm]` or `[admin]` lists somebody, or that adds a `[units]` entry with it.

With `[identity] backend = "managed"`, manage people, accounts and room grants through the managed services ([configuration](configuration.md#managed-identity-and-access)).

### 5. Apply a change through the release wrapper

Use the procedure in [nora-deploy step 3](../../.agents/skills/nora-deploy/SKILL.md#3-config-change):

1. Under the deploy lock, back up and validate the edited `config.toml` copy against the running image, then copy it into place in situ (preserving the mount inode).
2. Write `/etc/komodo/nora-deploy/config-reload.json` (mode `0600`) naming only the files you changed, for example `{"files":["config.toml","secret.toml",".env"]}`.
3. Release the lock and run manual native `DeployStack`.

### 6. Check readiness and silence

Every bridge serves unauthenticated `/live`, `/ready` and `/metrics` on its container port inside the `nora` network:

```bash
docker exec <bridge> curl -fsS http://127.0.0.1:<port>/ready
curl -fsS http://127.0.0.1:9100/health
```

Confirm both:

1. An admitted room receives a reply when Nora is addressed.
2. A room that is not admitted gets no reply.

---

## Signal

`signal-cli` runs inside `signal-bridge` on loopback port `18080` with `--receive-mode on-start`. Never run a second `signal-cli` process against `./state/signal-cli`.

### What you need

- A dedicated Signal account stored in `./state/signal-cli` (owned by UID/GID `1000`, mode `700`). Never re-register or unlink a live account without an explicit decision.
- The first account is [linked to a phone](#link-the-first-account). Registering a new number is not covered here.
- Building `signal-bridge` from source downloads the `signal-cli` archive and checks its pinned SHA-256 and signature (`deploy/signal-bridge/Dockerfile`). An archive that `bash deploy/signal-cli/fetch.sh` has already put there is used instead.
- Writable `./state/bridge/signal` for the capture journal and attachments.

### Credentials

In `secret.toml` (`[credentials]`):

- Three `uv run nora auth service` pairs: `SIGNAL_BRIDGE_CREDENTIAL` / `SIGNAL_BRIDGE_RECOGNISER`, `SIGNAL_BRIDGE_PROJECTION_CREDENTIAL` / `SIGNAL_BRIDGE_PROJECTION_RECOGNISER`, and `SIGNAL_BRIDGE_INTAKE_CREDENTIAL` / `SIGNAL_BRIDGE_INTAKE_RECOGNISER` (plus optional `SIGNAL_BRIDGE_OPERATOR_RECOGNISER`).

In `.env`:

- `SIGNAL_ACCOUNT` (the account's phone number), needed only where the store holds more than one account. Left empty, the bridge runs the one that is linked, and with none or several it waits as `not_set_up`. A number that stands here always wins.
- `SIGNAL_BRIDGE_ACCOUNT_KEY` (opaque `[a-z0-9_-]`, not `"default"`)

### Configuration

In `config.toml`:

```toml
[platforms.signal]
enabled = true
mode = "bridge"
base_url = "http://signal-bridge:18090"
account_key = "signal-acct-1"
account = ""
credential_env = "SIGNAL_BRIDGE_CREDENTIAL"
```

`mode` defaults to `"direct"` in code; set `"bridge"` for `signal-bridge`. List allowed rooms in `policy.toml` using the Signal `groupId` (base64). A verified command for reading Signal group ids in bridge mode is **missing**: `nora groups` posts to `{base_url}/api/v1/rpc`, which `signal-bridge` does not serve, and the Signal failure exits before listing Discord.

### Start

Apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) with `{"files":["config.toml","secret.toml",".env"]}`. `signal-bridge` listens on private port `18090` and publishes no host port.

### Link the first account

Only where `./state/signal-cli` holds no account yet, and while no deployment runs. In the runtime root:

```bash
docker stop signal-bridge
docker run --rm -it --log-driver none -v "$PWD/state/signal-cli:/data/signal-cli" \
  "$(docker inspect --format '{{.Config.Image}}' signal-bridge)" --link
docker start signal-bridge
```

In the Signal app of the phone that has the account, open Settings, then Linked devices, and scan the code. Whoever reads it can link themselves, so it stays out of Docker's logs. `--device-name` names her in that list; without it she is `Nora`. For a computer of your own, the commands are in [deploy/public](../../deploy/public/README.md#whatsapp-and-signal).

### How to see it works

- `docker exec signal-bridge curl -fsS http://127.0.0.1:18090/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Signal healthy.
- Send a message in an admitted Signal group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.signal] enabled = false` in `config.toml` and apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) so Nora restarts. Keep `./state/signal-cli` backed up; retire the account only as an explicit decision.

---

## Telegram

Telegram's bridge is not supported on a release host yet: its image is published with every release, but the release wrapper does not start `telegram-bridge` (`scripts/komodo_deploy.py`). To run it from that image, see [deploy/public](../../deploy/public/README.md); to build it yourself, [runbook 4b-2](runbook.md#4b-2-telegram-telegram-bridge). For webhook mode without a bridge container, see [work-door.md](work-door.md#let-telegram-call-her).

### What you need

- A Telegram bot token from `@BotFather` (`/newbot`), with Group Privacy turned off so the bot receives all messages in admitted groups.
- Writable `./state/bridge/telegram` for the capture journal.

### Credentials

In `.env` (matching the manual setup in [runbook 4b-2](runbook.md#4b-2-telegram-telegram-bridge)):

- `TELEGRAM_BOT_TOKEN`
- Three `uv run nora auth service` pairs: `TELEGRAM_BRIDGE_CREDENTIAL` / `TELEGRAM_BRIDGE_RECOGNISER`, `TELEGRAM_BRIDGE_PROJECTION_CREDENTIAL` / `TELEGRAM_BRIDGE_PROJECTION_RECOGNISER`, and `TELEGRAM_BRIDGE_INTAKE_CREDENTIAL` / `TELEGRAM_BRIDGE_INTAKE_RECOGNISER` (plus optional `TELEGRAM_BRIDGE_OPERATOR_RECOGNISER`).
- `TELEGRAM_BRIDGE_ACCOUNT_KEY` (opaque `[a-z0-9_-]`, not `"default"`)

### Configuration

In `config.toml`:

```toml
[platforms.telegram]
enabled = true
base_url = "http://telegram-bridge:18094"
account_key = "telegram-acct-1"
credential_env = "TELEGRAM_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. Add rooms (`platform = "telegram"`) to `policy.toml`, including `also_ids` if a group became a supergroup. For direct messages, add the person's numeric `user_id` under `[[persons.<id>.telegram]]` in `identity.toml` **and** grant them access in `policy.toml` (or managed identity).

### Start

Not supported through the release wrapper; follow [runbook 4b-2](runbook.md#4b-2-telegram-telegram-bridge).

### How to see it works

- `docker exec telegram-bridge curl -fsS http://127.0.0.1:18094/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Telegram healthy.
- Send a message in an admitted Telegram group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.telegram] enabled = false` in `config.toml`, apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper), then `docker stop telegram-bridge`. Revoke the bot token in `@BotFather` (`/revoke`) if retiring the bot.

---

## Discord

`discord-bridge` holds the Discord Gateway connection, slash commands, music player and voice hub. For voice channels and wake-word input, also follow [Discord voice](#discord-voice).

### What you need

- A Discord bot application and token.
- Enable all three **Privileged Gateway Intents** in the Discord Developer Portal (`Message Content`, `Server Members`, `Presence`), or login is refused (`deploy/discord-bridge/entry.py`).
- Invite the bot to your server with the `bot` and `applications.commands` scopes.
- Writable `./state/bridge/discord` for the capture journal and attachments.

### Credentials

In `secret.toml` (`[credentials]`):

- `DISCORD_BOT_TOKEN`
- Three `uv run nora auth service` pairs: `DISCORD_BRIDGE_CREDENTIAL` / `DISCORD_BRIDGE_RECOGNISER`, `DISCORD_BRIDGE_PROJECTION_CREDENTIAL` / `DISCORD_BRIDGE_PROJECTION_RECOGNISER`, and `DISCORD_BRIDGE_INTAKE_CREDENTIAL` / `DISCORD_BRIDGE_INTAKE_RECOGNISER` (plus optional `DISCORD_BRIDGE_OPERATOR_RECOGNISER`).
- For voice, also set `VOICE_CONTROLLER_CREDENTIAL` and `VOICE_OWNER_RECOGNISER` (see [Discord voice](#discord-voice)).

In `.env`:

- `DISCORD_BRIDGE_ACCOUNT_KEY` (opaque `[a-z0-9_-]`, not `"default"`)

### Configuration

In `config.toml`:

```toml
[platforms.discord]
enabled = true
mode = "bridge"
token_env = "DISCORD_BOT_TOKEN"
base_url = "http://discord-bridge:18093"
account_key = "discord-acct-1"
credential_env = "DISCORD_BRIDGE_CREDENTIAL"
```

`mode` defaults to `"direct"` in code; set `"bridge"` so `discord-bridge` is the sole Gateway owner. Never run direct mode and `discord-bridge` with the same bot token.

Add rooms to `policy.toml` with `platform = "discord"` and `id = "<guild_id>/<channel_id>"`. Turn on Developer Mode in Discord to copy the server and channel ids. Do not rely on `nora groups` in bridge mode (it fails on Signal before listing Discord). In file identity mode, run `uv run nora persons pending` to see unresolved Discord user snowflakes.

### Start

Apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) with `{"files":["config.toml","secret.toml",".env"]}`. `discord-bridge` listens on private port `18093` and publishes no host port.

### How to see it works

- `docker exec discord-bridge curl -fsS http://127.0.0.1:18093/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Discord healthy.
- Send a message in an admitted channel and confirm Nora replies. Send one in an un-admitted channel and confirm she stays silent.

### How to disconnect

If voice is configured, disconnect [Discord voice](#discord-voice) first. Set `[platforms.discord] enabled = false` in `config.toml` and apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) so Nora restarts. Reset the bot token in the Discord Developer Portal (or remove the bot from the server) if retiring it.

---

## WhatsApp

`whatsapp-bridge` is a Node process using Baileys. It holds the linked-device session in `./state/whatsapp` and publishes no host port.

### What you need

- A **dedicated** WhatsApp account (never a personal one; see [WhatsApp design](../design/platform/whatsapp.md)).
- `./state/whatsapp` (mode `700`) for the linked session and `./state/bridge/whatsapp` for the capture journal.
- Link the first account in the web app once Nora runs ([how](../design/platform/whatsapp.md#the-first-account)), or do a pairing by hand by following [runbook 4b](runbook.md#4b-whatsapp-whatsapp-bridge) exactly (it disables container logging for the QR secret, backs up an existing session, and removes stale `link.json`). For re-linking an existing account from the web app, see [WhatsApp design](../design/platform/whatsapp.md#linking-again).

### Credentials

In `secret.toml` (`[credentials]`):

- No API token; authentication is the linked session in `./state/whatsapp`.
- Three `uv run nora auth service` pairs: `WHATSAPP_BRIDGE_CREDENTIAL` / `WHATSAPP_BRIDGE_RECOGNISER`, `WHATSAPP_BRIDGE_PROJECTION_CREDENTIAL` / `WHATSAPP_BRIDGE_PROJECTION_RECOGNISER`, and `WHATSAPP_BRIDGE_INTAKE_CREDENTIAL` / `WHATSAPP_BRIDGE_INTAKE_RECOGNISER` (plus optional `WHATSAPP_BRIDGE_OPERATOR_RECOGNISER`).

In `.env`:

- `WHATSAPP_BRIDGE_ACCOUNT_KEY` (non-empty opaque key)

### Configuration

In `config.toml`:

```toml
[platforms.whatsapp]
enabled = true
mode = "bridge"
base_url = "http://whatsapp-bridge:18081"
account_key = "whatsapp-acct-1"
credential_env = "WHATSAPP_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. Add group rooms to `policy.toml` with `platform = "whatsapp"` and the group JID ending in `@g.us`. Private chats cannot be listed in `[[conversations]]`.

### Start

Before the first account is linked in the web app, or after pairing by hand per [runbook 4b](runbook.md#4b-whatsapp-whatsapp-bridge), apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) with `{"files":["config.toml","secret.toml",".env"]}`. `whatsapp-bridge` listens on private port `18081` and publishes no host port.

### How to see it works

- `docker exec whatsapp-bridge curl -fsS http://127.0.0.1:18081/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports `whatsapp` connected.
- Send a message in an admitted group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.whatsapp] enabled = false` in `config.toml` and apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) so Nora restarts. To unlink the device at WhatsApp, remove it on the phone under Settings → Linked Devices. Deleting `./state/whatsapp` drops the local pairing, not message history in PostgreSQL.

---

## Instagram

`instagram-bridge` is a Go process using `instameow` (mautrix-meta). It holds the cookie session in `./state/instagram` and publishes no host port.

### What you need

- A browser login session on a home connection in a private window: take any GraphQL XHR request and copy it with **Copy as cURL** (`deploy/instagram-bridge/internal/session/store.go`). A password sign-in from a server is avoided because the client cannot answer a captcha.
- `./state/instagram` (mode `700`) for `cookies.json` and `./state/bridge/instagram` for the capture journal.

### Credentials

In `secret.toml` (`[credentials]`):

- `NORA_BRIDGE_TOKEN` (used for `/health`, `/accounts…`, `/posts…` and `/mentions`; `NORA_BRIDGE_API_TOKEN` falls back to it).
- Three `uv run nora auth service` pairs: `INSTAGRAM_BRIDGE_CREDENTIAL` / `INSTAGRAM_BRIDGE_RECOGNISER`, `INSTAGRAM_BRIDGE_PROJECTION_CREDENTIAL` / `INSTAGRAM_BRIDGE_PROJECTION_RECOGNISER`, and `INSTAGRAM_BRIDGE_INTAKE_CREDENTIAL` / `INSTAGRAM_BRIDGE_INTAKE_RECOGNISER` (plus optional `INSTAGRAM_BRIDGE_OPERATOR_RECOGNISER`).
- `NORA_INSTAGRAM_WRITE_TOKEN` *(optional)*: separate bearer for `/social/actions` and `/social/state`, distinct from `NORA_BRIDGE_TOKEN`. It is only passed to `instagram-bridge` when the wrapper enables the `x-nora-social-write` extension (`[social.actions]`).

In `.env`:

- `INSTAGRAM_BRIDGE_ACCOUNT_KEY` (non-empty opaque key)
- Optional comment-write controls: `INSTAGRAM_COMMENT_WRITES` (default `off`), `INSTAGRAM_COMMENT_DAILY_CAP` (default `10`), `INSTAGRAM_COMMENT_MIN_INTERVAL` (default `90s`), and `INSTAGRAM_*_DOC_ID`.

### Configuration

In `config.toml`:

```toml
[platforms.instagram]
enabled = true
mode = "bridge"
base_url = "http://instagram-bridge:18082"
account_key = "instagram-acct-1"
credential_env = "INSTAGRAM_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. On first boot (or when re-authenticating), place the raw `Copy as cURL` paste at `state/instagram/cookies.curl`. When `cookies.json` is missing or unusable, the bridge reads `cookies.curl` and normalizes it into `cookies.json`.

In `identity.toml`, admit people by `fbid` (the messaging identity, distinct from `igid`) under `[[persons.<id>.instagram]]`. In file identity mode, `uv run nora persons pending` prints the `fbid` of unmapped senders.

### Start

Apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) with `{"files":["config.toml","secret.toml",".env"]}`. `instagram-bridge` listens on private port `18082` and publishes no host port. An Instagram challenge is a normal state reported in health; restarting does not clear it.

### How to see it works

- `docker exec instagram-bridge curl -fsS http://127.0.0.1:18082/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Instagram healthy.
- Send a message in an admitted Instagram conversation and confirm Nora replies.

### How to disconnect

Set `[platforms.instagram] enabled = false` in `config.toml` and apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) so Nora restarts. Log out of the session in Instagram (or remove `state/instagram/cookies.json`) if retiring the session.

---

## Discord voice

Voice adds three containers on the private `nora` network: `voice-sidecar` (audio controller, port `4600`), `voice-wake` (wake gate, port `4601`, TCP seam `4599`) and `stt` (speech-to-text, port `8000`). Voice wake requires the release wrapper (`scripts/secret_delivery.py` projects `NORA_SERVICE_VOICE_WAKE` from `secret.toml` into `nora`).

### What you need

- A working [Discord](#discord) connection in bridge mode (`discord-bridge` owns the voice hub).
- The `stt` service running and healthy.
- Durable volume `audio-controller-state` mounted at `/var/lib/audio-controller` in `voice-sidecar`.

### Credentials

In `secret.toml` (`[credentials]`):

- `DISCORD_BOT_TOKEN` (shared with `voice-sidecar`).
- `NORA_BRIDGE_TOKEN` (authenticates audio frames from `voice-sidecar` to `voice-wake`).
- Three `uv run nora auth service` pairs:
  - `VOICE_CONTROLLER_CREDENTIAL` (`discord-bridge`) and `VOICE_CONTROLLER_RECOGNISER` (`voice-sidecar`)
  - `VOICE_OWNER_CREDENTIAL` (`voice-sidecar`) and `VOICE_OWNER_RECOGNISER` (`discord-bridge`, as `NORA_BRIDGE_CONTROLLER_RECOGNISER`)
  - `VOICE_WAKE_CREDENTIAL` (`voice-wake`) and `NORA_SERVICE_VOICE_WAKE` (`nora`)
- Optional: `VOICE_CONTROLLER_OPERATOR_RECOGNISER` for reading `voice-sidecar`'s `/v1/system/health` by hand.
- TTS provider credential: `GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON` (for `provider = "vertex"`, via `[google_cloud]`) or `MINIMAX_CN_API_KEY` (for `provider = "minimax_cn"`).

### Configuration

In `config.toml`:

```toml
[api]
private_host = "0.0.0.0"

[api.services.voice-wake]
contracts = ["intake"]
kinds = ["intake.woken_utterance"]
sources = ["discord"]
recogniser_env = "NORA_SERVICE_VOICE_WAKE"

[speech.tts]
enabled = true
provider = "vertex"          # or "minimax_cn"
sidecars = [{ guild = "<guild_id>", endpoint = "http://voice-sidecar:4600" }]
controller_credential_env = "VOICE_CONTROLLER_CREDENTIAL"
```

In `policy.toml`, set `voice = true` on **one text room** for that Discord server (not a voice channel). Every voice channel in that server speaks into that text room under its `persons` gate; at most one room per server may set `voice = true`. `[speech.tts] sidecars` decides whether the release wrapper requires voice credentials.

### Start

Apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper) with `{"files":["config.toml","secret.toml"]}`.

### How to see it works

- `docker exec stt curl -fsS http://127.0.0.1:8000/health` returns `200`.
- `docker exec voice-sidecar curl -fsS http://127.0.0.1:4600/ready` returns `200`.
- `docker exec voice-wake curl -fsS http://127.0.0.1:4601/ready` returns `200`.
- Join a voice channel with `/discord join`, then check `docker exec voice-sidecar curl -fsS http://127.0.0.1:4600/metrics`: `nora_voice_connections{state="connected"}` is `1`.

### How to disconnect

Stop active music in Discord with `/music stop`, remove `[speech.tts] sidecars` (set `sidecars = []`), remove `[api.services.voice-wake]`, and apply through the [release wrapper](#5-apply-a-change-through-the-release-wrapper).
