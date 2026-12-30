/** What this bridge captured goes seven days after it came in, once Nora has finished with it. The rule is that of `nora/platform/bridge/clearing.py`, from the same cases. */
import { existsSync, readdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { canonicalDigest } from './envelope.js';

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

/** The keys of the files an envelope speaks of. */
export function filesNamed(envelope) {
  return [...(envelope.attachments ?? []), ...(envelope.message?.media ?? [])]
    .map((one) => String(one.key || one.platform_id || ''));
}

/** Which lines go, the files the others name, and how many stay only because Nora has not finished
 * with them. `unfinished` is the set of unfinished `source_digest`s from Postgres, or null when it
 * cannot be told. */
export function sorted(records, unfinished, limitMs, setAside = []) {
  const handed = new Set(
    records.filter((r) => r?.enqueued?.stream_id === 'intake').map((r) => r.enqueued.event_id),
  );
  const asideIds = new Set(records.filter((r) => r?.set_aside).map((r) => r.set_aside.event_id));
  const gone = new Set();
  const stays = new Map(); // of each captured event, whether its line does
  const named = new Set();
  let unfinishedCount = 0;
  let at = 0; // a line without a time of its own is as old as the one before it
  records.forEach((record, i) => {
    at = Number((record.envelope ?? record.ambiguous)?.received_ms) || at;
    if (record.envelope) {
      const old = at < limitMs;
      const id = record.envelope.event_id;
      const finished = asideIds.has(id)
        || (handed.has(id) && unfinished !== null
          && !unfinished.has(canonicalDigest(String(record.envelope.source_key))));
      const goes = old && finished;
      if (old && !goes) unfinishedCount += 1;
      stays.set(id, !goes);
      if (goes) gone.add(i);
      else filesNamed(record.envelope).forEach((key) => named.add(key));
      return;
    }
    const owner = (record.enqueued ?? record.receipted ?? record.set_aside)?.event_id;
    if (stays.has(owner) ? !stays.get(owner) : at < limitMs) gone.add(i);
  });
  for (const env of setAside) {
    if (env && typeof env === 'object') filesNamed(env).forEach((key) => named.add(key));
  }
  return { gone, named, unfinished: unfinishedCount };
}

/** Takes out of the journal and the folder what is no longer needed, once a day. Nothing waits for
 * it, and whatever goes wrong in it only leaves things where they are. */
export class Clearing {
  #told = {};

  constructor({ journal, store, attachments, setAside = () => [], log = () => {}, now = Date.now }) {
    Object.assign(this, { journal, store, attachments, setAside, log, now });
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
    const records = this.journal.recover();
    const aside = this.setAside();
    const unfinished = this.store ? await this.store.unfinishedSources() : null;
    const { gone, named, unfinished: pending } = sorted(records, unfinished, limitMs, aside);
    if (pending && !this.#told.unfinished) {
      this.log(`${pending} arrivals older than seven days stay, with their files: Nora is not known to have finished with them`, 'WARNING');
    }
    this.#told.unfinished = pending > 0;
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
