---
class: operations
subject: how to connect, verify and disconnect each chat platform and Discord voice
owns:
  - "platform connection: the prerequisites, per-service credentials, config, startup, checks and disconnect steps for each chat platform and Discord voice"
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/bridge-operations.md, rel: uses}
  - {to: docs/operations/work-door.md, rel: uses}
---

# Connect a platform

Each chat platform runs in a bridge container on the private `nora` Docker network. The bridge holds the platform session and speaks Nora's `platform` contract. Nora holds no chat account sessions in bridge mode.

How bridges queue events, emit telemetry and are replaced together with Nora lives in [bridge operations](bridge-operations.md). Which file holds each setting lives in [configuration](configuration.md). How the design treats each platform lives in [platform design](../design/platform/README.md).

## Shared steps

Do these once per platform you connect.

### 1. Generate per-service credentials

Run `nora auth service` inside Nora's environment. Each run prints one `credential` and one `recogniser` pair, shown once and not stored. Never reuse a pair across two services.

For each platform in use (`<PLATFORM>` is `SIGNAL`, `TELEGRAM`, `DISCORD`, `WHATSAPP` or `INSTAGRAM`):

| pair | goes into | purpose |
|---|---|---|
| `<PLATFORM>_BRIDGE_CREDENTIAL` | Nora (`secret.toml` or `.env`) | Nora sends it to the bridge |
| `<PLATFORM>_BRIDGE_RECOGNISER` | the bridge (`NORA_BRIDGE_RECOGNISER`) | the bridge checks Nora with it |
| `<PLATFORM>_BRIDGE_PROJECTION_CREDENTIAL` | `bridge-projection` | the publisher sends it to the bridge |
| `<PLATFORM>_BRIDGE_PROJECTION_RECOGNISER` | the bridge (`NORA_BRIDGE_PROJECTION_RECOGNISER`) | the bridge checks the publisher with it |
| `<PLATFORM>_BRIDGE_OPERATOR_RECOGNISER` *(optional)* | the bridge (`NORA_BRIDGE_OPERATOR_RECOGNISER`) | lets an operator read `/v1/system/health` by hand |

A bridge without `NORA_BRIDGE_RECOGNISER` keeps capturing messages, answers `503` on `/ready`, and rejects Nora's calls. A malformed recogniser stops the bridge from starting.

`NORA_BRIDGE_TOKEN` is still required (`:?`) in `docker-compose.yml` for four services:

- `instagram-bridge`: authenticates `/health`, `/accounts…`, `/posts…` and `/mentions` (`NORA_BRIDGE_API_TOKEN` falls back to `NORA_BRIDGE_TOKEN`).
- `nora`: authenticates `/app/v1/bridge/` and calls to Instagram's social routes.
- `voice-sidecar`: authenticates audio frames sent to `voice-wake`.
- `voice-wake`: checks audio frames received from `voice-sidecar`.

### 2. Choose an `account_key`

`account_key` is an opaque stream identifier, never derived from a phone number or account id. Use the same value in three places:

- `config.toml`: `[platforms.<name>] account_key`
- `.env`: `<PLATFORM>_BRIDGE_ACCOUNT_KEY` (passed to the bridge as `NORA_BRIDGE_ACCOUNT_KEY`)
- `bridge-projection`: `<PLATFORM>_BRIDGE_ACCOUNT_KEY`

`signal-bridge`, `discord-bridge` and `telegram-bridge` refuse an empty value, refuse `"default"`, and require `[a-z0-9_-]`. `whatsapp-bridge` and `instagram-bridge` refuse an empty value.

### 3. Admit people and rooms

With `[identity] backend = "file"`, add people to `identity.toml` (under `[[persons.<id>.<platform>]]`) and rooms to `policy.toml` (under `[[conversations]]`). Valid edits hot-reload within three seconds. See [policy.example.toml](../../policy.example.toml) and [identity.example.toml](../../identity.example.toml) for the exact shapes.

With `[identity] backend = "managed"`, manage people, accounts and room grants through the managed services ([configuration](configuration.md#managed-identity-and-access)).

### 4. Check what `docker-compose.yml` currently requires

`docker-compose.yml` currently requires all 19 `${VAR:?}` variables to parse, including Signal, Discord, WhatsApp, Instagram, portal auth and `NORA_BRIDGE_TOKEN`, and gives `nora` an unconditional `depends_on` on healthy `signal-bridge`. You cannot currently start a Compose stack without `signal-bridge` and those variables set.

### 5. Check readiness and silence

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

- A dedicated Signal account registered or linked into `./state/signal-cli`, owned by UID/GID `1000` (mode `700`). Keep this directory backed up; never re-register or unlink a live account without an explicit decision.
- Writable `./state/bridge/signal` for the capture journal and attachments.
- Redis (`nq-producer`), PostgreSQL (`db`) and `bridge-projection`.

### Credentials

- `SIGNAL_ACCOUNT` in `.env` (the registered phone number).
- Two `nora auth service` pairs: `SIGNAL_BRIDGE_CREDENTIAL` / `SIGNAL_BRIDGE_RECOGNISER` and `SIGNAL_BRIDGE_PROJECTION_CREDENTIAL` / `SIGNAL_BRIDGE_PROJECTION_RECOGNISER` (plus optional `SIGNAL_BRIDGE_OPERATOR_RECOGNISER`).
- `SIGNAL_BRIDGE_ACCOUNT_KEY` in `.env` (opaque `[a-z0-9_-]`, not `"default"`).
- Shared bridge settings required by Compose: `NORA_BRIDGE_CORRELATION_KEY`, `NORA_REDIS_PRODUCER_PASSWORD`, `POSTGRES_PASSWORD`.

### Configuration

In `config.toml`:

```toml
[platforms.signal]
enabled = true
mode = "bridge"
base_url = "http://signal-bridge:18090"
account_key = "signal-acct-1"
account = ""
# credential_env = "SIGNAL_BRIDGE_CREDENTIAL"
```

`mode` defaults to `"direct"` in code; set `"bridge"` for `signal-bridge`. List allowed rooms in `policy.toml` using the Signal `groupId` (base64). Run `nora groups` to list group ids.

### Start

```bash
docker compose up -d --no-deps --wait signal-bridge bridge-projection nora
```

`signal-bridge` listens on private port `18090` and publishes no host port.

### How to see it works

- `docker exec signal-bridge curl -fsS http://127.0.0.1:18090/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Signal healthy.
- Send a message in an admitted Signal group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.signal] enabled = false` in `config.toml` (only valid if another platform is enabled; Nora refuses to start with no platform enabled). Stop `signal-bridge` with `docker compose stop signal-bridge` and recreate `nora` if needed. Because `docker-compose.yml` has an unconditional `depends_on` on healthy `signal-bridge`, a later `docker compose up` for `nora` without `--no-deps` starts `signal-bridge` again. Keep `./state/signal-cli` unless you explicitly intend to retire the account.

---

## Telegram

`telegram-bridge` long-polls the Telegram Bot API over outbound HTTPS and publishes no port. It is **not** in `docker-compose.yml`; its service lives in the overlay [deploy/telegram-bridge/compose.yaml](../../deploy/telegram-bridge/compose.yaml). For webhook mode without a bridge container, see [work-door.md](work-door.md#let-telegram-call-her).

### What you need

- A Telegram bot token from `@BotFather` (`/newbot`).
- Group Privacy turned off in `@BotFather` (`/mybots` → bot → Bot Settings → Group Privacy → Turn off), or the bot only sees messages addressed to it.
- Writable `./state/bridge/telegram` for the capture journal.
- Redis (`nq-producer`), PostgreSQL (`db`) and `bridge-projection`.

### Credentials

- `TELEGRAM_BOT_TOKEN` in `.env`.
- Two `nora auth service` pairs: `TELEGRAM_BRIDGE_CREDENTIAL` / `TELEGRAM_BRIDGE_RECOGNISER` and `TELEGRAM_BRIDGE_PROJECTION_CREDENTIAL` / `TELEGRAM_BRIDGE_PROJECTION_RECOGNISER` (plus optional `TELEGRAM_BRIDGE_OPERATOR_RECOGNISER`).
- `TELEGRAM_BRIDGE_ACCOUNT_KEY` in `.env` (opaque `[a-z0-9_-]`, not `"default"`).
- Shared bridge settings required by the overlay: `NORA_BRIDGE_CORRELATION_KEY`, `NORA_REDIS_PRODUCER_PASSWORD`, `POSTGRES_PASSWORD`.

### Configuration

In `config.toml`:

```toml
[platforms.telegram]
enabled = true
base_url = "http://telegram-bridge:18094"
account_key = "telegram-acct-1"
# credential_env = "TELEGRAM_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. Add the bot to your group, copy the negative chat id (including the minus sign) from the URL after `#` at `web.telegram.org/a/`, and add a `[[conversations]]` entry with `platform = "telegram"`. If a group becomes a supergroup, list the old id in `also_ids`. For direct messages, put the person's numeric `user_id` under `[[persons.<id>.telegram]]` in `identity.toml`.

### Start

```bash
docker compose -f docker-compose.yml -f deploy/telegram-bridge/compose.yaml \
  up -d --build telegram-bridge bridge-projection nora
```

`telegram-bridge` listens on private port `18094` and publishes no host port.

The release pipeline does not build `telegram-bridge`. On a host managed by Komodo, placing `deploy/telegram-bridge/compose.yaml` in `compose.d/` layers it onto `scripts/secret_delivery.py`, but ordinary releases do not ship a new `telegram-bridge` image.

### How to see it works

- `docker exec telegram-bridge curl -fsS http://127.0.0.1:18094/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Telegram healthy.
- Send a message in an admitted Telegram group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.telegram] enabled = false` in `config.toml`, remove the Telegram entries from `policy.toml` if desired, and stop the container with `docker compose -f docker-compose.yml -f deploy/telegram-bridge/compose.yaml stop telegram-bridge`. Remove the overlay from `compose.d/` if you installed one.

---

## Discord

`discord-bridge` holds the Discord Gateway connection, slash commands, music player and voice hub. For voice channels and wake-word input, also follow [Discord voice](#discord-voice).

### What you need

- A Discord bot application and bot token, invited to your server.
- Writable `./state/bridge/discord` for the capture journal and attachments.
- Redis (`nq-producer`), PostgreSQL (`db`) and `bridge-projection`.

### Credentials

- `DISCORD_BOT_TOKEN` in `.env`.
- Two `nora auth service` pairs: `DISCORD_BRIDGE_CREDENTIAL` / `DISCORD_BRIDGE_RECOGNISER` and `DISCORD_BRIDGE_PROJECTION_CREDENTIAL` / `DISCORD_BRIDGE_PROJECTION_RECOGNISER` (plus optional `DISCORD_BRIDGE_OPERATOR_RECOGNISER`).
- `DISCORD_BRIDGE_ACCOUNT_KEY` in `.env` (opaque `[a-z0-9_-]`, not `"default"`).
- Shared bridge settings required by Compose: `NORA_BRIDGE_CORRELATION_KEY`, `NORA_REDIS_PRODUCER_PASSWORD`, `POSTGRES_PASSWORD`.
- If using voice, also set `VOICE_CONTROLLER_CREDENTIAL` and `VOICE_OWNER_RECOGNISER` (see [Discord voice](#discord-voice)).

### Configuration

In `config.toml`:

```toml
[platforms.discord]
enabled = true
mode = "bridge"
token_env = "DISCORD_BOT_TOKEN"
base_url = "http://discord-bridge:18093"
account_key = "discord-acct-1"
# credential_env = "DISCORD_BRIDGE_CREDENTIAL"
```

`mode` defaults to `"direct"` in code; set `"bridge"` so `discord-bridge` is the sole Gateway owner. Never run direct mode and `discord-bridge` with the same bot token.

Add rooms to `policy.toml` with `platform = "discord"` and `id = "<guild_id>/<channel_id>"`. Run `nora groups` to list servers and channels, or turn on Developer Mode in Discord to copy the ids. In file identity mode, run `nora persons pending` to see unresolved Discord user snowflakes.

### Start

```bash
docker compose up -d --no-deps --wait discord-bridge bridge-projection nora
```

`discord-bridge` listens on private port `18093` and publishes no host port.

### How to see it works

- `docker exec discord-bridge curl -fsS http://127.0.0.1:18093/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Discord healthy.
- Send a message in an admitted channel and confirm Nora replies. Send one in an un-admitted channel and confirm she stays silent.

### How to disconnect

Set `[platforms.discord] enabled = false` in `config.toml` and run `docker compose stop discord-bridge`. If voice is connected, disconnect [Discord voice](#discord-voice) first.

---

## WhatsApp

`whatsapp-bridge` is a Node process using Baileys. It holds the linked-device session in `./state/whatsapp` and publishes no host port.

### What you need

- A WhatsApp account on a phone that can scan a QR code.
- `./state/whatsapp` (mode `700`) for the linked session and `./state/bridge/whatsapp` for the capture journal.
- Redis (`nq-producer`), PostgreSQL (`db`) and `bridge-projection`.

### Credentials

- No API token; authentication is the linked session in `./state/whatsapp`.
- Two `nora auth service` pairs: `WHATSAPP_BRIDGE_CREDENTIAL` / `WHATSAPP_BRIDGE_RECOGNISER` and `WHATSAPP_BRIDGE_PROJECTION_CREDENTIAL` / `WHATSAPP_BRIDGE_PROJECTION_RECOGNISER` (plus optional `WHATSAPP_BRIDGE_OPERATOR_RECOGNISER`).
- `WHATSAPP_BRIDGE_ACCOUNT_KEY` in `.env` (non-empty opaque key).
- Shared bridge settings required by Compose: `NORA_BRIDGE_CORRELATION_KEY`, `NORA_REDIS_PRODUCER_PASSWORD`, `POSTGRES_PASSWORD`.

### Configuration

In `config.toml`:

```toml
[platforms.whatsapp]
enabled = true
mode = "bridge"
base_url = "http://whatsapp-bridge:18081"
account_key = "whatsapp-acct-1"
# credential_env = "WHATSAPP_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. Add group rooms to `policy.toml` with `platform = "whatsapp"` and the group JID ending in `@g.us`. Private chats cannot be listed in `[[conversations]]`.

### Start

First, pair the device into a fresh directory with the container log driver disabled (the QR code carries a session secret):

```bash
umask 077
IMG=$(docker inspect --format '{{.Config.Image}}' whatsapp-bridge)
mkdir state/whatsapp-new
docker run --rm -it --log-driver none --user "$(id -u):$(id -g)" \
  -v "$PWD/state/whatsapp-new:/app/session" "$IMG" node bridge.js --pair
```

On the phone: Settings → Linked Devices → Link a device, then scan the QR. When pairing completes, install the session with the bridge stopped:

```bash
docker stop whatsapp-bridge
cp -a state/whatsapp-new/. state/whatsapp/
rm -rf state/whatsapp-new
chmod 700 state/whatsapp
docker compose up -d --no-deps --wait whatsapp-bridge bridge-projection nora
```

Ensure the files in `state/whatsapp` are owned by `docker exec whatsapp-bridge id -u`. For re-linking an existing account from the web app, see [whatsapp design](../design/platform/whatsapp.md#linking-again).

### How to see it works

- `docker exec whatsapp-bridge curl -fsS http://127.0.0.1:18081/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports `whatsapp` connected.
- Send a message in an admitted group and confirm Nora replies. Send one in an un-admitted group and confirm she stays silent.

### How to disconnect

Set `[platforms.whatsapp] enabled = false` in `config.toml` and run `docker compose stop whatsapp-bridge`. Losing `./state/whatsapp` drops the pairing, not message history in PostgreSQL.

---

## Instagram

`instagram-bridge` is a Go process using `instameow` (mautrix-meta). It holds the cookie session in `./state/instagram` and publishes no host port.

### What you need

- A browser login session on a home connection. Export cookies as a raw `Copy as cURL` paste (a password sign-in from a server is avoided because the client cannot answer a captcha).
- `./state/instagram` (mode `700`) for `cookies.json` and `./state/bridge/instagram` for the capture journal.
- Redis (`nq-producer`), PostgreSQL (`db`) and `bridge-projection`.

### Credentials

- `NORA_BRIDGE_TOKEN` in `.env` (used for `/health`, `/accounts…`, `/posts…` and `/mentions`; `NORA_BRIDGE_API_TOKEN` falls back to it).
- `NORA_INSTAGRAM_WRITE_TOKEN` *(optional)*: separate bearer for `/social/actions` and `/social/state`. Must differ from `NORA_BRIDGE_TOKEN`.
- Two `nora auth service` pairs: `INSTAGRAM_BRIDGE_CREDENTIAL` / `INSTAGRAM_BRIDGE_RECOGNISER` and `INSTAGRAM_BRIDGE_PROJECTION_CREDENTIAL` / `INSTAGRAM_BRIDGE_PROJECTION_RECOGNISER` (plus optional `INSTAGRAM_BRIDGE_OPERATOR_RECOGNISER`).
- `INSTAGRAM_BRIDGE_ACCOUNT_KEY` in `.env` (non-empty opaque key).
- Shared bridge settings required by Compose: `NORA_BRIDGE_CORRELATION_KEY`, `NORA_REDIS_PRODUCER_PASSWORD`, `POSTGRES_PASSWORD`.
- Optional comment-write controls: `INSTAGRAM_COMMENT_WRITES` (default `off`), `INSTAGRAM_COMMENT_DAILY_CAP` (default `10`), `INSTAGRAM_COMMENT_MIN_INTERVAL` (default `90s`), and `INSTAGRAM_*_DOC_ID`.

### Configuration

In `config.toml`:

```toml
[platforms.instagram]
enabled = true
mode = "bridge"
base_url = "http://instagram-bridge:18082"
account_key = "instagram-acct-1"
# credential_env = "INSTAGRAM_BRIDGE_CREDENTIAL"
```

`mode` only accepts `"bridge"`. On first boot, drop the raw `Copy as cURL` output at `state/instagram/cookies.curl`. When `cookies.json` is absent, the bridge reads `cookies.curl` once and normalizes it into `cookies.json`.

### Start

```bash
docker compose up -d --no-deps --wait instagram-bridge bridge-projection nora
```

`instagram-bridge` listens on private port `18082` and publishes no host port. An Instagram challenge is a normal state reported in health; restarting does not clear it.

### How to see it works

- `docker exec instagram-bridge curl -fsS http://127.0.0.1:18082/ready` returns `200`.
- `curl -fsS http://127.0.0.1:9100/health` reports Instagram healthy.
- Send a message in an admitted Instagram conversation and confirm Nora replies.

### How to disconnect

Set `[platforms.instagram] enabled = false` in `config.toml` and run `docker compose stop instagram-bridge`. Keep `./state/instagram/cookies.json` private; deleting it removes the session and requires a new browser export.

---

## Discord voice

Voice adds three containers on the private `nora` network: `voice-sidecar` (audio controller, port `4600`), `voice-wake` (wake gate, port `4601`, TCP seam `4599`) and `stt` (speech-to-text, port `8000`).

### What you need

- A working [Discord](#discord) connection in bridge mode (`discord-bridge` owns the voice hub).
- The `stt` service running and healthy.
- Durable volume `audio-controller-state` mounted at `/var/lib/audio-controller` in `voice-sidecar`.

### Credentials

- `DISCORD_BOT_TOKEN` in `.env` (shared with `voice-sidecar`).
- `NORA_BRIDGE_TOKEN` in `.env` (authenticates audio frames from `voice-sidecar` to `voice-wake`).
- Three `nora auth service` pairs:
  - `VOICE_CONTROLLER_CREDENTIAL` (`discord-bridge`) and `VOICE_CONTROLLER_RECOGNISER` (`voice-sidecar`)
  - `VOICE_OWNER_CREDENTIAL` (`voice-sidecar`) and `VOICE_OWNER_RECOGNISER` (`discord-bridge`, as `NORA_BRIDGE_CONTROLLER_RECOGNISER`)
  - `VOICE_WAKE_CREDENTIAL` (`voice-wake`) and `NORA_SERVICE_VOICE_WAKE` (Nora's `secret.toml`)
- Optional: `VOICE_CONTROLLER_OPERATOR_RECOGNISER` for reading `voice-sidecar`'s `/v1/system/health` by hand.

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
sidecars = ["<guild_id>"]
# controller_credential_env = "VOICE_CONTROLLER_CREDENTIAL"

[speech.wake]
enabled = true
```

Mark the target voice channel's room with `voice = true` in `policy.toml`. `[speech.tts] sidecars` decides whether the deploy wrapper requires voice credentials.

### Start

```bash
docker compose up -d --no-deps --wait stt voice-sidecar discord-bridge nora voice-wake
```

### How to see it works

- `docker exec stt curl -fsS http://127.0.0.1:8000/health` returns `200`.
- `docker exec voice-sidecar curl -fsS http://127.0.0.1:4600/ready` returns `200`.
- `docker exec voice-wake curl -fsS http://127.0.0.1:4601/ready` returns `200`.
- Check `curl -fsS http://127.0.0.1:4600/metrics` inside `voice-sidecar`: `nora_voice_connections{state="connected"}` is `1` once joined to a voice channel.

### How to disconnect

Stop any active music in Discord first (`/stop`), then stop the voice containers:

```bash
docker compose stop voice-wake voice-sidecar
```

Set `[speech.tts] sidecars = []` and `[speech.wake] enabled = false` in `config.toml`, and remove `[api.services.voice-wake]` if retiring voice.
