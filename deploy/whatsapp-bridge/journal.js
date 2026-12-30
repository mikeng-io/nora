/** The bridge's journal: one line `{length} {crc32} {json}` for each record, on disk before anything
 * is handed over, in the format of `nora/platform/bridge/journal.py` and by its rules. Which records
 * there are says `plan`: `envelope`, `enqueued`, `receipted`, `ambiguous` and `probe`. */
import {
  closeSync, existsSync, fstatSync, fsyncSync, ftruncateSync, mkdirSync, openSync, readFileSync, renameSync, rmSync,
  statfsSync, writeSync,
} from 'node:fs';
import { open, readFile } from 'node:fs/promises';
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

/** What a copy of the journal has to leave free on its disk, for what arrives meanwhile. */
const LEFT_FREE = 16 * 1024 * 1024;

function encodeRecord(record) {
  const payload = Buffer.from(JSON.stringify(record), 'utf8');
  const head = Buffer.from(`${payload.length} ${crc32(payload)} `, 'utf8');
  return Buffer.concat([head, payload, Buffer.from('\n')]);
}

function writeAll(fd, bytes) {
  for (let at = 0; at < bytes.length;) at += writeSync(fd, bytes, at);
}

/** The records, where each whole line and the last of them ends, and where damage begins that has a line after it.
 * Only a last line can be torn, because a crash interrupts the last append. */
function wholeLines(data) {
  const records = [];
  const ends = [];
  let pos = 0, damage = null;
  for (let nl; (nl = data.indexOf(0x0a, pos)) >= 0; pos = nl + 1, ends.push(pos)) {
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
  return { records, ends, end: pos, damage };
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
    const setAside = new Set();
    for (const r of records) {
      const e = r && r.enqueued && r.enqueued.stream_id === 'intake' && r.enqueued.event_id;
      if (typeof e === 'string') enqueued.set(e, r.enqueued);
      const d = r && r.receipted && r.receipted.event_id;
      if (typeof d === 'string') receipted.add(d);
      const s = r && r.set_aside && r.set_aside.event_id;
      if (typeof s === 'string') setAside.add(s);
    }
    const work = [];
    let pendingEnqueues = 0;
    let pendingReceipts = 0;
    for (const r of records) {
      if (!r || !r.envelope) continue;
      const id = r.envelope.event_id;
      if (setAside.has(id)) continue;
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

  get #shorter() { return `${this.path}.shorter`; }

  /** Take away a copy that did not become the journal, also one that a stop in the middle left. */
  dropLeftover() { rmSync(this.#shorter, { force: true }); }

  /** Take the lines at the places `gone` out of `count` lines read before. All is copied beside the
   * others' work; only what was added meanwhile and the change of names hold them up. False, and
   * nothing changed, where the file is not what was written to it, as after a failed write. */
  async without(gone, count) {
    if (this.#end === null) return false; // never looked at
    const upto = this.#end;
    const data = (await readFile(this.path)).subarray(0, upto);
    const { records, ends, damage } = wholeLines(data);
    if (damage !== null || records.length < count) throw new JournalError('the journal is not the one that was read');
    const tmp = this.#shorter;
    const kept = ends.map((end, i) => (gone.has(i) ? null : data.subarray(i ? ends[i - 1] : 0, end))).filter(Boolean);
    const { bavail, bsize } = statfsSync(path.dirname(this.path));
    if (bavail * bsize < kept.reduce((sum, line) => sum + line.length, LEFT_FREE)) {
      throw Object.assign(new JournalError('the disk has no room for a copy of the journal'), { code: 'NoRoom' });
    }
    try {
      const file = await open(tmp, 'w');
      try {
        await file.writeFile(Buffer.concat(kept));
        await file.sync();
        // Nothing else runs from here until the copy is the journal and its end is known.
        const was = openSync(this.path, 'r');
        try {
          if (this.#end < upto || fstatSync(was).size !== this.#end) return false;
          writeAll(file.fd, readFileSync(was).subarray(upto));
        } finally {
          closeSync(was);
        }
        fsyncSync(file.fd);
        renameSync(tmp, this.path);
        this.#end = fstatSync(file.fd).size;
      } finally {
        await file.close();
      }
    } finally {
      this.dropLeftover(); // it may fill the disk; where it became the journal there is none
    }
    try {
      const dir = openSync(path.dirname(this.path), 'r');
      try { fsyncSync(dir); } finally { closeSync(dir); }
    } catch { /* directory fsync is best-effort on some filesystems */ }
    return true;
  }
}
