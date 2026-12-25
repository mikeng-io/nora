// Shared fakes for the audio-controller tests. Every Discord/network/process
// touch in src/ is behind an injected seam; these fakes drive those seams
// synchronously so no test needs a token, a network, or a real ffmpeg.

import { createHash, randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after } from 'node:test';

import { createCallers } from '../src/auth.mjs';
import { createController, createCore } from '../src/controller.mjs';
import { createDoor } from '../src/door.mjs';
import { createRecords } from '../src/records.mjs';
import { createStateStore } from '../src/state_store.mjs';

export const GUILD = '111111111111111111';
/** A credential in the form `nora auth service` issues, and what recognises it. */
export function issue(seed) {
  const credential = `nora_service_${createHash('sha256').update(seed).digest('base64url')}`;
  return { credential, recogniser: `sha256:${createHash('sha256').update(credential).digest('hex')}` };
}
export const OWNER = issue('the process that owns the connections');
export const OTHER = issue('another one that may do the same');
export const NARROW = issue('one that may read the connections and do nothing');
export const OPERATOR = issue('the operator');
export const CALLERS = [
  { name: 'nora', recogniser: OWNER.recogniser, kinds: null, collections: null, service: true },
  { name: 'other', recogniser: OTHER.recogniser, kinds: null, collections: null, service: true },
  { name: 'narrow', recogniser: NARROW.recogniser, kinds: new Set(), collections: new Set(['voice.connections']), service: true },
  { name: 'operator', recogniser: OPERATOR.recogniser, kinds: null, collections: null, service: false },
];
// How the owner of the connections answers an event it applied.
export const TAKEN = { status: 200, json: async () => ({ outcome: 'complete' }) };
export const answers = (outcome, status = 503) => ({ status, json: async () => ({ outcome }) });
export const CHANNEL = 'c1';

export function createFakeClock(start = 1_000_000) {
  let now = start;
  let nextId = 1;
  const timers = new Map();
  return {
    now: () => now,
    setTimeout: (fn, ms) => {
      const id = nextId++;
      timers.set(id, { fn, at: now + ms });
      return id;
    },
    clearTimeout: (id) => {
      timers.delete(id);
    },
    advance: (ms) => {
      const target = now + ms;
      for (;;) {
        let best = null;
        for (const [id, t] of timers) {
          if (t.at <= target && (!best || t.at < best.t.at)) best = { id, t };
        }
        if (!best) break;
        timers.delete(best.id);
        now = best.t.at;
        best.t.fn();
      }
      now = target;
    },
    pending: () => timers.size,
  };
}

// AudioPlayer stand-in: play/pause/unpause/stop + manual finish() for the
// natural end of the current resource. Emits 'playing' on a microtask like
// the real player transitioning states. pause()/unpause() model the real
// AudioPlayer's transition rules (pause only from playing, unpause only
// from paused, both returning whether they acted) and never discard the
// current resource — a paused player keeps its buffered audio (2026-09-16
// audit CN-5).
export function createFakePlayer() {
  const player = new EventEmitter();
  player.state = { status: 'idle' };
  player.played = [];
  player.stopped = 0;
  player.paused = 0;
  player.unpaused = 0;
  player.play = (resource) => {
    player.played.push(resource);
    player.current = resource;
    player.state = { status: 'playing', resource };
    queueMicrotask(() => player.emit('playing'));
    return true;
  };
  player.pause = () => {
    player.paused += 1;
    if (player.state.status !== 'playing') return false;
    player.state = { status: 'paused', resource: player.current };
    return true;
  };
  player.unpause = () => {
    player.unpaused += 1;
    if (player.state.status !== 'paused') return false;
    player.state = { status: 'playing', resource: player.current };
    return true;
  };
  player.stop = () => {
    player.stopped += 1;
    if (player.state.status !== 'idle') {
      player.state = { status: 'idle' };
      player.emit('idle');
    }
    return true;
  };
  // Natural EOF of the current resource.
  player.finish = () => {
    player.state = { status: 'idle' };
    player.emit('idle');
  };
  return player;
}

// ffmpeg child-process stand-in. Like a real child, a killed process dies
// and emits 'close' (on a microtask, so synchronous assertions on signals
// still run first); 'close' is emitted at most once.
//
// The stdout fake models the Readable surface the arbiter actually drives
// (2026-09-16 audit FG-3): a REAL child stdout has a 'readable' listener
// registered by the arbiter, which pins flowing=false so the first arrival
// announces 'readable' (consuming nothing) BEFORE any 'data' event fires;
// unshift() pushes consumed bytes back to the front, and they replay ahead
// of the next data.
export function createFakeProc() {
  const proc = new EventEmitter();
  const stdout = new EventEmitter();
  const held = []; // bytes pushed back via unshift, replayed before new data
  let announced = false;
  stdout.unshift = (chunk) => {
    held.unshift(chunk);
  };
  proc.stdout = stdout;
  proc.signals = [];
  proc.exitCode = null;
  let closed = false;
  const emitClose = (code, signal) => {
    if (closed) return;
    closed = true;
    proc.emit('close', code, signal);
  };
  proc.kill = (signal) => {
    proc.signals.push(signal);
    queueMicrotask(() => emitClose(null, signal));
    return true;
  };
  proc.data = (chunk = Buffer.from('pcm')) => {
    if (!announced) {
      announced = true;
      stdout.emit('readable'); // the first arrival is announced, not consumed
    }
    for (const c of held.splice(0)) stdout.emit('data', c);
    if (chunk != null) stdout.emit('data', chunk);
  };
  proc.close = (code, signal = null) => emitClose(code, signal);
  proc.fail = (err) => proc.emit('error', err);
  return proc;
}

export function createFakeResource(stream) {
  return {
    stream,
    playbackDuration: 0,
    volume: {
      value: 1,
      setVolume(v) {
        this.value = v;
      },
    },
  };
}

export const tick = () => new Promise((resolve) => setImmediate(resolve));

// Poll a condition across ticks (loopback HTTP + real fs need more than one).
export async function until(cond, seconds = 5) {
  for (const last = performance.now() + 1000 * seconds; performance.now() < last; await tick()) {
    if (cond()) return true;
  }
  return cond();
}

// Full harness: createCore wired with fakes, served on a loopback ephemeral
// port. Tests drive it over real HTTP plus the fake seams.
export async function makeHarness(options = {}) {
  const clock = options.clock ?? createFakeClock();
  const dir = mkdtempSync(path.join(tmpdir(), 'voc-test-'));
  const statePath = options.statePath ?? path.join(dir, 'desired_state.json');

  const procs = [];
  const spawn = (args) => {
    const p = createFakeProc();
    p.args = args;
    procs.push(p);
    return p;
  };

  const delivered = []; // events the outbox successfully POSTed
  const eventAttempts = []; // every delivery attempt body
  let fetchBehavior = options.fetchBehavior ?? (async () => TAKEN);
  const fetchImpl = async (url, opts) => {
    const body = JSON.parse(opts.body);
    eventAttempts.push(body);
    const res = await fetchBehavior(url, opts);
    if (res?.status === 200) delivered.push(body);
    return res;
  };

  const player = createFakePlayer();
  const connection = new EventEmitter();
  const client = new EventEmitter();
  client.channels = { cache: new Map() };
  const bus = new EventEmitter();
  let leaveCount = 0;
  let pumpCloseCount = 0;
  const pump = () => {};
  pump.close = () => {
    pumpCloseCount += 1;
  };
  pump.stats = () => ({ backlog_dropped: 0, no_listener_dropped: 0 });

  const joinCalls = [];
  const movedTo = [];
  const joinVoice = async (channelId) => {
    joinCalls.push(channelId);
    if (options.joinGate) await options.joinGate();
    if (options.joinError) throw options.joinError;
    return {
      connection,
      client,
      player,
      bus,
      pump,
      moved: (to) => movedTo.push(to),
      leave: async () => {
        leaveCount += 1;
        if (options.leaveGate) await options.leaveGate();
      },
    };
  };
  const entersStateCalls = [];
  const entersStateFn = async (conn, status, ms) => {
    entersStateCalls.push({ status, ms });
    if (options.recoveryFails) throw new Error('recovery failed');
  };

  const makeCore = (guildId) => createCore({
    guildId,
    joinVoice,
    entersStateFn,
    stateStore: options.stateStore ?? createStateStore({ path: statePath }),
    spawn,
    createMusicResource: (stream) => createFakeResource(stream),
    createSpeechResource: (audio, mediaType) => ({ audio, mediaType, playbackDuration: 0 }),
    fetchImpl,
    owner: { url: 'http://owner.test', credential: 'what the owner knows it by' },
    isMember: options.isMember,
    clock,
    log: () => {},
    arbiterOptions: options.arbiterOptions ?? {},
    outboxOptions: options.outboxOptions ?? {},
  });

  const records = createRecords({ clock, ...options.recordsOptions });
  const controller = createController({ guildIds: [GUILD], makeCore, records });
  const core = controller.core(GUILD);
  const server = createDoor({
    identify: createCallers(CALLERS),
    connections: controller.connections,
    submit: controller.submit,
    recorded: controller.recorded,
    health: () => [{ id: 'discord', state: 'ok', reason: null }],
    ready: () => null,
    metrics: () => '',
    ...options.doorOptions,
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const close = () => new Promise((resolve) => {
    server.close(resolve);
    // Failed tests may leave an active HTTP request open.
    server.closeAllConnections();
  });
  // Runs even when an assertion throws before a test's explicit close().
  after(close);
  const base = `http://127.0.0.1:${server.address().port}`;
  const ask = async (method, p, { credential = OWNER.credential, body, raw } = {}) => {
    const res = await fetch(base + p, {
      method,
      headers: { ...(credential ? { authorization: `Bearer ${credential}` } : {}), 'content-type': 'application/json' },
      body: raw ?? (body === undefined ? undefined : JSON.stringify(body)),
    });
    const text = await res.text();
    return { status: res.status, body: text ? JSON.parse(text) : null };
  };
  /** The server's connection as the contract tells it. */
  const told = async () => (await ask('GET', '/v1/voice/connections')).body.payload.items[0];
  /** Send one operation; without a `run`, for the one there is now. */
  const send = async (kind, said = {}, credential) => {
    const body = { id: randomUUID(), kind, subject: GUILD, run: said.run ?? (await told()).run, ...said };
    const res = await ask('POST', '/v1/voice/operations', { body, credential });
    return { ...res, sent: body, outcome: res.body.outcome, said: res.body.payload };
  };

  // Join the default channel and return the run it began.
  const join = async (channelId = CHANNEL) => {
    const res = await send('join', { room: channelId });
    return { res, run: res.said?.run };
  };

  return {
    clock,
    controller,
    core,
    server,
    port: server.address().port,
    player,
    voice: connection,
    client,
    bus,
    procs,
    delivered,
    eventAttempts,
    ask,
    send,
    connection: told,
    join,
    joinCalls,
    movedTo,
    entersStateCalls,
    statePath,
    setFetchBehavior: (fn) => {
      fetchBehavior = fn;
    },
    leaves: () => leaveCount,
    pumpCloses: () => pumpCloseCount,
    close,
  };
}

// Play a sound all the way to PLAYING: the operation, then the first ffmpeg bytes.
export async function playTrack(h, { address = 'https://cdn.test/a', ...said } = {}) {
  const res = await h.send('play', { address, ...said });
  const proc = h.procs[h.procs.length - 1];
  proc.data();
  await tick();
  return { res, proc, playback: res.said.playback };
}

/** Bytes as `say` sends them. */
export const sound = (bytes = 'tts') => ({ audio: Buffer.from(bytes).toString('base64'), media_type: 'audio/mpeg' });
