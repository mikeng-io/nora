/**
 * The files this bridge holds, on the journal's volume (`NORA_BRIDGE_ATTACH_DIR`). What people sent
 * lies under the bridge's own key, `sha256[:32]`, which the event names; what Nora is about to send
 * lies under a key she made. A key names one file for good; `clearing.js` releases it.
 */
import { createHash } from 'node:crypto';
import {
  createReadStream, existsSync, linkSync, lstatSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync,
  statSync, utimesSync, writeFileSync,
} from 'node:fs';
import { open, rm } from 'node:fs/promises';
import path from 'node:path';

export const MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024;
const KEY_RE = /^[A-Za-z0-9._~:-]{1,128}$/;
/** In the name of a file that is not whole yet; no key can hold it. */
const PART = '#';

/** Other bytes came than were promised. */
export class BrokenFile extends Error {}
/** The key names another file already. */
export class KeyTaken extends Error {}
/** More bytes came than one file may have. */
export class TooLarge extends Error {}

const partName = (target) => `${target}${PART}${process.pid}-${Math.random().toString(36).slice(2)}`;

export function validAttachmentKey(key) {
  return typeof key === 'string' && KEY_RE.test(key) && !key.includes('..');
}

export class AttachmentStore {
  constructor(dir, { maxBytes = MAX_ATTACHMENT_BYTES } = {}) {
    this.dir = path.resolve(dir);
    this.maxBytes = maxBytes;
    mkdirSync(this.dir, { recursive: true });
    // What a process that was ended had not taken in whole.
    for (const name of readdirSync(this.dir)) if (name.includes(PART)) rmSync(this._path(name), { force: true });
  }

  _path(key) { return path.join(this.dir, key); }

  /** Only a file is held: a key can also name a folder, as `.` does. */
  has(key) {
    return validAttachmentKey(key)
      && Boolean(lstatSync(this._path(key), { throwIfNoEntry: false })?.isFile());
  }

  /** How many bytes the file under `key` has, or null. */
  size(key) { return this.has(key) ? statSync(this._path(key)).size : null; }

  /** A file that comes again is as new as one that comes first, or it could be released under a
   * message that names it. */
  _cameAgain(key) { const now = new Date(); utimesSync(this._path(key), now, now); }

  /** The files older than `limitMs` whose keys are not in `named`, with their sizes. */
  spare(named, limitMs) {
    return readdirSync(this.dir).map((key) => ({ key, at: lstatSync(this._path(key), { throwIfNoEntry: false }) }))
      .filter(({ key, at }) => at?.isFile() && at.mtimeMs < limitMs && !named.has(key))
      .map(({ key, at }) => ({ key, size: at.size }));
  }

  /** Release a file, unless the same one came anew meanwhile. */
  release(key, limitMs) {
    const at = lstatSync(this._path(key), { throwIfNoEntry: false });
    if (at?.isFile() && at.mtimeMs < limitMs) rmSync(this._path(key), { force: true });
  }

  read(key) {
    // Reads are key-validated too — never join an untrusted path segment.
    if (!validAttachmentKey(key)) return null;
    try { return readFileSync(this._path(key)); } catch { return null; }
  }

  /**
   * Store `data` under `key`. Returns 'created' | 'identical' | 'conflict'.
   * Atomic: tmp file + rename, so a reader never sees a half body.
   */
  put(key, data) {
    if (!validAttachmentKey(key)) throw new Error('invalid attachment key');
    if (data.length > this.maxBytes) throw new Error('attachment over bound');
    const target = this._path(key);
    if (existsSync(target)) {
      this._cameAgain(key);
      return readFileSync(target).equals(data) ? 'identical' : 'conflict';
    }
    const tmp = partName(target);
    writeFileSync(tmp, data);
    renameSync(tmp, target);
    return 'created';
  }

  /**
   * Inbound custody: store downloaded media under its content key
   * (`sha256[:32]`, same scheme as the signal bridge). Returns
   * `{key, size}` for the envelope's `attachments[]`.
   */
  putInbound(data) {
    const key = createHash('sha256').update(data).digest('hex').slice(0, 32);
    this.put(key, data);
    return { key, size: data.length };
  }

  /** The file under `key`, read through once: `{size, sha256, pieces(start, stop)}`, or null. */
  async held(key) {
    if (!this.has(key)) return null;
    const file = this._path(key);
    const digest = createHash('sha256');
    for await (const piece of createReadStream(file)) digest.update(piece);
    return { size: this.size(key), sha256: digest.digest('hex'),
      pieces: (start, stop) => createReadStream(file, { start, end: stop - 1 }) };
  }

  /** Hold a file once all of it came and is what it was promised to be; answers its size. */
  async take(key, sha256, pieces) {
    if (!validAttachmentKey(key)) throw new Error('invalid attachment key');
    const target = this._path(key);
    const tmp = partName(target);
    const digest = createHash('sha256');
    let size = 0;
    try {
      const file = await open(tmp, 'wx');
      try {
        for await (const piece of pieces) {
          size += piece.length;
          if (size > this.maxBytes) throw new TooLarge();
          digest.update(piece);
          await file.writeFile(piece);
        }
      } finally {
        await file.close();
      }
      if (digest.digest('hex') !== sha256) throw new BrokenFile();
      try {
        linkSync(tmp, target); // refuses a name that is taken, so two at once are never both new
      } catch (err) {
        if (err.code !== 'EEXIST') throw err;
        this._cameAgain(key);
        if ((await this.held(key)).sha256 !== sha256) throw new KeyTaken();
      }
      return size;
    } finally {
      await rm(tmp, { force: true });
    }
  }
}
