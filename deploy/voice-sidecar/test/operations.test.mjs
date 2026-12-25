// What the `voice` operations do on a connection, and that each identity is done once within its run.
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { randomUUID } from 'node:crypto';

import { CHANNEL, GUILD, makeHarness, OTHER, playTrack, sound, until } from './helpers.mjs';

test('a server is told before anybody joins it, with a run a join is made for', async () => {
  const h = await makeHarness();
  const idle = await h.connection();
  assert.deepEqual({ ...idle, run: typeof idle.run }, {
    id: GUILD, run: 'string', since: new Date(h.clock.now()).toISOString(), state: 'idle', room: null, sounding: null, speaking: 0, events: 0,
  });
  const { res, run } = await h.join();
  assert.equal(res.outcome, 'complete');
  assert.notEqual(run, idle.run);
  const now = await h.connection();
  assert.deepEqual([now.state, now.run, now.room], ['connected', run, { id: CHANNEL, name: null }]);
  await h.close();
});

test('joining the room it is in is enough, joining another one is refused', async () => {
  const h = await makeHarness();
  const { run } = await h.join();
  assert.equal((await h.join()).run, run);
  const elsewhere = await h.send('join', { room: 'c2' });
  assert.deepEqual([elsewhere.outcome, elsewhere.said.reason], ['rejected', 'connected_elsewhere']);
  assert.deepEqual(h.joinCalls, [CHANNEL]);
  await h.close();
});

test('a join that fails leaves the server idle, on the same run, to be joined again', async () => {
  const options = { joinError: new Error('discord down') };
  const h = await makeHarness(options);
  const before = await h.connection();
  const failed = await h.send('join', { room: CHANNEL });
  assert.deepEqual([failed.outcome, failed.said.reason], ['rejected', 'join_failed']);
  assert.deepEqual(await h.connection(), before);
  options.joinError = null;
  assert.equal((await h.join()).res.outcome, 'complete');
  await h.close();
});

test('only a configured server the bot is on can be joined', async () => {
  const h = await makeHarness({ isMember: async () => false });
  const away = await h.send('join', { room: CHANNEL });
  assert.deepEqual([away.outcome, away.said.reason], ['rejected', 'not_on_that_server']);
  const unknown = await h.send('join', { subject: '200000000000000203', room: CHANNEL });
  assert.deepEqual([unknown.outcome, unknown.said.reason], ['rejected', 'no_such_connection']);
  assert.deepEqual(h.joinCalls, []);
  await h.close();
});

test('one identity is done once, however often and however closely together it is sent', async () => {
  const h = await makeHarness();
  await h.join();
  const { run } = await h.connection();
  const id = randomUUID();
  const both = await Promise.all([1, 2].map(() => h.send('say', { id, run, ...sound() })));
  const again = await h.send('say', { id, run, ...sound() });
  assert.deepEqual([...both, again].map((r) => r.said), Array(3).fill(both[0].said));
  assert.equal(both[0].outcome, 'complete');
  assert.equal(h.player.played.length, 1);
  assert.equal((await h.connection()).speaking, 1);

  const other = await h.send('say', { id, run, ...sound('something else') });
  assert.deepEqual([other.outcome, other.said.reason], ['rejected', 'operation_conflict']);
  const theirs = await h.send('say', { id, run, ...sound() }, OTHER.credential);
  assert.equal(theirs.outcome, 'complete', 'an identity is its caller\'s alone');
  assert.equal((await h.connection()).speaking, 2);
  await h.close();
});

test('a sound that was stopped stays stopped when its request is sent again', async () => {
  const h = await makeHarness();
  await h.join();
  const { res } = await playTrack(h);
  await h.send('stop');
  const again = await h.send('play', res.sent);
  assert.deepEqual(again.said, res.said);
  assert.equal((await h.connection()).sounding, null);
  assert.equal(h.procs.length, 1);
  await h.close();
});

test('nothing is done on an idle connection but joining it', async () => {
  const h = await makeHarness();
  for (const [kind, said] of [['leave'], ['say', sound()], ['play', { address: 'https://cdn.test/a' }], ['stop'],
    ['pause'], ['resume'], ['set_volume', { percent: 50 }]]) {
    const { outcome, said: { reason } } = await h.send(kind, said);
    assert.deepEqual([kind, outcome, reason], [kind, 'rejected', 'not_connected']);
  }
  await h.close();
});

test('pause and resume, and that neither is possible while she speaks or without a sound', async () => {
  const h = await makeHarness();
  await h.join();
  const reason = async (kind) => (await h.send(kind)).said.reason;
  assert.equal(await reason('pause'), 'nothing_playing');
  await playTrack(h);
  assert.equal(await reason('pause'), null);
  assert.equal((await h.connection()).sounding.state, 'paused');
  assert.equal(await reason('resume'), null);
  assert.equal((await h.connection()).sounding.state, 'playing');
  await h.send('say', sound());
  assert.equal(await reason('pause'), 'pause_during_speech');
  assert.equal((await h.connection()).sounding.state, 'suspended');
  await h.close();
});

test('the volume is the music\'s, and the line of replies has an end', async () => {
  const h = await makeHarness();
  await h.join();
  await playTrack(h);
  assert.equal((await h.send('set_volume', { percent: 150 })).outcome, 'complete');
  assert.equal(h.player.current.volume.value, 1.5);
  for (let i = 0; i < 5; i += 1) assert.equal((await h.send('say', sound(`reply ${i}`))).outcome, 'complete');
  const full = await h.send('say', sound('one too many'));
  assert.deepEqual([full.outcome, full.said.reason], ['rejected', 'speech_queue_full']);
  await h.close();
});

test('a reply is at most 8 MiB of sound, and has to be base64', async () => {
  const h = await makeHarness();
  await h.join();
  const most = 8 * 1024 * 1024;
  assert.equal((await h.send('say', sound(Buffer.alloc(most, 1)))).outcome, 'complete');
  assert.equal((await h.send('say', sound(Buffer.alloc(most + 1, 1)))).said.reason, 'too_large');
  assert.equal((await h.send('say', { audio: 'not base64!', media_type: 'audio/mpeg' })).said.reason, 'broken_sound');
  await h.close();
});

test('a live sound ends when she speaks over it, and one that can seek goes on', async () => {
  const h = await makeHarness();
  await h.join();
  await playTrack(h, { seekable: false });
  await h.send('say', sound());
  h.player.finish();
  assert.ok(await until(() => h.delivered.some((e) => e.event === 'track_finished')));
  assert.equal((await h.connection()).sounding, null);
  await playTrack(h, { seekable: true });
  await h.send('say', sound());
  h.player.finish();
  assert.ok(await until(() => h.procs.length === 3));
  assert.equal((await h.connection()).sounding.state, 'resuming');
  await h.close();
});

test('one that breaks on the way may have been done, so it is uncertain and not done again', async () => {
  const h = await makeHarness();
  await h.join();
  h.player.play = () => { throw new TypeError('the library broke'); };
  h.core.arbiter.stopMusic = () => { h.stopped = (h.stopped ?? 0) + 1; throw new Error('after the effect'); };
  const broken = await h.send('stop');
  assert.deepEqual([broken.status, broken.outcome, broken.said], [503, 'uncertain', null]);
  assert.equal((await h.send('stop', broken.sent)).outcome, 'uncertain');
  assert.equal(h.stopped, 1);
  const read = await h.ask('GET', `/v1/voice/operations/${broken.sent.id}`);
  assert.deepEqual([read.status, read.body.payload.outcome], [200, 'uncertain']);
  await h.close();
});

test('a full record refuses what is new and forgets nothing that could be sent again', async () => {
  const h = await makeHarness({ recordsOptions: { most: 2, keepMs: 60_000 } });
  await h.join();
  const said = await h.send('say', sound());
  const refused = await h.send('say', sound('new'));
  assert.deepEqual([refused.status, refused.outcome], [503, 'unavailable']);
  assert.deepEqual((await h.send('say', said.sent)).said, said.said);
  assert.equal((await h.connection()).speaking, 1);
  h.clock.advance(60_001);
  assert.equal((await h.send('say', refused.sent)).outcome, 'complete');
  await h.close();
});
