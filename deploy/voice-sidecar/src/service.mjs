// Entry of the voice controller: reads the environment, builds the real seams (discord.js, @discordjs/voice,
// ffmpeg, fetch, timers), rejoins what was joined, and serves its part of Nora's API. All rules live in the
// modules it wires. No sound is written to disk.

import { spawn, execFileSync } from 'node:child_process';
import { Readable } from 'node:stream';
import { pathToFileURL } from 'node:url';
import {
  createAudioPlayer,
  createAudioResource,
  entersState,
  NoSubscriberBehavior,
  StreamType,
} from '@discordjs/voice';

import { readdir } from 'node:fs/promises';
import { appendFileSync, renameSync, statSync } from 'node:fs';
import path from 'node:path';

import { createCallers } from './auth.mjs';
import { createController, createCore } from './controller.mjs';
import { createDoor } from './door.mjs';
import { bootChannel } from './lifecycle.mjs';
import { realClock } from './outbox.mjs';
import { createRecords } from './records.mjs';
import { join, createPump } from './recv.js';
import { containedFile, createStateStore, guildsFromStateFiles } from './state_store.mjs';

const HOST = process.env.HOST ?? '127.0.0.1';
const PORT = Number(process.env.PORT ?? 4600);
const PUMP_HOST = process.env.PUMP_HOST ?? '127.0.0.1';
const PUMP_PORT = Number(process.env.PUMP_PORT ?? 4599);
// The process that owns the connections and the player on them, and what it knows this one by. With
// `[platforms.discord] mode = "bridge"` that is the Discord bridge, else Nora's private door.
const OWNER = {
  url: (process.env.VOICE_OWNER_URL ?? 'http://discord-bridge:18093').replace(/\/+$/, ''),
  credential: process.env.VOICE_OWNER_CREDENTIAL ?? '',
};
// What recognises that process here, and the operator. Never the credentials themselves.
const RECOGNISER_ENV = 'VOICE_CONTROLLER_RECOGNISER';
const OPERATOR_RECOGNISER_ENV = 'VOICE_CONTROLLER_OPERATOR_RECOGNISER';
// Where Discord's own API is, for a run against a stand-in for it.
const DISCORD_API = (process.env.DISCORD_API_BASE ?? 'https://discord.com/api/v10').replace(/\/+$/, '');
// A DIRECTORY now, one `<guild_id>.json` inside it (multi-guild 2026-09-17).
// Configured guilds come from Nora's existing [speech.tts].sidecars list,
// mounted read-only at /app/config.toml. State records desired connections,
// but cannot grant admission to a guild removed from that configuration.
const STATE_DIR = process.env.STATE_DIR ?? '/var/lib/audio-controller';

// The Discord bot credential is separate from the shared service bearer.
const TOKEN = process.env.DISCORD_BOT_TOKEN;
// The shared word of the wake-gate seam, which its hello carries. Required, so a
// process without it refuses to start rather than send audio nobody takes.
const BRIDGE_TOKEN = process.env.NORA_BRIDGE_TOKEN || '';

// Mirror of the log into the state VOLUME, which survives what stdout does
// not. `docker logs` keeps nothing across `up -d --force-recreate`, and that
// is the command every deploy runs — so the loop has been: music breaks,
// restart to restore service, the evidence is destroyed by the act of
// restoring it, the mechanism is guessed at. Four rounds of that, and the
// one line that would have named the cause (ffmpeg's stderr tail, which
// crosses to nora in NO event) died with the container every time.
//
// `/var/lib/audio-controller` is a named volume and already survives both
// recreate and image rebuild — the desired-state files there predate them.
const LOG_PATH = path.join(STATE_DIR, 'voc.log');
const LOG_MAX_BYTES = 16 * 1024 * 1024;
let logSize = -1; // -1 = not yet known; a failed stat disables the mirror

function mirrorLog(text) {
  if (logSize === null) return; // disabled after a failure — never retried per line
  try {
    if (logSize < 0) {
      try {
        logSize = statSync(LOG_PATH).size;
      } catch {
        logSize = 0; // absent is fine: the first append creates it
      }
    }
    if (logSize > LOG_MAX_BYTES) {
      // One generation back, not a ring: a wedge is diagnosed from the hours
      // around it, and two files bound the disk without hiding them.
      try {
        renameSync(LOG_PATH, `${LOG_PATH}.1`);
      } catch {
        /* keep appending rather than lose the line */
      }
      logSize = 0;
    }
    appendFileSync(LOG_PATH, text + '\n');
    logSize += text.length + 1;
  } catch {
    // Logging must never be able to stop playback. One failure disables the
    // mirror for the life of the process; stdout is unaffected.
    logSize = null;
  }
}

function log(event, fields = {}) {
  // The record docs/design/obs/README.md describes under "What a log line is".
  const failed = event === 'error' || event === 'stream-failed' || event === 'event_delivery_failed';
  const line = JSON.stringify({
    event, ...fields, timestamp: new Date().toISOString(),
    level: failed ? 'ERROR' : 'INFO', severity_number: failed ? 17 : 9,
    'service.name': 'voice-sidecar', logger: 'voice-sidecar', message: fields.event ?? event,
  });
  mirrorLog(line);
  console.log(line);
}

// The real joinVoice seam: pump + discord.js join + AudioPlayer, one per
// connection. The wake TCP framing is unchanged from the receive sidecar.
//
// Pump ownership (2026-09-16 audit N-5/CN-2): every failed construction
// path closes what it built — the fresh pump's TCP socket and whatever the
// join already assembled — and the PREVIOUS pump is closed only once its
// replacement is fully joined, so a failed replacement never kills a
// working pump. Exported with injected seams so these rules are testable;
// main() passes the real implementations.
export function createJoinVoice({ joinImpl, createPumpImpl, createPlayerImpl, log: logFn }) {
  let frames = 0; // of anybody's sound, since the process started
  let currentPump = null;

  async function joinVoice(channelId) {
    const pump = createPumpImpl(channelId);
    let joined = null;
    let session = { pump };
    try {
      joined = await joinImpl(channelId);
      const player = createPlayerImpl();
      // `subscribe()` returns undefined instead of throwing when the
      // connection can't take a subscriber (e.g. already destroyed) — with
      // NoSubscriberBehavior.Pause that failure was previously invisible:
      // ffmpeg runs, decodes, never stalls, and the player just sits
      // AutoPaused with nothing reaching Discord (measured 2026-09-20,
      // guild 100000000000000201 — one `play` log, no error, no sound).
      const subscription = joined.connection.subscribe(player);
      if (!subscription) {
        logFn('error', { event: 'subscribe_failed', channel_id: channelId });
      } else {
        logFn('subscribe', { ok: true, channel_id: channelId });
      }

      joined.bus.on('listening', (userId) => {
        logFn('listening', { user_id: userId, channel_id: channelId });
      });
      joined.bus.on('pcm', (userId, pcm) => {
        frames += 1;
        session.pump(pcm, userId);
      });
      joined.bus.on('streamError', (userId, err) => {
        logFn('error', { event: 'receive_stream_error', user_id: userId, error: String(err?.message ?? err) });
      });

      // The replacement is fully joined: NOW the old pump is superseded.
      if (currentPump) {
        try {
          currentPump.close();
        } catch {
          /* already closed */
        }
      }
      currentPump = pump;
      // The gate is told the room as its connection begins, so another room is another one.
      session = { ...joined, pump, player, moved: (to) => {
        session.pump.close();
        session.pump = currentPump = createPumpImpl(to);
      } };
      return session;
    } catch (err) {
      try {
        pump.close();
      } catch {
        /* never connected */
      }
      if (joined?.leave) {
        try {
          await joined.leave();
        } catch {
          /* half-open socket */
        }
      }
      throw err;
    }
  }

  return { joinVoice, framesHeard: () => frames, currentPump: () => currentPump };
}

// python3 is already installed in the sidecar image; use its stdlib TOML
// parser rather than interpreting TOML a second way or adding a dependency.
export function loadConfiguredGuilds(configPath = '/app/config.toml') {
  try {
    const result = execFileSync('python3', ['-c', `
import json, sys, tomllib
with open(sys.argv[1], 'rb') as stream:
    entries = tomllib.load(stream).get('speech', {}).get('tts', {}).get('sidecars', [])
guilds = [entry['guild'] for entry in entries]
if any(not isinstance(guild, str) or not guild.isascii() or not guild.isdecimal()
       or not 17 <= len(guild) <= 20 for guild in guilds):
    raise ValueError('invalid guild')
print(json.dumps(guilds))
`, configPath], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    return new Set(JSON.parse(result));
  } catch {
    // Neither TOML values nor parser/subprocess diagnostics may reach logs.
    throw new Error('Cannot load configured voice guilds; refusing to start');
  }
}

/** Why this process cannot do its work, or null. An operator only sees how it is, so one among the
 * `callers` is nobody who could ask it to do any. */
export function notReady({ guilds, callers, owner, token }) {
  if (!guilds) return null; // voice is off here: there is nothing to do
  if (!callers.some((one) => one.service)) return `${RECOGNISER_ENV} is not set, so nobody can be told from anybody else`;
  if (!owner.credential) return 'VOICE_OWNER_CREDENTIAL is not set, so what happens can be told to nobody';
  if (!token) return 'DISCORD_BOT_TOKEN is not set, so no server can be joined';
  return null;
}

/** The process's own health, in the parts the contract tells. */
export function healthOf({ cores, token, pumps }) {
  const part = (id, reason, state = 'degraded') => ({
    id, state: reason ? state : 'ok', reason: reason ?? null, last_event_age_seconds: null, set_aside: null, set_aside_oldest_seconds: null,
  });
  const any = (test) => cores.some(test);
  return [
    part('discord', token ? null : 'no_token', 'unavailable'),
    part('kept-state', any((c) => !c.lifecycle.stateWriteOk()) ? 'not_written' : null),
    part('events', any((c) => c.outbox.dropped()) ? 'some_were_lost' : any((c) => c.outbox.stuck()) ? 'owner_does_not_take_them' : null),
    part('playback', any((c) => c.arbiter.lastError()) ? 'last_stream_failed' : null),
    part('wake-gate', pumps.some((p) => p.away()) ? 'not_reached' : null),
  ];
}

/** The numbers of the process, naming no server and nobody. */
export function metricsOf({ controller, pumps, frames }) {
  const lines = [];
  const metric = (name, kind, samples) => {
    lines.push(`# TYPE ${name} ${kind}`);
    for (const [labels, value] of samples) {
      const said = Object.entries(labels).map(([k, v]) => `${k}="${v}"`).join(',');
      lines.push(`${name}${said ? `{${said}}` : ''} ${value}`);
    }
  };
  const cores = controller.cores();
  const sum = (of) => cores.reduce((n, core) => n + of(core), 0);
  const states = controller.connections().map((c) => c.state);
  metric('nora_voice_connections', 'gauge', ['idle', 'connecting', 'connected'].map((state) => [{ state }, states.filter((s) => s === state).length]));
  metric('nora_voice_operations_total', 'counter', controller.outcomes().map(([kind, outcome, n]) => [{ kind, outcome }, n]));
  metric('nora_voice_events_total', 'counter', [[{}, sum((c) => c.outbox.count())]]);
  metric('nora_voice_events_waiting', 'gauge', [[{}, sum((c) => c.outbox.pendingCount())]]);
  metric('nora_voice_events_dropped_total', 'counter', [[{}, sum((c) => c.outbox.dropped())]]);
  // Kills that never reaped while nothing plays: every later start waits behind them.
  metric('nora_voice_pending_reaps', 'gauge', [[{}, sum((c) => c.arbiter.statusSnapshot().pending_reaps)]]);
  metric('nora_voice_frames_heard_total', 'counter', [[{}, frames()]]);
  const stats = pumps.map((p) => p.stats());
  metric('nora_voice_frames_dropped_total', 'counter', [
    [{ reason: 'backlog' }, stats.reduce((n, s) => n + s.backlog_dropped, 0)],
    [{ reason: 'no_listener' }, stats.reduce((n, s) => n + s.no_listener_dropped, 0)],
  ]);
  return `${lines.join('\n')}\n`;
}

/** Who may ask here: the process that owns the connections all of it, the operator how it is. */
export function callersFromEnv(env) {
  const callers = [];
  const add = (name, recogniser, caller) => {
    if (recogniser?.trim()) callers.push({ name, recogniser: recogniser.trim(), kinds: null, collections: null, ...caller });
  };
  add('nora', env[RECOGNISER_ENV], { service: true });
  add('operator', env[OPERATOR_RECOGNISER_ENV], { service: false });
  return callers;
}

async function main() {
  const configuredGuilds = loadConfiguredGuilds();
  const callers = callersFromEnv(process.env);
  const identify = createCallers(callers);
  const joins = [];

  // One core for each configured guild from the start, because an idle connection has a run too, which a join
  // is made for. They share the bot token and the socket out front, and nothing else.
  function makeCore(guildId) {
    const say = (event, fields = {}) => log(event, { guild_id: guildId, ...fields });
    // Each guild gets its OWN pump, so its own wake-seam connection: the
    // hello frame on that connection is what tells the gate which guild and
    // which room the audio is from.
    const seam = createJoinVoice({
      joinImpl: (channelId) => join(guildId, channelId, TOKEN, { api: DISCORD_API }),
      createPumpImpl: (channelId) => createPump({ guildId, channelId, token: BRIDGE_TOKEN, host: PUMP_HOST, port: PUMP_PORT }),
      createPlayerImpl: () =>
        createAudioPlayer({
          behaviors: { noSubscriber: NoSubscriberBehavior.Pause },
        }),
      log: say,
    });
    joins.push(seam);
    return createCore({
      guildId,
      joinVoice: seam.joinVoice,
      entersStateFn: (connection, status, timeoutMs) => entersState(connection, status, timeoutMs),
      stateStore: createStateStore({ path: containedFile(STATE_DIR, `${guildId}.json`) }),
      spawn: (args) => spawn('ffmpeg', args, { stdio: ['ignore', 'pipe', 'pipe'] }),
      createMusicResource: (stream) =>
        createAudioResource(stream, { inputType: StreamType.Raw, inlineVolume: true }),
      createSpeechResource: (audio) =>
        // Arbitrary: the demuxer probes mp3/wav itself (ffmpeg is in the image).
        createAudioResource(Readable.from([audio]), { inputType: StreamType.Arbitrary }),
      fetchImpl: (...args) => fetch(...args),
      owner: OWNER,
      isMember: async () => {
        if (!TOKEN) return false;
        const response = await fetch(`${DISCORD_API}/guilds/${guildId}`, {
          headers: { Authorization: `Bot ${TOKEN}` },
          signal: AbortSignal.timeout(5000),
        });
        await response.body?.cancel();
        return response.ok;
      },
      clock: realClock,
      log: say,
    });
  }

  const controller = createController({ guildIds: configuredGuilds, makeCore, records: createRecords({ log }), log });
  const pumps = () => joins.map((seam) => seam.currentPump()).filter(Boolean);
  const server = createDoor({
    identify,
    connections: controller.connections,
    submit: controller.submit,
    recorded: controller.recorded,
    health: () => healthOf({ cores: controller.cores(), token: TOKEN, pumps: pumps() }),
    ready: () => notReady({ guilds: configuredGuilds.size, callers, owner: OWNER, token: TOKEN }),
    metrics: () => metricsOf({ controller, pumps: pumps(), frames: () => joins.reduce((n, seam) => n + seam.framesHeard(), 0) }),
    log,
  });

  server.on('error', (err) => {
    // Nobody can ask it anything if it cannot bind — die with a clear
    // log line and let the container's restart policy retry.
    log('error', { event: 'door_failed', error: `${HOST}:${PORT}: ${err.message}` });
    process.exit(1);
  });
  server.listen(PORT, HOST, () => {
    log('listening_http', { host: HOST, port: PORT });
  });

  // Boot (docs/design/voice/README.md «Connection lifecycle»): restore whatever the STATE DIRECTORY says was connected.
  // Restore only guilds still present in the shared configuration.
  //
  // A guild whose file says `idle` is NOT restored and NOT created: a restart
  // must not rejoin a channel someone just left. A file that cannot be read
  // is not a first boot either — fail closed, log loudly, stay out.
  if (TOKEN) {
    let files = [];
    try {
      files = (await readdir(STATE_DIR)).filter((f) => f.endsWith('.json'));
    } catch (err) {
      if (err?.code !== 'ENOENT') {
        log('error', { event: 'state_dir_read_failed', path: STATE_DIR, error: String(err?.message ?? err) });
      }
    }
    const { guilds, skipped } = guildsFromStateFiles(files);
    for (const file of skipped) {
      log('boot_skip_state_file', {
        file,
        reason: 'not a guild snowflake (pre-multi-guild state file or junk)',
      });
    }
    for (const guildId of guilds) {
      if (!configuredGuilds.has(guildId)) continue;
      const file = `${guildId}.json`;
      const store = createStateStore({ path: containedFile(STATE_DIR, file) });
      const stored = await store.read();
      if (stored.status === 'corrupt' || stored.status === 'error') {
        log('error', {
          event: 'state_store_read_failed',
          guild_id: guildId,
          status: stored.status,
          path: store.path,
          error: stored.error ?? null,
        });
        continue;
      }
      // No env fallback channel any more: `bootChannel`'s second argument was
      // CHANNEL_ID, and the only honest first-boot posture for a process that
      // serves N guilds is idle until someone joins.
      const channel = bootChannel(stored.state, null, log);
      if (!channel) {
        log('boot_idle', { guild_id: guildId, reason: stored.state?.desired === 'idle' ? 'desired_state_idle' : 'no_channel' });
        continue;
      }
      controller.core(guildId).lifecycle.join(channel).catch(() => {
        // Logged by the lifecycle. The connection stays idle and can be joined again.
      });
    }
    if (!guilds.length) log('boot_idle', { reason: 'no_persisted_guilds' });
  } else {
    log('boot_idle', { reason: 'healthy-but-idle', missing: 'DISCORD_BOT_TOKEN' });
  }

  async function shutdown(signal) {
    log('shutdown', { signal });
    await Promise.allSettled(controller.cores().map((c) => c.lifecycle.shutdown()));
    server.close(() => process.exit(0));
    // Don't hang on a half-open voice socket.
    setTimeout(() => process.exit(0), 3000).unref();
  }
  process.on('SIGINT', () => void shutdown('SIGINT'));
  process.on('SIGTERM', () => void shutdown('SIGTERM'));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  // Checked here, not at module scope: test/service.test.mjs imports this file,
  // and a module-level exit would take the whole test run down with it.
  if (!BRIDGE_TOKEN) {
    log('error', { event: 'refused_to_start', error: 'NORA_BRIDGE_TOKEN is not set' });
    process.exit(2);
  }
  await main();
}
