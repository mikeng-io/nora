/** What this bridge captured goes seven days after it came in, once Nora has finished with it. The rule is that of `nora/platform/bridge/clearing.py`, from the same cases. */
import { existsSync, readdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const DAY_MS = 24 * 3600 * 1000;
export const KEPT_MS = 7 * DAY_MS;
/** The hand-over after a start comes first. */
const FIRST_LOOK_MS = 60_000;
const LOOK_MS = 600_000;
/** Beside the journal. Whoever runs Nora makes it to allow the first clearing of what is there. */
export const ALLOWED = 'clearing-allowed';
/** This one it makes itself once it was allowed. A leave that somebody took back is not given again at
 * the next start, even where the bridge holds nothing. */
export const BEGUN = 'clearing-begun';

const place = (entry) => String(entry).split('-').map(BigInt);

/** Whether Nora has finished with a queue entry: it was given to her, and she keeps it no longer as
 * waiting. */
export function isFinished(entry, given, waiting) {
  if (!entry || waiting.has(entry)) return false;
  const [[at, nth = 0n], [lastAt, lastNth = 0n]] = [place(entry), place(given)];
  return at < lastAt || (at === lastAt && nth <= lastNth);
}

/** The keys of the files an envelope speaks of. */
export function filesNamed(envelope) {
  return [...(envelope.attachments ?? []), ...(envelope.message?.media ?? [])]
    .map((one) => String(one.key || one.platform_id || ''));
}

/** Which lines go, the files the others name, and how many stay only because Nora has not finished
 * with them. `reached` is the queue's answer, or null when it can't tell. */
export function sorted(records, reached, limitMs) {
  const entries = new Map(records.filter((r) => r?.enqueued).map((r) => [r.enqueued.event_id, r.enqueued.stream_id]));
  const gone = new Set();
  const stays = new Map(); // of each captured event, whether its line does
  const named = new Set();
  let unfinished = 0;
  let at = 0; // a line without a time of its own is as old as the one before it
  records.forEach((record, i) => {
    at = Number((record.envelope ?? record.ambiguous)?.received_ms) || at;
    if (record.envelope) {
      const old = at < limitMs;
      const id = record.envelope.event_id;
      const goes = old && reached !== null && isFinished(entries.get(id), reached.given, reached.waiting);
      if (old && !goes) unfinished += 1;
      stays.set(id, !goes);
      if (goes) gone.add(i);
      else filesNamed(record.envelope).forEach((key) => named.add(key));
      return;
    }
    const owner = (record.enqueued ?? record.receipted)?.event_id;
    if (stays.has(owner) ? !stays.get(owner) : at < limitMs) gone.add(i);
  });
  return { gone, named, unfinished };
}

/** Takes out of the journal and the folder what is no longer needed, once a day. Nothing waits for
 * it, and whatever goes wrong in it only leaves things where they are. */
export class Clearing {
  #told = {};

  constructor({ journal, producer, attachments, log = () => {}, now = Date.now }) {
    Object.assign(this, { journal, producer, attachments, log, now });
    this.allowed = path.join(path.dirname(journal.path), ALLOWED);
    this.begun = path.join(path.dirname(journal.path), BEGUN);
    journal.dropLeftover();
    // Asked before anything is captured: a new installation holds nothing anybody could miss.
    this.fresh = !existsSync(this.allowed) && !existsSync(this.begun) && this.#holdsNothing();
  }

  #holdsNothing() {
    try {
      return !this.journal.recover().some((r) => r.envelope) && readdirSync(this.attachments.dir).length === 0;
    } catch { return false; }
  }

  /** Look for as long as the bridge runs. */
  start({ firstLookMs = FIRST_LOOK_MS } = {}) {
    let clearedAt = null;
    const look = async () => {
      const due = clearedAt === null || this.now() - clearedAt >= DAY_MS;
      if (due && (!this.#told.waits || existsSync(this.allowed))) {
        try {
          if (await this.once()) clearedAt = this.now();
          this.#told.fault = false;
        } catch (err) {
          if (!this.#told.fault) this.log(`nothing is cleared for now (${err?.code || err?.name || 'error'}); it is tried again`, 'WARNING');
          this.#told.fault = true;
        }
      }
      setTimeout(look, LOOK_MS).unref();
    };
    setTimeout(look, firstLookMs).unref();
  }

  /** Clear, or say what a first clearing would take; false when it is still to be done. */
  async once() {
    if (this.fresh) writeFileSync(this.allowed, '');
    this.fresh = false;
    const limitMs = this.now() - KEPT_MS;
    const reached = await this.producer.reached();
    const records = this.journal.recover();
    const { gone, named, unfinished } = sorted(records, reached, limitMs);
    if (unfinished && !this.#told.unfinished) {
      this.log(`${unfinished} arrivals older than seven days stay, with their files: Nora is not known to have finished with them`, 'WARNING');
    }
    this.#told.unfinished = unfinished > 0;
    const spare = this.attachments.spare(named, limitMs);
    const bytes = spare.reduce((sum, one) => sum + one.size, 0);
    if (!existsSync(this.allowed)) {
      if (!this.#told.waits) {
        this.log(`the first clearing waits to be allowed: it would take ${gone.size} journal lines and ${spare.length} files (${bytes} bytes) older than seven days`, 'WARNING');
      }
      this.#told.waits = true;
      return false;
    }
    // The files first: on a full disk they make the room that a copy of the journal needs.
    for (const [nth, { key }] of spare.entries()) {
      this.attachments.release(key, limitMs);
      if (nth % 20 === 19) await new Promise(setImmediate);
    }
    writeFileSync(this.begun, '');
    if (gone.size && !(await this.journal.without(gone, records.length))) return false;
    if (gone.size || spare.length) {
      this.log(`cleared ${gone.size} journal lines and ${spare.length} files (${bytes} bytes) older than seven days`);
    }
    return true;
  }
}
