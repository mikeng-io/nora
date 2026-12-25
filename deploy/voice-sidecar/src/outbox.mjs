// What happened on a server's connection, handed to the process that owns it: each event is one `playback_event`
// operation, sent under its own identity until its end is told, oldest first with growing pauses. The queue is
// bounded, and past the bound the oldest is dropped and counted.

import { randomUUID } from 'node:crypto';

export const realClock = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (t) => clearTimeout(t),
};

const EVENTS = {
  'track-finished': 'track_finished',
  'stream-failed': 'stream_failed',
  'speech-finished': 'speech_finished',
  'voice-death': 'connection_lost',
  'channel-emptied': 'room_emptied',
};
// After these nothing changes any more, whatever they say of the event.
const FINAL = new Set(['complete', 'rejected', 'denied', 'unsupported', 'uncertain']);

export function createOutbox({
  guildId,
  owner, // { url, credential }
  fetchImpl,
  clock = realClock,
  maxEvents = 256,
  baseDelayMs = 1000,
  maxDelayMs = 60_000,
  fetchTimeoutMs = 10_000,
  log = () => {},
}) {
  let seq = 0;
  let dropped = 0;
  let stuck = null; // why the oldest was not taken, null while they are
  const pending = [];
  let draining = false;
  let inFlight = 0; // events popped for delivery but not yet settled
  let timer = null;
  let delay = baseDelayMs;

  function push(type, { generation, playback_id: playback, channel_id: room, reason }) {
    if (!generation) return null; // the connection it was on has ended, and so has the sound
    const event = {
      id: randomUUID(), kind: 'playback_event', subject: guildId, event: EVENTS[type], generation, number: ++seq,
      ...(playback ? { playback } : {}), ...(room ? { room } : {}), ...(reason ? { reason: String(reason).slice(0, 128) } : {}),
    };
    // In-flight events count toward the bound: a delivery that fails and is
    // reinserted must never push the queue past maxEvents.
    while (pending.length + inFlight >= maxEvents && pending.length) {
      pending.shift();
      dropped += 1;
      log('outbox_overflow', { outbox_dropped: dropped });
    }
    pending.push(event);
    // A scheduled backoff timer must not be bypassed by a new push — the
    // retry fires when the timer says, not when the next event arrives.
    if (!timer) void drain();
    return event;
  }

  async function deliver(event) {
    // Per-attempt timeout: a server that accepts the POST and never answers
    // must not stall the whole pipeline — the abort rejects like any
    // transport error and the backoff retry owns the redelivery.
    const aborter = new AbortController();
    const timeout = clock.setTimeout(() => aborter.abort(), fetchTimeoutMs);
    let outcome;
    try {
      const res = await fetchImpl(`${owner.url}/v1/voice/operations`, {
        method: 'POST',
        headers: { 'content-type': 'application/json', authorization: `Bearer ${owner.credential}` },
        body: JSON.stringify(event),
        signal: aborter.signal,
        redirect: 'error',
      });
      outcome = (await res.json().catch(() => null))?.outcome ?? `http_${res.status}`;
    } finally {
      clock.clearTimeout(timeout);
    }
    if (!FINAL.has(outcome)) throw new Error(outcome);
    if (outcome !== 'complete') log('event_not_applied', { event_type: event.event, number: event.number, outcome });
  }

  async function drain() {
    if (draining) return;
    draining = true;
    if (timer) {
      clock.clearTimeout(timer);
      timer = null;
    }
    try {
      while (pending.length) {
        // Pop the in-flight event out of the queue so an overflow drop can
        // never remove (or reorder around) an event mid-delivery.
        const event = pending.shift();
        inFlight += 1;
        try {
          await deliver(event);
          delay = baseDelayMs;
          stuck = null;
        } catch (err) {
          pending.unshift(event); // stays oldest-first for the retry
          stuck = String(err?.message ?? err);
          log('event_delivery_failed', {
            event_type: event.event,
            number: event.number,
            error: stuck,
            retry_in_ms: delay,
          });
          timer = clock.setTimeout(() => {
            timer = null;
            void drain();
          }, delay);
          delay = Math.min(delay * 2, maxDelayMs);
          break;
        } finally {
          inFlight -= 1;
        }
      }
    } finally {
      draining = false;
    }
  }

  return {
    push,
    // Exposed for tests and for an explicit nudge after reconnect.
    flush: drain,
    count: () => seq,
    stuck: () => stuck,
    dropped: () => dropped,
    pendingCount: () => pending.length,
  };
}
