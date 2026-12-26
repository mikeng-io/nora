// Join-seam pump ownership tests (2026-09-16 audit N-5/CN-2): the pump's
// TCP socket must never leak — a failed join closes the pump it created,
// and a successful replacement closes the superseded pump only AFTER the
// new connection is fully up.

import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { EventEmitter } from 'node:events';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { GUILD, makeHarness, OPERATOR, OWNER } from './helpers.mjs';

import { callersFromEnv, createJoinVoice, healthOf, loadConfiguredGuilds, metricsOf, notReady } from '../src/service.mjs';

function makeSeams() {
  const pumps = [];
  const joined = [];
  // [level, fields], kept apart: the level makes a line an error, and `fields.event` names it.
  const logs = [];
  const seams = { joinError: null, playerError: null, pumps, joined, logs };
  seams.seam = createJoinVoice({
    joinImpl: async () => {
      if (seams.joinError) throw seams.joinError;
      const j = {
        // Truthy: a real PlayerSubscription. () => {} would make every join
        // here look like the subscribe_failed case to the new instrument.
        connection: { subscribe: () => ({}) },
        bus: new EventEmitter(),
        leaveCount: 0,
        leave: async () => {
          j.leaveCount += 1;
        },
      };
      joined.push(j);
      return j;
    },
    createPumpImpl: (room) => {
      const pump = () => (pump.frames += 1);
      pump.room = room;
      pump.frames = 0;
      pump.closeCount = 0;
      pump.close = () => {
        pump.closeCount += 1;
      };
      pumps.push(pump);
      return pump;
    },
    createPlayerImpl: () => {
      if (seams.playerError) throw seams.playerError;
      return new EventEmitter();
    },
    log: (level, fields) => logs.push([level, fields]),
  });
  return seams;
}

test('a failed join closes the pump it created and leaves the previous pump alone', async () => {
  const s = makeSeams();
  await s.seam.joinVoice('c1');
  const working = s.seam.currentPump();
  assert.equal(working, s.pumps[0]);
  // The success half of the subscribe instrument: its absence is what tells
  // an operator the call never even ran, so it needs its own coverage, not
  // just an assertion that the failure log stays silent on the happy path.
  assert.ok(
    s.logs.some(([level, fields]) => level === 'subscribe' && fields.ok === true && fields.channel_id === 'c1'),
  );

  s.joinError = new Error('discord down');
  await assert.rejects(s.seam.joinVoice('c1'), /discord down/);
  assert.equal(s.pumps[1].closeCount, 1); // the failed attempt's own pump
  assert.equal(working.closeCount, 0); // the working pump survives the failure
  assert.equal(s.seam.currentPump(), working); // still pointing at the live one
});

test('a successful replacement closes the superseded pump exactly once', async () => {
  const s = makeSeams();
  await s.seam.joinVoice('c1');
  assert.equal(s.pumps[0].closeCount, 0); // never closed while in use

  await s.seam.joinVoice('c1');
  assert.equal(s.pumps[0].closeCount, 1); // superseded pump closed
  assert.equal(s.pumps[1].closeCount, 0); // replacement is live
  assert.equal(s.seam.currentPump(), s.pumps[1]);
});

test('a failure after the discord join closes the pump AND tears down the half-built session', async () => {
  const s = makeSeams();
  s.playerError = new Error('player exploded');
  await assert.rejects(s.seam.joinVoice('c1'), /player exploded/);
  assert.equal(s.pumps[0].closeCount, 1); // pump closed
  assert.equal(s.joined[0].leaveCount, 1); // connection + client destroyed via leave()
  assert.equal(s.seam.currentPump(), null);
});

// Measured 2026-09-20: a subscribe() that doesn't take hold (with
// NoSubscriberBehavior.Pause) leaves ffmpeg decoding, the stall watch happy,
// and nothing reaching Discord — no error anywhere. `subscribe()` returning
// falsy is the one seam-visible signal of that failure; it must not be
// silently discarded the way the join itself still succeeds.
test('a subscribe() that returns falsy is logged as subscribe_failed, not swallowed', async () => {
  const logs = [];
  const seam = createJoinVoice({
    joinImpl: async () => ({
      connection: { subscribe: () => undefined },
      bus: new EventEmitter(),
      leave: async () => {},
    }),
    createPumpImpl: () => {
      const pump = () => {};
      pump.close = () => {};
      return pump;
    },
    createPlayerImpl: () => new EventEmitter(),
    log: (level, fields) => logs.push([level, fields]),
  });
  await seam.joinVoice('c1');
  // Both halves: the rendered name (what a reader filters logs by) AND the
  // positional level (what routes it to stderr, per service.mjs's log()).
  // Asserting only the rendered name let a mutant that renamed the level to
  // 'subscribe_failed' directly (silently dropping the 'error' routing)
  // pass; asserting only the level would miss a mutant that mislabeled the
  // rendered event.
  assert.ok(
    logs.some(([level, fields]) => level === 'error' && fields.event === 'subscribe_failed' && fields.channel_id === 'c1'),
  );
  assert.ok(!logs.some(([level]) => level === 'subscribe')); // success log did not also fire
});


test('moved, what she hears goes to the wake gate as heard in the new room', async () => {
  const s = makeSeams();
  const session = await s.seam.joinVoice('c1');
  session.moved('c2');
  session.bus.emit('pcm', 'somebody', Buffer.alloc(4));
  assert.deepEqual(s.pumps.map((p) => [p.room, p.frames, p.closeCount]), [['c1', 0, 1], ['c2', 1, 0]]);
  assert.deepEqual([session.pump, s.seam.currentPump()], [s.pumps[1], s.pumps[1]]);
});

test('it is ready only with every setting it needs, and with nothing to do it needs none', () => {
  const whole = { guilds: 1, callers: [{ name: 'nora', service: true }], owner: { credential: 'c' }, token: 't' };
  assert.equal(notReady(whole), null);
  assert.equal(notReady({ guilds: 0, callers: [], owner: { credential: '' }, token: '' }), null);
  for (const callers of [[], [{ name: 'operator', service: false }]]) {
    assert.match(notReady({ ...whole, callers }), /VOICE_CONTROLLER_RECOGNISER/);
  }
  assert.match(notReady({ ...whole, owner: { credential: '' } }), /VOICE_OWNER_CREDENTIAL/);
  assert.match(notReady({ ...whole, token: '' }), /DISCORD_BOT_TOKEN/);
});

test('the callers are the owner and the operator, each only when it is recognised', () => {
  assert.deepEqual(callersFromEnv({}), []);
  const both = callersFromEnv({ VOICE_CONTROLLER_RECOGNISER: OWNER.recogniser, VOICE_CONTROLLER_OPERATOR_RECOGNISER: OPERATOR.recogniser });
  assert.deepEqual(both.map(({ name, service }) => [name, service]), [['nora', true], ['operator', false]]);
});

test('health and metrics tell of the process and name no server and nobody', async () => {
  const h = await makeHarness();
  await h.join();
  const pump = Object.assign(() => {}, { away: () => true, stats: () => ({ backlog_dropped: 2, no_listener_dropped: 3 }) });
  const parts = healthOf({ cores: h.controller.cores(), token: 't', pumps: [pump] });
  assert.deepEqual(parts.map(({ id, state, reason }) => [id, state, reason]), [
    ['discord', 'ok', null], ['kept-state', 'ok', null], ['events', 'ok', null], ['playback', 'ok', null],
    ['wake-gate', 'degraded', 'not_reached'],
  ]);
  assert.equal(healthOf({ cores: [], token: '', pumps: [] })[0].state, 'unavailable');
  const text = metricsOf({ controller: h.controller, pumps: [pump], frames: () => 7 });
  assert.match(text, /nora_voice_connections\{state="connected"\} 1/);
  assert.match(text, /nora_voice_operations_total\{kind="join",outcome="complete"\} 1/);
  assert.match(text, /nora_voice_frames_heard_total 7/);
  assert.ok(!text.includes(GUILD));
});


test('guild configuration reads the existing TOML sidecars list and fails closed', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'voice-config-'));
  const file = path.join(dir, 'config.toml');
  try {
    writeFileSync(file, `[speech.tts]\nsidecars = [{ guild = "${GUILD}", endpoint = "http://voice-sidecar:4600" }]\n`);
    assert.deepEqual([...loadConfiguredGuilds(file)], [GUILD]);
    writeFileSync(file, '[speech.tts]\nsidecars = []\n');
    assert.equal(loadConfiguredGuilds(file).size, 0);
    for (const invalid of ['broken = [', '[speech.tts]\nsidecars = [{guild = "invalid"}]']) {
      writeFileSync(file, invalid);
      assert.throws(() => loadConfiguredGuilds(file), { message: 'Cannot load configured voice guilds; refusing to start' });
    }
    assert.throws(() => loadConfiguredGuilds(path.join(dir, 'absent.toml')),
      { message: 'Cannot load configured voice guilds; refusing to start' });
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
