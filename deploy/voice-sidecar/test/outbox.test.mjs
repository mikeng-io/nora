// Outbox tests (docs/design/voice/README.md «Connection lifecycle»): bounded at 256 with oldest-drop counting, backoff
// retry that delivers after the receiver comes back, an identity for each event that no repeat
// changes, and a number that counts up.

import { test } from 'node:test';
import { strict as assert } from 'node:assert';

import { createOutbox } from '../src/outbox.mjs';
import { answers, createFakeClock, GUILD, TAKEN, tick } from './helpers.mjs';

const OWNER = { url: 'http://owner.test', credential: 'test-credential' };
const AWAY = answers('unavailable');

function makeOutbox({ fetchBehavior, clock = createFakeClock(), ...options } = {}) {
  const attempts = [];
  const delivered = [];
  const outbox = createOutbox({
    guildId: GUILD,
    owner: OWNER,
    fetchImpl: async (url, opts) => {
      const body = JSON.parse(opts.body);
      attempts.push(body);
      const res = await fetchBehavior(url, opts);
      if (res?.status === 200) delivered.push(body);
      return res;
    },
    clock,
    ...options,
  });
  // As the arbiter and the lifecycle report: every event is of one generation.
  const push = (type, fields = {}) => outbox.push(type, { generation: 'run-1', ...fields });
  return { outbox, push, attempts, delivered, clock };
}

test('failed delivery is retried with exponential backoff until 2xx', async () => {
  const clock = createFakeClock();
  let failures = 2;
  const { outbox, push, attempts, delivered } = makeOutbox({
    clock,
    baseDelayMs: 1000,
    fetchBehavior: async () => (failures-- > 0 ? AWAY : TAKEN),
  });
  push('track-finished', { playback_id: 'p1' });
  await tick();
  assert.equal(attempts.length, 1); // immediate attempt failed
  assert.equal(delivered.length, 0);
  assert.equal(outbox.pendingCount(), 1);

  await clock.advance(999);
  await tick();
  assert.equal(attempts.length, 1); // backoff has not elapsed
  await clock.advance(1);
  await tick();
  await tick();
  assert.equal(attempts.length, 2); // first retry (1s) also failed
  assert.equal(delivered.length, 0);

  await clock.advance(2000); // second retry (2s) succeeds
  await tick();
  await tick();
  assert.equal(attempts.length, 3);
  assert.equal(delivered.length, 1);
  assert.equal(outbox.pendingCount(), 0);
  assert.equal(delivered[0].playback, 'p1');
});

test('backoff is capped at the max delay', async () => {
  const clock = createFakeClock();
  const calls = [];
  const { outbox, push } = makeOutbox({
    clock,
    baseDelayMs: 1000,
    maxDelayMs: 4_000,
    fetchBehavior: async () => {
      calls.push(clock.now());
      return AWAY;
    },
  });
  push('voice-death', {});
  await tick();
  // Attempt times: t0, +1s, +2s, +4s, +4s (capped).
  for (const step of [1000, 2000, 4000, 4000]) {
    clock.advance(step);
    await tick();
    await tick();
  }
  assert.equal(calls.length, 5);
  const gaps = calls.slice(1).map((t, i) => t - calls[i]);
  assert.deepEqual(gaps, [1000, 2000, 4000, 4000]);
});

test('outbox is bounded: in-flight events count toward capacity, oldest queued is dropped', async () => {
  // A hanging fetch keeps e1 in flight and every later event queued.
  const { outbox, push } = makeOutbox({
    maxEvents: 3,
    fetchBehavior: () => new Promise(() => {}),
  });
  push('track-finished'); // popped for delivery, hangs in flight
  push('track-finished');
  push('track-finished'); // e1 (in flight) + e2 + e3 = at the bound of 3
  await tick();
  assert.equal(outbox.dropped(), 0);
  push('track-finished'); // overflows: e2 (oldest queued) is dropped
  assert.equal(outbox.dropped(), 1);
  assert.equal(outbox.pendingCount(), 2);
  push('track-finished'); // overflows again: e3 is dropped
  assert.equal(outbox.dropped(), 2);
  assert.equal(outbox.pendingCount(), 2);
});

test('a failed delivery reinserted into a full queue never exceeds the bound', async () => {
  const clock = createFakeClock();
  let fail = true;
  const { outbox, push } = makeOutbox({
    clock,
    maxEvents: 3,
    baseDelayMs: 1000,
    fetchBehavior: async () => (fail ? AWAY : TAKEN),
  });
  push('track-finished'); // attempted, fails, reinserted
  await tick();
  assert.equal(outbox.pendingCount(), 1);
  push('track-finished');
  push('track-finished'); // e1..e3 = 3, at the bound
  push('track-finished'); // overflow drops the OLDEST (e1), queue stays at 3
  assert.equal(outbox.dropped(), 1);
  assert.equal(outbox.pendingCount(), 3); // never 4 with a bound of 3
  fail = false;
  clock.advance(1000);
  await tick();
  await tick();
  assert.equal(outbox.pendingCount(), 0);
});

test('a new push does not bypass a scheduled backoff retry', async () => {
  const clock = createFakeClock();
  let failures = 1;
  const { outbox, push, attempts, delivered } = makeOutbox({
    clock,
    baseDelayMs: 1000,
    fetchBehavior: async () => (failures-- > 0 ? AWAY : TAKEN),
  });
  push('track-finished');
  await tick();
  assert.equal(attempts.length, 1); // failed; backoff of 1s is scheduled

  push('track-finished'); // must NOT trigger an immediate retry
  await tick();
  await tick();
  assert.equal(attempts.length, 1);

  clock.advance(1000); // the scheduled retry fires and drains both, in order
  await tick();
  await tick();
  assert.equal(attempts.length, 3);
  assert.deepEqual(
    delivered.map((e) => e.number),
    [1, 2],
  );
});

test('each event has an identity of its own and a number that counts up', async () => {
  const { outbox, push, delivered } = makeOutbox({ fetchBehavior: async () => TAKEN });
  push('track-finished');
  push('track-finished');
  push('track-finished');
  await tick();
  await tick();
  assert.equal(delivered.length, 3);
  assert.deepEqual(
    delivered.map((e) => e.number),
    [1, 2, 3],
  );
  assert.equal(new Set(delivered.map((e) => e.id)).size, 3);
  assert.equal(outbox.count(), 3);
});

test('events land once the receiver comes back (redelivery-on-reconnect)', async () => {
  const clock = createFakeClock();
  let up = false;
  const { outbox, push, delivered } = makeOutbox({
    clock,
    fetchBehavior: async () => (up ? TAKEN : AWAY),
  });
  push('track-finished', { playback_id: 'p1' });
  await tick();
  assert.equal(delivered.length, 0);
  up = true;
  clock.advance(1000);
  await tick();
  await tick();
  assert.equal(delivered.length, 1);
  assert.equal(delivered[0].event, 'track_finished');
});

test('a transport error (fetch rejects) is retained and retried, not lost', async () => {
  const clock = createFakeClock();
  let down = true;
  const { outbox, push, delivered } = makeOutbox({
    clock,
    fetchBehavior: async () => {
      if (down) throw new Error('connection refused');
      return TAKEN;
    },
  });
  push('channel-emptied', { channel_id: 'c1' });
  await tick();
  assert.equal(outbox.pendingCount(), 1);
  down = false;
  clock.advance(1000);
  await tick();
  await tick();
  assert.equal(delivered.length, 1);
});

test('a fetch that never answers is aborted after the attempt timeout and retried, never hung', async () => {
  // 2026-09-16 audit N-6: backoff only covered rejections/non-2xx; a server
  // that accepts and holds the socket stalled the whole event pipeline.
  const clock = createFakeClock();
  let calls = 0;
  const { outbox, push, attempts, delivered } = makeOutbox({
    clock,
    fetchTimeoutMs: 5_000,
    baseDelayMs: 1000,
    fetchBehavior: (url, opts) => {
      calls += 1;
      if (calls === 1) {
        // Accepts and never answers; rejects only when the attempt is aborted.
        return new Promise((_, reject) => {
          opts.signal.addEventListener('abort', () => reject(new Error('The operation was aborted')));
        });
      }
      return Promise.resolve(TAKEN);
    },
  });
  push('track-finished', { playback_id: 'p1' });
  await tick();
  assert.equal(attempts.length, 1);
  assert.equal(delivered.length, 0);

  clock.advance(5_000); // the per-attempt timeout fires the abort
  await tick();
  await tick();
  assert.equal(delivered.length, 0);
  assert.equal(outbox.pendingCount(), 1); // parked for the backoff retry

  clock.advance(1000); // backoff elapses; the retry succeeds
  await tick();
  await tick();
  assert.equal(attempts.length, 2);
  assert.deepEqual(
    delivered.map((e) => e.event),
    ['track_finished'],
  );
});

test('a voice-death pushed while a delivery is in flight is serialized behind it — never concurrent, never lost, never reordered', async () => {
  // Teardown under contention (2026-09-16 audit coverage): the connection
  // dies while the outbox is mid-POST. The death event must wait for the
  // in-flight delivery, then land exactly once, in seq order.
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  let hanging = true;
  const { outbox, push, attempts, delivered } = makeOutbox({
    fetchBehavior: async () => {
      if (hanging) await gate;
      return TAKEN;
    },
  });
  push('track-finished', { playback_id: 'p1' }); // popped, hangs in flight
  await tick();
  assert.equal(attempts.length, 1);
  push('voice-death', { reason: 'stream-stall' }); // pushed mid-delivery
  await tick();
  await tick();
  assert.equal(attempts.length, 1); // no concurrent second attempt
  hanging = false;
  release();
  await tick();
  await tick();
  assert.deepEqual(
    delivered.map((e) => e.event),
    ['track_finished', 'connection_lost'],
  );
  assert.ok(delivered[1].number > delivered[0].number);
  assert.equal(outbox.pendingCount(), 0);
});

test('an event goes to the owner of the connection as one operation, by a credential of its own', async () => {
  const seen = [];
  const { outbox, push } = makeOutbox({ fetchBehavior: async (url, opts) => { seen.push([url, opts]); return TAKEN; } });
  push('stream-failed', { playback_id: 'p1', request_id: 'kept here', reason: 'stream-stall', duration_ms: 5 });
  await tick();
  const [[url, { headers, body }]] = seen;
  assert.equal(url, 'http://owner.test/v1/voice/operations');
  assert.equal(headers.authorization, 'Bearer test-credential');
  const { id, ...said } = JSON.parse(body);
  assert.match(id, /^[0-9a-f-]{36}$/);
  assert.deepEqual(said, {
    kind: 'playback_event', subject: GUILD, event: 'stream_failed', generation: 'run-1', number: 1, playback: 'p1', reason: 'stream-stall',
  });
  assert.equal(outbox.stuck(), null);
});

test('the same event is sent again under its identity until its end is told, whatever that is', async () => {
  for (const [end, status] of [['complete', 200], ['rejected', 200], ['uncertain', 503]]) {
    const clock = createFakeClock();
    const told = [answers('pending', 200), answers('unavailable'), { status: 502, json: async () => { throw new Error('no JSON'); } }, answers(end, status)];
    const { outbox, push, attempts } = makeOutbox({ clock, fetchBehavior: async () => told.shift() });
    push('voice-death');
    for (const step of [0, 1000, 2000, 4000, 60_000]) {
      clock.advance(step);
      await tick();
      await tick();
    }
    assert.equal(attempts.length, 4, end);
    assert.equal(new Set(attempts.map((e) => e.id)).size, 1, end);
    assert.equal(outbox.pendingCount(), 0, end);
  }
});

test('an event of no connection is none: the sound ended with the connection', () => {
  const { outbox } = makeOutbox({ fetchBehavior: async () => TAKEN });
  assert.equal(outbox.push('speech-finished', { generation: null }), null);
  assert.equal(outbox.count(), 0);
});
