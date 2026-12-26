// The record of the operations this process was asked for. It ends with the process, as a sound does: every
// operation names a run, and within one an identity is done once, however often and closely together it comes
// (docs/design/api/conventions.md «Operations»).

import { createHash } from 'node:crypto';
import { realClock } from './outbox.mjs';

const KEEP_MS = 60 * 60 * 1000; // no caller sends one again after two minutes
const MOST = 20_000; // a few hundred bytes each

function digestOf(body) {
  const hash = createHash('sha256');
  for (const name of Object.keys(body).sort()) hash.update(JSON.stringify([name, body[name]]));
  return hash.digest('hex');
}

export function createRecords({ clock = realClock, keepMs = KEEP_MS, most = MOST, log = () => {} } = {}) {
  const held = new Map(); // "caller\nid" -> { digest, item, ended }
  const keyOf = (caller, id) => `${caller}\n${id}`;

  // Oldest first, as they were put in. One without an end is kept whatever its age.
  function forgetOld() {
    const before = clock.now() - keepMs;
    for (const [key, one] of held) {
      if (one.at > before) break;
      if (one.item.outcome !== 'pending') held.delete(key);
    }
  }

  /**
   * Do `effect` once for this caller's identity, or say how it stands. `effect` answers
   * `{ outcome, reason?, ...said }`; one that throws may have been done, so it is `uncertain`.
   */
  async function submit(caller, body, effect) {
    const key = keyOf(caller, body.id);
    const digest = digestOf(body);
    const known = held.get(key);
    if (known && known.digest !== digest) {
      return { outcome: 'rejected', item: { id: body.id, kind: body.kind, subject: body.subject, outcome: 'rejected', reason: 'operation_conflict', recorded_at: known.item.recorded_at } };
    }
    if (known) {
      await known.ended;
      return { outcome: known.item.outcome, item: known.item };
    }
    forgetOld();
    // Never forget one that could still be sent again: it would then be done a second time.
    if (held.size >= most) {
      log('error', { event: 'operation_records_full' });
      return { outcome: 'unavailable', item: null };
    }
    const one = {
      digest,
      at: clock.now(),
      item: { id: body.id, kind: body.kind, subject: body.subject, outcome: 'pending', reason: null, recorded_at: new Date().toISOString() },
    };
    held.set(key, one); // before the effect begins
    one.ended = (async () => {
      let said;
      try {
        said = await effect(body);
      } catch (err) {
        log('error', { event: 'operation_without_an_end', kind: body.kind, error: String(err?.message ?? err) });
        said = { outcome: 'uncertain' };
      }
      one.item = { ...one.item, ...said };
    })();
    await one.ended;
    return { outcome: one.item.outcome, item: one.item };
  }

  return {
    submit,
    /** The record of an identity, for the caller that sent it alone. */
    get: (caller, id) => held.get(keyOf(caller, id))?.item ?? null,
    size: () => held.size,
  };
}
