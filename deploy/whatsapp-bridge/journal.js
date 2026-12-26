/** The bridge's journal: one line `{length} {crc32} {json}` for each record, on disk before anything
 * is handed over, in the format of `nora/platform/bridge/journal.py` and by its rules. Which records
 * there are says `plan`: `envelope`, `enqueued`, `receipted`, `ambiguous` and `probe`. */
import { closeSync, existsSync, fstatSync, fsyncSync, ftruncateSync, mkdirSync, openSync, readFileSync, renameSync, writeSync } from 'node:fs';
import path from 'node:path';
import { crc32 } from 'node:zlib';

export class JournalError extends Error {
  constructor(message) {
    super(message);
    this.name = 'JournalError';
  }
}

const DEFAULT_MAX_BYTES = 512 * 1024 * 1024;
/** How many records wait in memory at most; beyond that one is refused. */
const MOST_HELD = 10_000;

function encodeRecord(record) {
  const payload = Buffer.from(JSON.stringify(record), 'utf8');
  const head = Buffer.from(`${payload.length} ${crc32(payload)} `, 'utf8');
  return Buffer.concat([head, payload, Buffer.from('\n')]);
}

function writeAll(fd, bytes) {
  for (let at = 0; at < bytes.length;) at += writeSync(fd, bytes, at);
}

/** The records, where the last whole line ends, and where damage begins that has a line after it.
 * Only a last line can be torn, because a crash interrupts the last append. */
function wholeLines(data) {
  const records = [];
  let pos = 0, damage = null;
  for (let nl; (nl = data.indexOf(0x0a, pos)) >= 0; pos = nl + 1) {
    const [, size, crc] = /^(\d+) (\d+) /.exec(data.subarray(pos, Math.min(nl, pos + 32)).toString('latin1')) ?? [];
    const payload = data.subarray(pos + `${size} ${crc} `.length, nl);
    let record = null;
    if (Number(size) === payload.length && Number(crc) === crc32(payload)) {
      try { record = JSON.parse(payload.toString('utf8')); } catch { /* not what was written */ }
    }
    if (record) records.push(record);
    else if (nl + 1 >= data.length) break;
    else damage ??= pos;
  }
  return { records, end: pos, damage };
}

/** The one owner of its file: it alone knows where the next line goes, and brings the end in order
 * before it writes one. What it is asked to hold and cannot write waits in memory, belongs to
 * `recover` like the rest, and is written first. */
export class Journal {
  #end = null;       // where the last whole line ends, null until the file was looked at
  #held = [];
  /** The last write failed; until one succeeds nothing more reaches the disk. */
  unwritable = false;

  constructor(filePath, { maxBytes = DEFAULT_MAX_BYTES, mostHeld = MOST_HELD } = {}) {
    this.path = path.resolve(filePath);
    this.maxBytes = maxBytes;
    this.mostHeld = mostHeld;
  }

  /** Prove that writing works, before upstream starts and to see whether it is mended. What was held
   * is on disk after it. */
  probe() { this.#write([{ probe: true }]); }

  /** Write one record durably, or throw and leave nothing of it. With `hold` one that can't be
   * written waits in memory instead. */
  append(record, { hold = false } = {}) {
    try {
      this.#write([record]);
    } catch (err) {
      if (!hold || this.#held.length >= this.mostHeld) throw err;
      this.#held.push(record);
    }
  }

  #write(records) {
    const lines = Buffer.concat([...this.#held, ...records].map(encodeRecord));
    try {
      mkdirSync(path.dirname(this.path), { recursive: true });
      const fd = openSync(this.path, 'a');
      try {
        const end = this.#settledEnd(fd);
        if (end + lines.length > this.maxBytes) throw new Error(`over capacity ${this.maxBytes}`);
        writeAll(fd, lines);
        fsyncSync(fd);
        this.#end = end + lines.length;
      } finally {
        closeSync(fd);
      }
    } catch (err) {
      this.unwritable = true;
      throw new JournalError(`journal append failed: ${err.message}`);
    }
    this.unwritable = false;
    this.#held = [];
  }

  /** Take away what a crash or a failed write left behind the last whole line, for a line written
   * behind it would make it damage in the middle. */
  #settledEnd(fd) {
    const { size } = fstatSync(fd);
    let end = this.#end;
    if (end === null || size < end || (size > end && !this.unwritable)) ({ end } = wholeLines(readFileSync(this.path)));
    if (size > end) ftruncateSync(fd, end);
    this.#end = end;
    return end;
  }

  /** Every record in order, those held in memory last. Changes nothing: a torn last line is left out
   * here and taken away by the next write. Throws on damage in the middle, which would silently lose
   * or reorder later events. */
  recover() {
    let data;
    try {
      data = existsSync(this.path) ? readFileSync(this.path) : Buffer.alloc(0);
    } catch (err) {
      throw new JournalError(`journal cannot be read: ${err.message}`);
    }
    // A write that failed is no record, however whole it looks.
    if (this.unwritable && this.#end !== null) data = data.subarray(0, this.#end);
    const { records, damage } = wholeLines(data);
    if (damage !== null) {
      throw new JournalError(`journal ${this.path}: interior corruption at byte ${damage}; refusing to replay past it`);
    }
    return [...records, ...this.#held];
  }

  /**
   * Ordered drain plan over `records` (journal order = publish order):
   * `work` holds one entry per envelope record still owed something —
   * `enqueued: null` means the stream publish is pending; a record carrying
   * `react` whose `enqueued` marker exists but has no `receipted` marker is
   * receipt-pending (the crash window between enqueue confirmation and the
   * receipt landing). A record needing enqueue surfaces its receipt too,
   * handled in the same drain pass after the publish lands.
   */
  plan(records) {
    const enqueued = new Map();
    const receipted = new Set();
    for (const r of records) {
      const e = r && r.enqueued && r.enqueued.event_id;
      if (typeof e === 'string') enqueued.set(e, r.enqueued);
      const d = r && r.receipted && r.receipted.event_id;
      if (typeof d === 'string') receipted.add(d);
    }
    const work = [];
    let pendingEnqueues = 0;
    let pendingReceipts = 0;
    for (const r of records) {
      if (!r || !r.envelope) continue;
      const id = r.envelope.event_id;
      const mark = enqueued.get(id) || null;
      const owesEnqueue = !mark;
      const owesReceipt = !!r.react && !receipted.has(id);
      if (owesEnqueue) pendingEnqueues += 1;
      if (owesReceipt) pendingReceipts += 1;
      if (owesEnqueue || (owesReceipt && mark)) {
        work.push({ envelope: r.envelope, react: r.react || null, enqueued: mark });
      }
    }
    return { records: records.length, work, pendingEnqueues, pendingReceipts };
  }

  /**
   * The compact keep-set: retained `ambiguous` diagnostics plus every record
   * still owed work and the markers those pending records own. A pending
   * receipt keeps its `enqueued` marker (its orig_event_id is the action
   * owner); fully drained captures, probes and settled markers drop.
   */
  compactable(records) {
    const pendingIds = new Set(this.plan(records).work.map((w) => w.envelope.event_id));
    return records.filter((r) => {
      if (r && r.ambiguous) return true;
      // A record carrying committed transition states IS the durable
      // transition ledger — drop it and a restart could not tell a stale
      // redelivery from a genuine re-transition.
      if (r && Array.isArray(r.transitions) && r.transitions.length) return true;
      if (r && r.envelope) return pendingIds.has(r.envelope.event_id);
      const id = (r && r.enqueued && r.enqueued.event_id)
        || (r && r.receipted && r.receipted.event_id);
      return typeof id === 'string' && pendingIds.has(id);
    });
  }

  /** Rewrite the file with only the `keep` records, in one step. Never while records are held in
   * memory, for they would be written twice. */
  compact(keep) {
    if (this.unwritable) return;
    const tmp = `${this.path}.compact`;
    const lines = Buffer.concat(keep.map(encodeRecord));
    const fd = openSync(tmp, 'w');
    try {
      writeAll(fd, lines);
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    renameSync(tmp, this.path);
    this.#end = lines.length;
    try {
      const dir = openSync(path.dirname(this.path), 'r');
      try { fsyncSync(dir); } finally { closeSync(dir); }
    } catch { /* directory fsync is best-effort on some filesystems */ }
  }
}
