# nora-voice-sidecar

Audio-controller for Nora's Discord voice channel, per
`docs/design/voice/README.md` (phase 1). It is the
SOLE owner of the Discord voice connection: every audio stream in and out
of the channel goes through it. The process with Discord's gateway (the
Discord bridge, or Nora in direct mode) asks it through the `voice` contract
of Nora's API and decides everything: queue, resolve. The controller only
plays. The receive side of the original stage-2 design
(`docs/design/voice/README.md`) is unchanged: per-user Opus
streams are DAVE-decrypted (see `DAVE-NOTES.md`), decoded to PCM, and
forwarded `{user_id, pcm}` over the local TCP seam for the wake gate (see
`TRANSPORT.md`).

**Dumb pipe:** no wake-word, no STT, no AI, no resolve, no music queue.
All of that lives in the Python stack. **Audio is transient:** PCM is
forwarded, music flows CDN → ffmpeg → Discord, TTS arrives as a bounded
POST body — nothing is stored.

## The `voice` contract

It serves its part of Nora's API, declared in `nora/voice/adapters/contract.py`
and written out in `contract.json`, which it answers at `GET /v1/contract`:

| address | is |
|---|---|
| `GET /v1/voice/connections` | the connection of each server it was told of, idle ones too, each with its `run`: a new one with each join and each end |
| `POST /v1/voice/operations` | `join`, `leave`, `say`, `play`, `stop`, `pause`, `resume`, `set_volume` |
| `GET /v1/voice/operations/{id}` | what became of an operation, to whoever sent it |
| `GET /v1/system/health` | its parts as it measures them now, to an operator too |

An operation is made for one run. For an earlier run it is `uncertain` with
the reason `earlier_run`, and nothing is done. The same `id` again answers what
became of the first, `pending` while it is under way, and never does it twice;
the same `id` for something else is `rejected`. Its records live as long as the
process: a new start gives every connection a new run, so an old request does
nothing then either.

A caller is known by a credential of its own (`Authorization: Bearer`), or gets
`401` before its body is read. The listener accepts at most 64 connections.

Events (`track_finished`, `stream_failed`, `speech_finished`,
`connection_lost`, `room_emptied`) go to the owner's
`POST /v1/voice/operations` as `playback_event`, each with an `id` of its own.
Undelivered ones wait in a bounded outbox (256 at most, the oldest dropped and
counted) and are sent again with growing pauses until the owner says how they
ended.

Speech preempts music with a hard cut (no ducking): the music ffmpeg is
killed, the slot remembered as suspended, and the track revives at the
cut position when speech drains (ffmpeg `-ss`; `position_policy` is
`approximate_seek` — the consumed-frames count, not sample-exact). Durable desired-state (`STATE_DIR`, one `<guild_id>.json` per guild): `leave` writes
`idle`, a successful join writes `connected`; boot joins only when the
file says `connected`. There is no env fallback channel: a process serving several guilds has no single one to return to, so it boots idle until a join.

## Layout

- `src/service.mjs` — **production entry** (the container's `entrypoint` in Compose).
  Thin: env reading, real seams (discord.js join, AudioPlayer, ffmpeg
  spawn, fetch, timers), boot decision, wiring.
- `src/door.mjs` — the listener: callers, sizes, addresses, answers.
- `src/auth.mjs` — which caller a credential is, from its recogniser.
- `src/contract.mjs` — `contract.json`, and whether a body fits it.
- `src/records.mjs` — one record for each operation, done once.
- `src/controller.mjs` — what each operation does, `createCore` (wires the
  seams).
- `src/lifecycle.mjs` — serialized connection lifecycle + generation
  tokens + desired-state + voice-death / channel-emptied observation.
- `src/arbiter.mjs` — music/speech arbitration state machine, ffmpeg
  ownership (spawn → SIGTERM → SIGKILL escalation, 30 s stall watch),
  bounded speech queue.
- `src/outbox.mjs` — event queue with backoff retry.
- `src/state_store.mjs` — atomic desired-state file.
- `src/recv.js` — `join(guildId, channelId, token)` → PCM event bus;
  `createPump()` → `pump(pcm, userId)` TCP forwarder with a per-user
  connected-state backlog bound; frame codec.
- `src/wav.js` — streaming WAV writer (spike verification only).
- `spike.mjs` — harness: `--mock` (no token, proves the plumbing) and
  `--live` (operator-run real-guild spike).
- `consume.mjs` — stand-in wake-gate consumer printing
  bytes/frames/silence stats.
- `smoke_test.mjs` — self-contained smoke test (see below).
- `test/` — `node --test` suites (`npm test`): operations, door, arbiter,
  outbox, desired-state/boot, pump bound. `test/stand_in.mjs` is the controller
  over stand-ins for Discord, for `tests/contract/test_voice_controller_contract.py`.
- `DAVE-NOTES.md` — file:line proof the pinned library decrypts DAVE.
- `TRANSPORT.md` — the TCP frame format on the wake-gate seam.

## Configuration (env)

| var | default | meaning |
|---|---|---|
| `DISCORD_BOT_TOKEN` | — | bot token; from the operator's `.env`, never committed |
| ~~`GUILD_ID`~~ / ~~`CHANNEL_ID`~~ | — | **GONE 2026-09-17.** The process has no guild identity: a connection is created by a `join` and restored at boot from `STATE_DIR`. Setting these is a silent no-op. Which guilds exist is nora's `[speech.tts] sidecars`. |
| `PUMP_HOST` | `127.0.0.1` | where the wake gate (stage 3) will listen |
| `PUMP_PORT` | `4599` | wake-gate seam port (frame format: `TRANSPORT.md`) |
| `HOST` | `127.0.0.1` | HTTP bind |
| `PORT` | `4600` | HTTP port |
| `VOICE_CONTROLLER_RECOGNISER` | — | what it knows its owner by: the recogniser of a credential from `nora auth service`. Needed |
| `VOICE_CONTROLLER_OPERATOR_RECOGNISER` | — | optional: an operator who reads its health by hand |
| `VOICE_OWNER_URL` | `http://discord-bridge:18093` | the process events go to; in direct mode Nora's private door |
| `VOICE_OWNER_CREDENTIAL` | — | what that process knows it by. Needed |
| `NORA_BRIDGE_TOKEN` | — | what the wake gate takes sound with |
| `STATE_DIR` | `/var/lib/audio-controller` | durable desired-state DIRECTORY, one `<guild_id>.json` per guild (atomic writes). A file whose name is not a guild snowflake is skipped at boot. |

The token is read from the environment only — it is never logged, never
written, and there is no default that would "work".

## Probes

`GET /live`, `/ready` and `/metrics` take no credential and name nobody.
`/live` answers whenever the process is up. `/ready` is 503 and names what is
missing while it has no recogniser of its owner or no credential for it; no
voice connection is no fault. Compose asks `/ready`.
`GET /v1/system/health` says whether Discord, the owner and the wake gate are
reached.

## Runtime dependencies

Exact pins (stage-2 decision): `@discordjs/voice@0.19.2`,
`@snazzah/davey@0.1.12`. Required to run, as in the verified prototype:
`discord.js` (gateway client), `@discordjs/opus` (Opus decode backend for
`prism-media`), `prism-media` (Opus→PCM decoder stream). Everything is
locked in `package-lock.json`; the image installs with `npm ci`.

## Verify the plumbing (no token)

```bash
npm ci
node smoke_test.mjs        # or: npm run smoke
```

The smoke test runs `spike.mjs --mock` — two synthetic users' PCM through
the real pump → TCP → frame-parser path — and asserts the prototype's
measured numbers (both users heard, 75 frames / 288000 bytes / ~1.50 s each,
sane silence ratio), then re-parses the framed fixture through
`consume.mjs --file` to the same numbers. Artifacts go to a temp dir, not
the repo tree.

## Live spike (operator only)

```bash
DISCORD_BOT_TOKEN=... GUILD_ID=... CHANNEL_ID=... npm run spike:live
# optionally also forward to a listener (consume.mjs or the wake gate):
DISCORD_BOT_TOKEN=... GUILD_ID=... CHANNEL_ID=... PUMP=1 npm run spike:live
```

Prints a `listening: user <id>` line per speaker, writes one WAV per user to
`recordings/`. Verify: WAV is non-silent, intelligible Cantonese. Ctrl-C
stops and prints stats. In another terminal, `npm run consume` listens on
`127.0.0.1:4599` and prints the same stats live — that is the seam the
Python wake gate will attach to. **This gate has PASSED** (real-guild DAVE
spike, decrypted PCM verified); it stays here for re-verification after
dependency upgrades.

## Container

It shares the image of the three voice services, [`../voice/Dockerfile`](../voice/Dockerfile),
in a container of its own, from `/opt/voice-sidecar`. A stage on `node:24-trixie-slim`
runs `npm ci` from the lockfile, with python3/make/g++ for the native audio source where
no compatible prebuild is available; the image that runs has Node, curl for the
healthcheck and ffmpeg for playback, and no compiler. It uses a non-root user uid/gid 1000
and no build-time secret. The compose service
(`voice-sidecar` in the repo-root `docker-compose.yml`) publishes NO ports —
it is reachable only on the private `nora` network, and the wake gate will
reach it there in stage 3.

## Notes

- Node 24+, plain ESM JS, no build step.
- The scoped npm override keeps `@discordjs/node-pre-gyp` on patched `tar` 7.
  This is the install-time prebuild downloader used by `@discordjs/opus`;
  upstream still requests vulnerable `tar` 6. Remove the override when upstream
  accepts patched tar, after verifying native installation again.
- `recordings/` and `node_modules/` are gitignored; spike WAVs are
  verification artifacts, not retained audio.
