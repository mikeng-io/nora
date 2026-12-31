/**
 * Hand the bridge's journal over to Nora's `intake` (`POST /v1/intake/operations`), the JS mirror
 * of `nora/platform/bridge/intake.py`: one operation per event, refused events kept as evidence
 * beside the journal, and installation refusals holding the journal in place.
 */
import {
  closeSync, existsSync, fstatSync, fsyncSync, mkdirSync, openSync, readFileSync,
  readSync, renameSync, rmSync, writeSync,
} from 'node:fs';
import path from 'node:path';

export const POST_TIMEOUT_MS = 30_000;
export const MAX_EVENT_ID_CHARS = 128;
const MAX_RESPONSE_BYTES = 1024 * 1024;
const MAX_NESTING = 32;
const INT_LIMIT = 2n ** 63n;
const INSTALLATION_REASONS = new Set(['unknown_version', 'unknown_kind']);
const REFUSED_STATUS = new Map([
  [400, 'unreadable'],
  [401, 'not_signed_in'],
  [403, 'refused'],
  [404, 'not_served'],
]);

export class EventSetAside extends Error {
  constructor(reason) {
    super(reason);
    this.name = 'EventSetAside';
    this.reason = reason;
  }
}

export class IntakeRefusedError extends Error {
  constructor(reason) {
    super(reason);
    this.name = 'IntakeRefusedError';
    this.reason = reason;
  }
}

export class IntakeUnavailableError extends Error {
  constructor(reason) {
    super(reason);
    this.name = 'IntakeUnavailableError';
  }
}

function plainText(text) {
  if (text.includes('\x00')) return false;
  // Lone UTF-16 surrogates are not valid UTF-8 and Postgres rejects them.
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) i += 1;
      else return false;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return false;
    }
  }
  return true;
}

export function wireOk(value) {
  const stack = [[value, 1]];
  while (stack.length > 0) {
    const [item, depth] = stack.pop();
    if (item === null || typeof item === 'boolean') continue;
    if (typeof item === 'string') {
      if (!plainText(item)) return false;
      continue;
    }
    if (typeof item === 'number') {
      if (!Number.isFinite(item)) return false;
      if (Number.isInteger(item)) {
        const big = BigInt(item);
        if (big < -INT_LIMIT || big >= INT_LIMIT) return false;
      }
      continue;
    }
    if (Array.isArray(item)) {
      if (depth > MAX_NESTING) return false;
      for (const el of item) stack.push([el, depth + 1]);
      continue;
    }
    if (typeof item === 'object') {
      if (depth > MAX_NESTING) return false;
      for (const [k, v] of Object.entries(item)) {
        if (!plainText(k)) return false;
        stack.push([v, depth + 1]);
      }
      continue;
    }
    return false;
  }
  return true;
}

export function sendable(envelope) {
  return Boolean(
    envelope
    && typeof envelope.event_id === 'string'
    && envelope.event_id.length > 0
    && envelope.event_id.length <= MAX_EVENT_ID_CHARS
    && wireOk(envelope),
  );
}

function writeAtomically(filePath, data) {
  mkdirSync(path.dirname(filePath), { recursive: true, mode: 0o700 });
  const tmp = `${filePath}.tmp`;
  const fd = openSync(tmp, 'w', 0o600);
  try {
    writeSync(fd, data);
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  renameSync(tmp, filePath);
  try {
    const dir = openSync(path.dirname(filePath), 'r');
    try { fsyncSync(dir); } finally { closeSync(dir); }
  } catch { /* directory fsync is best-effort on some filesystems */ }
}

/** What the bridge keeps beside its journal: events Nora refused as broken/too_large, and the
 * `resend` file whose presence asks to send them again. */
export class IntakeSpool {
  #setAside = null;

  constructor(directory) {
    this.directory = path.resolve(directory);
    this.setAsidePath = path.join(this.directory, 'set-aside.jsonl');
    this.resendPath = path.join(this.directory, 'resend');
  }

  #held() {
    if (this.#setAside === null) {
      const held = [];
      let raw = '';
      try {
        raw = readFileSync(this.setAsidePath, 'utf8');
      } catch (err) {
        if (err?.code !== 'ENOENT') throw err;
      }
      for (const line of raw.split('\n')) {
        if (!line) continue;
        try {
          held.push(JSON.parse(line));
        } catch {
          held.push({ unreadable: line });
        }
      }
      this.#setAside = held;
    }
    return this.#setAside;
  }

  setAside(envelope, reason, atMs = Date.now()) {
    mkdirSync(this.directory, { recursive: true, mode: 0o700 });
    const entry = { at_ms: atMs, reason, envelope };
    const held = this.#held();
    const fd = openSync(this.setAsidePath, 'a+', 0o600);
    try {
      let prefix = '';
      const { size } = fstatSync(fd);
      if (size > 0) {
        const tail = Buffer.alloc(1);
        if (readSync(fd, tail, 0, 1, size - 1) === 1 && tail[0] !== 0x0a) prefix = '\n';
      }
      const bytes = Buffer.from(`${prefix}${JSON.stringify(entry)}\n`, 'utf8');
      writeSync(fd, bytes);
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    held.push(entry);
  }

  keepOnly(entries) {
    mkdirSync(this.directory, { recursive: true, mode: 0o700 });
    const body = entries.map((e) => `${JSON.stringify(e)}\n`).join('');
    writeAtomically(this.setAsidePath, Buffer.from(body, 'utf8'));
    this.#setAside = [...entries];
  }

  setAsideEntries() {
    return [...this.#held()];
  }

  report(nowMs = Date.now()) {
    let held;
    try {
      held = this.#held();
    } catch {
      return { set_aside: null, set_aside_oldest_seconds: null };
    }
    let oldest = null;
    for (const e of held) {
      const at = Number.isInteger(e?.at_ms) ? e.at_ms : nowMs;
      if (oldest === null || at < oldest) oldest = at;
    }
    return {
      set_aside: held.length,
      set_aside_oldest_seconds: oldest === null ? null : Math.max(0, nowMs - oldest) / 1000,
    };
  }
}

function reasonOf(body) {
  const r = body?.payload?.reason;
  return typeof r === 'string' && r ? r : 'rejected';
}

export class IntakeProducer {
  constructor({ url, credential, spool, timeoutMs = POST_TIMEOUT_MS, fetchImpl = fetch, log = () => {} }) {
    this._submit = `${String(url).replace(/\/+$/, '')}/v1/intake/operations`;
    this._headers = {
      Authorization: `Bearer ${credential}`,
      'Content-Type': 'application/json',
    };
    this.spool = spool;
    this._timeoutMs = timeoutMs;
    this._fetch = fetchImpl;
    this._log = log;
    this.refused = null;
  }

  _refuse(why) {
    if (this.refused !== why) {
      this._log(`intake refused this bridge (${why}); keeping its journal`, 'ERROR');
    }
    this.refused = why;
    return new IntakeRefusedError(why);
  }

  async _post(envelope) {
    const body = JSON.stringify({ id: envelope.event_id, kind: 'event', envelope });
    let resp;
    try {
      resp = await this._fetch(this._submit, {
        method: 'POST',
        headers: this._headers,
        body,
        redirect: 'manual',
        signal: AbortSignal.timeout(this._timeoutMs),
      });
    } catch (err) {
      throw new IntakeUnavailableError(err?.name || 'FetchError');
    }
    let answer = null;
    try {
      let parsed = null;
      if (resp.body && typeof resp.body.getReader === 'function') {
        const reader = resp.body.getReader();
        const chunks = [];
        let total = 0;
        let truncated = false;
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          total += value.byteLength;
          if (total > MAX_RESPONSE_BYTES) {
            truncated = true;
            await reader.cancel().catch(() => {});
            break;
          }
          chunks.push(Buffer.from(value));
        }
        if (!truncated) parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      } else {
        parsed = await resp.json();
      }
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) answer = parsed;
    } catch { /* non-JSON body */ }
    return { status: resp.status, answer };
  }

  async handOver(envelope) {
    if (!sendable(envelope)) throw new EventSetAside('broken');
    const { status, answer } = await this._post(envelope);
    if (status >= 300 && status < 400) throw this._refuse('redirected');
    if (status === 413) throw new EventSetAside('too_large');
    if (REFUSED_STATUS.has(status)) throw this._refuse(REFUSED_STATUS.get(status));
    const outcome = answer?.outcome ?? null;
    if (outcome === 'complete') {
      const canonical = answer?.payload?.event_id;
      if (typeof canonical !== 'string' || !canonical) {
        throw new IntakeUnavailableError('complete without an event id');
      }
      this.refused = null;
      return canonical;
    }
    if (outcome === 'rejected' && answer !== null) {
      const reason = reasonOf(answer);
      if (INSTALLATION_REASONS.has(reason)) throw this._refuse(reason);
      throw new EventSetAside(reason);
    }
    if (outcome === 'denied') throw this._refuse('denied');
    throw new IntakeUnavailableError(String(outcome || status));
  }

  async enqueue(envelope) {
    try {
      const canonical = await this.handOver(envelope);
      return { streamId: 'intake', eventId: canonical };
    } catch (err) {
      if (err instanceof EventSetAside) {
        this.spool.setAside(envelope, err.reason, Date.now());
        this._log(`intake set an event aside (${err.reason})`, 'WARNING');
      }
      throw err;
    }
  }

  async resendSetAside() {
    if (!existsSync(this.spool.resendPath)) return;
    const entries = this.spool.setAsideEntries();
    const kept = [];
    for (let i = 0; i < entries.length; i += 1) {
      const entry = entries[i];
      try {
        if (!entry?.envelope || typeof entry.envelope !== 'object') {
          kept.push(entry);
          continue;
        }
        await this.handOver(entry.envelope);
      } catch (err) {
        if (err instanceof EventSetAside) {
          kept.push({ ...entry, reason: err.reason });
        } else if (err instanceof IntakeRefusedError || err instanceof IntakeUnavailableError) {
          this.spool.keepOnly([...kept, ...entries.slice(i)]);
          return;
        } else {
          kept.push(entry);
        }
      }
    }
    this.spool.keepOnly(kept);
    rmSync(this.spool.resendPath, { force: true });
  }

  report(nowMs = Date.now()) {
    return { intake_refused: this.refused, ...this.spool.report(nowMs) };
  }
}

export function intakeFromEnv(env = process.env) {
  const rawUrl = (env.NORA_BRIDGE_INTAKE_URL || '').trim();
  const credential = (env.NORA_BRIDGE_INTAKE_CREDENTIAL || '').trim();
  if (!rawUrl) throw new Error('NORA_BRIDGE_INTAKE_URL is not set');
  if (!credential) throw new Error('NORA_BRIDGE_INTAKE_CREDENTIAL is not set');
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error('NORA_BRIDGE_INTAKE_URL must be an http or https URL');
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('NORA_BRIDGE_INTAKE_URL must be an http or https URL');
  }
  return { url: rawUrl.replace(/\/+$/, ''), credential };
}
