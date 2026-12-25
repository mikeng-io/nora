// The voice connections of this process, one for each configured server, and what the `voice` contract's
// operations do on them. A run names a connection, or the time without one: an operation is made for one run
// and does nothing on a later one, and no run comes back (docs/design/voice/README.md «The controller»).

import { createArbiter } from './arbiter.mjs';
import { isHttpError } from './errors.mjs';
import { createLifecycle } from './lifecycle.mjs';
import { createOutbox, realClock } from './outbox.mjs';

const MAX_SPEECH_BYTES = 8 * 1024 * 1024; // decoded: about 2.8 minutes of 24 kHz WAV
//: What an operation is told that is made for a run that has ended.
export const EARLIER_RUN = 'earlier_run';

const done = (said = {}) => ({ outcome: 'complete', ...said });
const refused = (reason) => ({ outcome: 'rejected', reason });

/**
 * ONE SERVER's whole audio stack: its connection, its player, its events. Nothing in here is shared
 * between servers. Every Discord, network and process touch is an injected seam, so a test needs no
 * token, no network and no ffmpeg.
 */
export function createCore({
  guildId,
  joinVoice,
  entersStateFn,
  stateStore,
  spawn,
  createMusicResource,
  createSpeechResource,
  fetchImpl,
  owner, // { url, credential } of the process the events go to
  clock = realClock,
  isMember = async () => true, // whether the bot is on the server at all, asked before a join
  log = () => {},
  arbiterOptions = {},
  outboxOptions = {},
}) {
  let lifecycle; // forward reference for the arbiter's generation check
  const outbox = createOutbox({ guildId, owner, fetchImpl, clock, log, ...outboxOptions });
  const emitEvent = (type, fields) => outbox.push(type, { generation: lifecycle.generation(), ...fields });
  const arbiter = createArbiter({
    spawn, createMusicResource, createSpeechResource, clock, emitEvent, log,
    // The connection itself: being moved begins a new run and ends no sound of music.
    getGeneration: () => lifecycle.session(),
    ...arbiterOptions,
  });
  lifecycle = createLifecycle({
    guildId, joinVoice, entersStateFn, stateStore, clock, emitEvent, log,
    onJoined: (session) => arbiter.attach(session.player),
    onMoved: (session, channelId) => {
      session.moved?.(channelId);
      arbiter.cutSpeech();
    },
    onTeardown: () => arbiter.detach(),
  });

  /** The connection as the contract tells it. */
  function connection() {
    const sound = arbiter.statusSnapshot();
    const voice = lifecycle.voice();
    return {
      id: guildId,
      run: lifecycle.run(),
      since: new Date(lifecycle.since()).toISOString(),
      state: voice === 'connected' || voice === 'connecting' ? voice : 'idle',
      room: lifecycle.channelId() === null ? null : { id: lifecycle.channelId(), name: null },
      sounding: sound.playback_id === null ? null : {
        playback: sound.playback_id,
        state: sound.player.status === 'idle' ? 'starting' : sound.player.status,
        position_seconds: sound.player.position_ms / 1000,
        // `playing` alone is no proof of sound: the player plays whether or not anything takes it.
        unheard: sound.autopaused,
        takers: sound.subscribers,
      },
      speaking: sound.speech_queue,
      events: outbox.count(),
    };
  }

  const effects = {
    join: async ({ room, run }) => {
      if (!await isMember()) return refused('not_on_that_server');
      if (run !== lifecycle.run()) return { outcome: 'uncertain', reason: EARLIER_RUN };
      await lifecycle.join(room);
      return done({ run: lifecycle.run() });
    },
    leave: async () => {
      await lifecycle.exit();
      return done();
    },
    say: ({ id, audio, media_type: mediaType }) => {
      const sound = Buffer.from(audio, 'base64');
      // Decoding skips what is no base64 instead of failing, so it is held against what was sent.
      if (!sound.length || sound.toString('base64') !== audio) return refused('broken_sound');
      if (sound.length > MAX_SPEECH_BYTES) return refused('too_large');
      return arbiter.enqueueSpeech({ audio: sound, mediaType, requestId: id }) ? done() : refused('speech_queue_full');
    },
    play: ({ id, address, seekable }) => done({
      playback: arbiter.playMusic({ streamUrl: address, requestId: id, resumable: seekable }),
    }),
    stop: () => {
      arbiter.stopMusic(); // nothing playing is stopped as well
      return done();
    },
    pause: () => answered(arbiter.pauseMusic()),
    resume: () => answered(arbiter.resumeMusic()),
    set_volume: ({ percent }) => {
      arbiter.setVolume(percent);
      return done();
    },
  };
  const answered = (r) => (r.status === 200 ? done() : refused(r.error));

  /** Do one operation, whose identity `records.mjs` has taken already. */
  async function effect(body) {
    if (body.run !== lifecycle.run()) return { outcome: 'uncertain', reason: EARLIER_RUN };
    if (body.kind !== 'join' && lifecycle.voice() !== 'connected') return refused('not_connected');
    try {
      return await effects[body.kind](body);
    } catch (err) {
      if (isHttpError(err)) return refused(err.error);
      throw err;
    }
  }

  return { lifecycle, arbiter, outbox, connection, effect };
}

/** All connections of the process. `guildIds` are the configured servers, the only ones there are. */
export function createController({ guildIds, makeCore, records, log = () => {} }) {
  const cores = new Map([...guildIds].map((guildId) => [guildId, makeCore(guildId)]));
  const outcomes = new Map(); // "kind outcome" -> how many

  return {
    connections: () => [...cores.values()].map((core) => core.connection()),
    core: (guildId) => cores.get(guildId),
    cores: () => [...cores.values()],
    recorded: (caller, id) => records.get(caller, id),
    async submit(caller, body) {
      const answer = await records.submit(caller, body, (asked) => {
        const core = cores.get(asked.subject);
        return core ? core.effect(asked) : refused('no_such_connection');
      });
      const key = `${body.kind} ${answer.outcome}`;
      outcomes.set(key, (outcomes.get(key) ?? 0) + 1);
      if (answer.outcome !== 'complete') {
        log('operation_not_done', { kind: body.kind, guild_id: body.subject, outcome: answer.outcome, reason: answer.item?.reason ?? null });
      }
      return answer;
    },
    outcomes: () => [...outcomes].map(([key, n]) => [...key.split(' '), n]),
  };
}
