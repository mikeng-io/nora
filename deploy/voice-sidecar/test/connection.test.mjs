// One server's connection over HTTP: how it ends, and that an ended run can do nothing any more.
import { test } from 'node:test';
import { strict as assert } from 'node:assert';

import { CHANNEL, GUILD, makeHarness, playTrack, sound, tick, until } from './helpers.mjs';

test('voice-death: destroyed connection tears down to idle and pushes the event', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  h.voice.emit('stateChange', { status: 'ready' }, { status: 'destroyed' });
  assert.ok(await until(() => h.core.lifecycle.voice() === 'idle'));

  const status = await h.connection();
  assert.equal(status.state, 'idle');
  assert.notEqual(status.run, run, 'the time without a connection is a run of its own');
  await until(() => h.leaves() > 0); // teardown persists idle BEFORE leave()
  assert.equal(h.leaves(), 1);

  const deaths = h.delivered.filter((e) => e.event === 'connection_lost');
  assert.equal(deaths.length, 1);
  assert.equal(deaths[0].generation, run);
  assert.equal(deaths[0].subject, GUILD);

  assert.equal((await h.send('leave', { run })).outcome, 'uncertain');
  await h.close();
});

test('voice-death after a failed disconnect recovery window', async () => {
  const h = await makeHarness({ recoveryFails: true });
  await h.join();
  h.voice.emit('stateChange', { status: 'ready' }, { status: 'disconnected' });
  await tick();
  await tick();
  assert.deepEqual(h.entersStateCalls.map((c) => c.status), ['ready']);
  const status = await h.connection();
  assert.equal(status.state, 'idle');
  assert.equal(h.delivered.filter((e) => e.event === 'connection_lost').length, 1);
  await h.close();
});

test('moved to another voice room her run ends, and moves of others or within her room do not end it', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  h.client.user = { id: 'nora' };
  h.client.emit('voiceStateUpdate', {}, { id: 'somebody', channelId: 'another' });
  h.client.emit('voiceStateUpdate', {}, { id: 'nora', channelId: CHANNEL });
  await tick();
  assert.equal((await h.connection()).run, run);

  h.client.emit('voiceStateUpdate', { id: 'nora', channelId: CHANNEL }, { id: 'nora', channelId: 'another' });
  assert.ok(await until(() => h.leaves() > 0));

  const now = await h.connection();
  assert.deepEqual([now.state, now.room], ['idle', null]);
  assert.deepEqual(h.delivered.filter((e) => e.event === 'connection_lost').map((e) => e.generation), [run]);
  assert.equal((await h.send('say', { run, media_type: 'audio/mpeg', audio: 'bXAz' })).outcome, 'uncertain');
  await h.close();
});

// docs/design/voice/README.md «Connection lifecycle» (2026-09-16, Miles): the last human leaving no longer fires
// channel-emptied immediately — it arms a 1-minute grace timer, and the
// event (plus the controller's own teardown) only happens if nobody returns
// before the timer fires. h.clock is the fake clock threaded into
// createLifecycle; advance() synchronously fires due timers.
test('channel-emptied fires 60s after the human count drops to zero', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  const channel = { members: new Map() };
  h.client.channels.cache.set(CHANNEL, channel);

  channel.members.set('bot', { user: { bot: true } });
  channel.members.set('human', { user: { bot: false } });
  h.client.emit('voiceStateUpdate');
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);

  channel.members.delete('human');
  h.client.emit('voiceStateUpdate');
  await tick();
  await tick();
  // The drop to zero only ARMS the grace timer — music keeps playing and
  // nothing is emitted yet.
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);
  const midway = await h.connection();
  assert.equal(midway.state, 'connected');

  h.clock.advance(60_000);
  await until(() => h.delivered.some((e) => e.event === 'room_emptied'));
  const emptied = h.delivered.filter((e) => e.event === 'room_emptied');
  assert.equal(emptied.length, 1);
  assert.equal(emptied[0].generation, run);
  assert.equal(emptied[0].room, CHANNEL);
  // The timer firing tears the connection down itself (docs/design/voice/README.md «Connection lifecycle»: "the
  // controller tears the connection down AND writes desired=idle").
  assert.ok(await until(() => h.core.lifecycle.voice() === 'idle'));
  assert.ok(await until(() => h.leaves() > 0));
  const after = await h.connection();
  assert.equal(after.state, 'idle');
  await h.close();
});

test('channel-emptied fires 60s after the FIRST update after join is the last human leaving', async () => {
  // 2026-09-16 audit CN-3: membership is seeded from the joined channel, so
  // a human present at join whose departure is the first voice-state update
  // is still a >0 -> 0 transition (previously unknown -> 0 fired nothing).
  const h = await makeHarness();
  const channel = { members: new Map() };
  channel.members.set('bot', { user: { bot: true } });
  channel.members.set('human', { user: { bot: false } });
  h.client.channels.cache.set(CHANNEL, channel); // populated BEFORE the join

  const { run } = await h.join();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0); // seeding fires nothing

  channel.members.delete('human'); // the first observed update IS the departure
  h.client.emit('voiceStateUpdate');
  await tick();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0); // armed, not fired

  h.clock.advance(60_000);
  await until(() => h.delivered.some((e) => e.event === 'room_emptied'));
  const emptied = h.delivered.filter((e) => e.event === 'room_emptied');
  assert.equal(emptied.length, 1);
  assert.equal(emptied[0].generation, run);
  assert.equal(emptied[0].room, CHANNEL);
  await h.close();
});

test('channel-emptied arms on join into an already-empty channel and fires after 60s', async () => {
  // docs/design/voice/README.md «Connection lifecycle»: "if Nora is alone in the channel from the start... the timer
  // arms on join and applies the same policy" — this used to be the ONE
  // case that never fired at all (old comment: "the bot sitting alone since
  // join is not a drop"). That is now wrong; it arms just like any other
  // >0 -> 0 transition, just at join time instead of via voiceStateUpdate.
  const h = await makeHarness();
  const channel = { members: new Map() };
  channel.members.set('bot', { user: { bot: true } }); // the bot alone
  h.client.channels.cache.set(CHANNEL, channel);

  const { run } = await h.join();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0); // armed, not fired

  h.clock.advance(59_000); // still inside the grace period
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);

  h.clock.advance(1_000); // crosses the 60s mark
  await until(() => h.delivered.some((e) => e.event === 'room_emptied'));
  const emptied = h.delivered.filter((e) => e.event === 'room_emptied');
  assert.equal(emptied.length, 1);
  assert.equal(emptied[0].generation, run);
  assert.equal(emptied[0].room, CHANNEL);
  // Delivery precedes teardown's real fs write; fake time/ticks do not finish it.
  assert.ok(await until(() => h.core.lifecycle.voice() === 'idle'));
  assert.ok(await until(() => h.leaves() > 0));
  await h.close();
});

test('a human returning before the empty-channel timer fires cancels it', async () => {
  const h = await makeHarness();
  const channel = { members: new Map() };
  h.client.channels.cache.set(CHANNEL, channel);
  channel.members.set('bot', { user: { bot: true } });
  channel.members.set('human', { user: { bot: false } });

  await h.join();
  h.client.emit('voiceStateUpdate'); // seed observation only, no transition
  await tick();

  channel.members.delete('human'); // >0 -> 0: arms the 60s grace timer
  h.client.emit('voiceStateUpdate');
  await tick();

  h.clock.advance(30_000); // partway through the grace period
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);

  channel.members.set('human', { user: { bot: false } }); // a human returns: cancels the timer
  h.client.emit('voiceStateUpdate');
  await tick();

  h.clock.advance(30_001); // past the ORIGINAL 60s mark
  await tick();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);
  const status = await h.connection();
  assert.equal(status.state, 'connected');
  assert.equal(h.leaves(), 0);
  await h.close();
});

test('a manual Discord-UI disconnect during the empty-channel grace period cancels the pending timer', async () => {
  // Operator addendum (2026-09-16, mandatory): a manual disconnect already
  // fires stateChange -> destroyed -> handleDeath (existing, correct path,
  // not retested here beyond confirming it still fires). What's new is
  // making sure it also cancels a pending docs/design/voice/README.md «Connection lifecycle» timer so that timer doesn't
  // later fire into an already-idle connection with a second event/leave.
  const h = await makeHarness();
  const channel = { members: new Map() };
  channel.members.set('bot', { user: { bot: true } });
  channel.members.set('human', { user: { bot: false } });
  h.client.channels.cache.set(CHANNEL, channel);

  const { run } = await h.join();
  await tick();

  channel.members.delete('human'); // arms the 60s grace timer
  h.client.emit('voiceStateUpdate');
  await tick();

  // Manual disconnect via Discord UI, well before the 60s mark.
  h.voice.emit('stateChange', { status: 'ready' }, { status: 'destroyed' });
  // The death event is emitted before the asynchronous teardown completes.
  assert.ok(await until(() => h.core.lifecycle.voice() === 'idle'));

  const status = await h.connection();
  assert.equal(status.state, 'idle');
  assert.ok(await until(() => h.leaves() > 0));
  assert.equal(h.leaves(), 1);

  const deaths = h.delivered.filter((e) => e.event === 'connection_lost');
  assert.equal(deaths.length, 1);
  assert.equal(deaths[0].generation, run);

  // Advance past when the original grace timer would have fired: no second
  // teardown, no channel-emptied, no extra leave() — the timer was
  // cancelled by handleDeath's teardown('death'), not left to fire later.
  h.clock.advance(60_000);
  await tick();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'room_emptied').length, 0);
  assert.equal(h.delivered.filter((e) => e.event === 'connection_lost').length, 1);
  assert.equal(h.leaves(), 1);
  await h.close();
});

test('two joins waiting on one exit produce exactly ONE subsequent joinVoice', async () => {
  let releaseLeave;
  const leaveGate = new Promise((resolve) => {
    releaseLeave = resolve;
  });
  const h = await makeHarness({ leaveGate: () => leaveGate });
  const { run } = await h.join();
  assert.equal(h.joinCalls.length, 1);

  const exitP = h.send('leave', { run });
  assert.equal(await until(() => h.leaves() === 1), true); // teardown parked inside leave()
  const j1 = h.core.lifecycle.join(CHANNEL);
  const j2 = h.core.lifecycle.join(CHANNEL);
  assert.equal(await until(() => h.core.lifecycle.voice() === 'destroying'), true);
  await tick();
  await tick();
  releaseLeave();

  const [exitRes, r1, r2] = await Promise.all([exitP, j1, j2]);
  assert.equal(exitRes.outcome, 'complete');
  assert.equal(h.joinCalls.length, 2); // exactly one re-join, not two
  assert.equal(r1.generation, r2.generation);
  assert.notEqual(r1.generation, run);
  await h.close();
});

test('an intentional exit emits NO voice-death and invalidates the generation at teardown start', async () => {
  let releaseLeave;
  const leaveGate = new Promise((resolve) => {
    releaseLeave = resolve;
  });
  const h = await makeHarness({ leaveGate: () => leaveGate });
  const { run } = await h.join();

  const exitP = h.send('leave', { run });
  assert.equal(await until(() => h.leaves() === 1), true); // teardown parked inside leave(); the run has ended already
  const late = await h.send('play', { run, address: 'https://cdn.test/x' });
  assert.equal(late.outcome, 'uncertain');
  assert.equal(h.procs.length, 0);

  // The deliberate destroy provokes the connection's own 'destroyed'
  // notification — it must read as stale, not as a voice-death.
  h.voice.emit('stateChange', { status: 'ready' }, { status: 'destroyed' });
  releaseLeave();
  await exitP;
  await tick();
  await tick();
  assert.equal(h.delivered.filter((e) => e.event === 'connection_lost').length, 0);
  await h.close();
});

test('playing replaces: the sound before it reports no end, and the new one has a playback of its own', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  const a = await playTrack(h);
  const b = await h.send('play', { address: 'https://cdn.test/b' });
  assert.equal(b.outcome, 'complete');
  assert.notEqual(b.said.playback, a.playback);
  assert.deepEqual(a.proc.signals, ['SIGTERM']);

  await tick(); // the replacement spawn waits for the old process to reap
  h.procs[1].data();
  await tick();
  h.player.current.playbackDuration = 5_000;
  h.player.finish();
  await tick();
  await tick();

  assert.deepEqual(h.delivered.map(({ id, ...e }) => e), [
    { kind: 'playback_event', subject: GUILD, event: 'track_finished', generation: run, number: 1, playback: b.said.playback },
  ]);
  await h.close();
});

test('stopping stays connected: the connection and the wake pump survive, and nothing playing is stopped too', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  await playTrack(h);

  assert.equal((await h.send('stop')).outcome, 'complete');
  const now = await h.connection();
  assert.deepEqual([now.state, now.run, now.sounding], ['connected', run, null]);
  assert.deepEqual([h.leaves(), h.pumpCloses()], [0, 0]);
  assert.equal((await h.send('stop')).outcome, 'complete');
  await h.close();
});

test('leaving ends everything: music, speech, pump, connection and the run', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  const a = await playTrack(h);
  await h.send('say', sound());

  assert.equal((await h.send('leave')).outcome, 'complete');
  assert.equal((await h.connection()).state, 'idle');
  assert.deepEqual([h.leaves(), h.pumpCloses()], [1, 1]);
  assert.deepEqual(a.proc.signals, ['SIGTERM']);

  assert.equal((await h.send('play', { run, address: 'https://cdn.test/c' })).outcome, 'uncertain');
  assert.equal(h.procs.length, 1);
  await h.close();
});
