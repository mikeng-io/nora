/**
 * This bridge's own part of Nora's API: `platform` and `system` `health`, as `contract.json` says
 * them (docs/design/api/conventions.md). The document is served as it is committed, and what a
 * caller sends is held to its shapes.
 */
import { readFileSync } from 'node:fs';
import { pipeline } from 'node:stream/promises';

import { RECOGNISER_ENV } from './callers.js';
import { BrokenFile, KeyTaken, TooLarge } from './media.js';
import { NoSuchThing } from './reads.js';
import { Malformed, bodies, reader } from './schema.js';
import { parseTraceparent } from './tracing.js';

export const DOCUMENT = JSON.parse(readFileSync(new URL('./contract.json', import.meta.url), 'utf8'));

const SOURCE = 'whatsapp-bridge';
const SCOPE = { kind: 'installation' };
/** The most of an operation's body, as a preview may carry a small picture, and of a query's. */
const OPERATION_BYTES = 1024 * 1024;
const QUERY_BYTES = 4096;
/** How long a file may stand still on its way in or out, in ms. */
const STALLED_MS = 60_000;
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const DIGEST = /^sha-256=:([A-Za-z0-9+/]{43}=):$/;
const CURSOR = /^[A-Za-z0-9_-]{1,512}$/;
const FILE_HEADERS = {
  'x-content-type-options': 'nosniff',
  'content-security-policy': "sandbox; default-src 'none'",
  'cross-origin-resource-policy': 'same-origin',
  'cache-control': 'private, no-store',
  'content-disposition': 'inline',
  'accept-ranges': 'bytes',
};

/** An answer that is no envelope: `{"error": word}` alone. */
class Refusal extends Error {
  constructor(status, word) { super(word); this.status = status; }
}
const notFound = () => new Refusal(404, 'not_found');
const badRequest = () => new Refusal(400, 'bad_request');

const encodeCursor = (after) => Buffer.from(JSON.stringify({ after })).toString('base64url');
function decodeCursor(cursor) {
  try {
    if (!CURSOR.test(cursor)) throw badRequest();
    const { after } = JSON.parse(Buffer.from(cursor, 'base64url').toString('utf8'));
    if (typeof after !== 'string') throw badRequest();
    return after;
  } catch {
    throw badRequest();
  }
}

const byId = (a, b) => (a.id < b.id ? -1 : Number(a.id > b.id));

function sendJson(res, status, told, headers = {}) {
  const raw = JSON.stringify(told);
  res.writeHead(status, { ...headers, 'content-type': 'application/json', 'content-length': Buffer.byteLength(raw) });
  res.end(raw);
}

/** Whether all who are named are named inside the text, and no two in the same place of it: the one
 * rule of the document's words that its shapes don't hold. A text is as long as it is in UTF-16. */
function mentionsFit({ text, mentions = [] }) {
  let end = 0;
  return mentions.toSorted((a, b) => a.start - b.start).every(({ start, length }) => {
    const fits = start >= end;
    end = start + length;
    return fits && end <= text.length;
  });
}

/** The body as it comes. Leaving it early keeps the connection, so a refusal still arrives. */
const body = (req) => req.iterator({ destroyOnReturn: false });

async function readJson(req, most) {
  if (Number(req.headers['content-length'] ?? 0) > most) throw new Refusal(413, 'payload_too_large');
  const pieces = [];
  let size = 0;
  for await (const piece of body(req)) {
    size += piece.length;
    if (size > most) throw new Refusal(413, 'payload_too_large');
    pieces.push(piece);
  }
  try {
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(pieces)));
  } catch {
    throw badRequest();
  }
}

/** The one part asked for as `[start, stop)`; null is the whole, as for a range nobody can read. */
function partOf(headers, etag, size) {
  if ((headers['if-range'] ?? etag) !== etag) return null;
  const [, first, last] = /^bytes=(\d*)-(\d*)$/.exec(headers.range ?? '') ?? [];
  if (!first && !last) return null;
  if (!first) return [Math.max(0, size - Number(last)), size];
  if (last && Number(last) < Number(first)) return null;
  return [Number(first), last ? Math.min(Number(last) + 1, size) : size];
}

/**
 * The handler of this process's HTTP server. `callers` knows who asks; `reads` answers the
 * collections, `operations` the operations, `files()` is the custody or null while there is none;
 * `health()` the parts of the bridge's health.
 */
export function createPart({ callers, reads, operations, files, health, metrics, tracer, log }) {
  const operationBodies = bodies(DOCUMENT, '/v1/platform/operations', 'kind');
  const queryBodies = bodies(DOCUMENT, '/v1/platform/queries', 'collection');
  const unsupported = new Set(DOCUMENT.paths['/v1/platform/operations'].post['x-nora-unsupported']);

  const [{ schema: idOfRecord }] = DOCUMENT.paths['/v1/platform/operations/{id}'].get.parameters;
  const operationId = reader(idOfRecord, DOCUMENT.components.schemas);

  const failed = (outcome) => outcome === 'unavailable' || outcome === 'uncertain';

  function envelope(req, outcome, payload, source = SOURCE) {
    const away = failed(outcome);
    return { outcome, payload, when: new Date().toISOString(),
      from: { source, complete: !away, failed: away ? [source] : [] }, scope: SCOPE,
      trace: tracer ? parseTraceparent(req.headers.traceparent)?.traceId ?? null : null };
  }

  function tell(req, res, [contract, collection], outcome, payload = null, { status, headers } = {}) {
    metrics.inc('nora_api_reads_total', { contract, collection, outcome });
    sendJson(res, status ?? (failed(outcome) ? 503 : 200), envelope(req, outcome, payload), headers);
  }

  /** A read that breaks is unavailable, never empty; what broke is told by its name alone. */
  async function measured(what, read) {
    try {
      return await read();
    } catch (err) {
      if (err instanceof NoSuchThing || err instanceof Refusal) throw err;
      log(`api read failed: ${what.join(' ')} error=${err?.name || 'error'}`, 'ERROR');
      return undefined;
    }
  }

  const page = (items, next = null) => ({ items, order: 'id', next_cursor: next, complete: true });

  async function list(req, res, what, read, { limit = Infinity, cursor = null } = {}) {
    const after = cursor === null ? null : decodeCursor(cursor);
    let items;
    try {
      items = await measured(what, read);
    } catch (err) {
      if (!(err instanceof NoSuchThing)) throw err;
      return tell(req, res, what, 'nothing_found');
    }
    if (!items) return tell(req, res, what, 'unavailable');
    // A cursor names the last one told, so who joins or leaves between two pages moves nobody.
    const rest = items.filter(({ id }) => after === null || id > after).sort(byId);
    const told = rest.slice(0, limit);
    return tell(req, res, what, 'ok', page(told, rest.length > told.length ? encodeCursor(told.at(-1).id) : null));
  }

  async function query(req, res, caller) {
    const asked = await readJson(req, QUERY_BYTES);
    const read = queryBodies.get(asked?.collection);
    if (!read) throw badRequest();
    if (!caller.reads('platform', asked.collection)) throw notFound();
    const { collection, limit, cursor, ...said } = read(asked);
    if (['rooms', 'members'].includes(collection) && (said.room == null) === (said.within == null)) throw badRequest();
    return list(req, res, ['platform', collection], () => reads[collection](said), { limit, cursor });
  }

  async function submit(req, res, caller) {
    const asked = await readJson(req, OPERATION_BYTES);
    const read = operationBodies.get(asked?.kind);
    if (!read) throw badRequest();
    const op = read(asked);
    if (op.kind === 'send' && !mentionsFit(op)) throw badRequest();
    if (!caller.operates) throw notFound();
    let told;
    try {
      told = unsupported.has(op.kind) ? { outcome: 'unsupported', payload: null }
        : await operations.submit(caller, op, { parent: req.headers.traceparent ?? null });
    } catch (err) {
      // Only what stands before an act throws: once it was begun, `submit` itself answers.
      log(`api operation failed: kind=${op.kind} error=${err?.name || 'error'}`, 'ERROR');
      told = { outcome: 'unavailable', payload: null };
    }
    metrics.inc('nora_api_operations_total', { contract: 'platform', kind: op.kind, outcome: told.outcome });
    sendJson(res, failed(told.outcome) ? 503 : 200, envelope(req, told.outcome, told.payload));
  }

  async function record(req, res, caller, id) {
    const what = ['platform', 'operations'];
    const item = await measured(what, () => operations.read(caller, id));
    if (item === undefined) return tell(req, res, what, 'unavailable');
    return tell(req, res, what, item ? 'ok' : 'nothing_found', item);
  }

  async function file(req, res, key) {
    const what = ['platform', 'blobs'];
    const headers = { 'cache-control': 'no-store' };
    const held = await measured(what, async () => {
      if (!files()) throw new Error('no custody');
      return files().held(key);
    });
    if (held === undefined) return tell(req, res, what, 'unavailable', null, { headers });
    if (!held) return tell(req, res, what, 'nothing_found', null, { status: 404, headers });
    metrics.inc('nora_api_reads_total', { contract: 'platform', collection: 'blobs', outcome: 'ok' });
    const etag = `"${held.sha256}"`;
    const said = { ...FILE_HEADERS, etag };
    const known = (req.headers['if-none-match'] ?? '').split(',').map((one) => one.trim().replace(/^W\//, ''));
    if (known.includes(etag) || known.includes('*')) return res.writeHead(304, said).end();
    const part = partOf(req.headers, etag, held.size);
    const [start, stop] = part ?? [0, held.size];
    if (part && start >= held.size) return res.writeHead(416, { ...said, 'content-range': `bytes */${held.size}` }).end();
    res.writeHead(part ? 206 : 200, { ...said, 'content-type': 'application/octet-stream', 'content-length': stop - start,
      ...(part ? { 'content-range': `bytes ${start}-${stop - 1}/${held.size}` } : {}) });
    if (start === stop) return res.end();
    // The next piece is read when the caller took the last. One that breaks off ends the
    // connection, so it never looks whole.
    res.setTimeout(STALLED_MS, () => res.destroy());
    try {
      return await pipeline(held.pieces(start, stop), res);
    } catch {
      return res.destroy();
    } finally {
      res.setTimeout(0);
    }
  }

  async function take(req, res, key) {
    const promised = DIGEST.exec(req.headers['content-digest'] ?? '')?.[1];
    if (!UUID.test(key) || !promised) throw badRequest();
    const what = ['platform', 'uploads'];
    const custody = files();
    const headers = { 'cache-control': 'no-store' };
    if (!custody) return tell(req, res, what, 'unavailable', null, { headers });
    if (Number(req.headers['content-length'] ?? 0) > custody.maxBytes) throw new Refusal(413, 'payload_too_large');
    const sha256 = Buffer.from(promised, 'base64').toString('hex');
    req.setTimeout(STALLED_MS, () => req.destroy());
    let size;
    try {
      size = await custody.take(key.toLowerCase(), sha256, body(req));
    } catch (err) {
      if (err instanceof TooLarge) throw new Refusal(413, 'payload_too_large');
      if (err instanceof BrokenFile) throw new Refusal(400, 'digest_mismatch');
      if (err instanceof KeyTaken) throw new Refusal(409, 'key_taken');
      if (req.destroyed && !req.complete) return undefined; // the sender is gone: nothing is held
      log(`api upload failed: error=${err?.code || err?.name || 'error'}`, 'ERROR');
      return tell(req, res, what, 'unavailable', null, { headers });
    } finally {
      req.setTimeout(0);
    }
    return tell(req, res, what, 'ok', { key: key.toLowerCase(), hash: sha256,
      media_type: 'application/octet-stream', size, width: null, height: null }, { headers });
  }

  async function healthPart(req, res, id) {
    const what = ['system', 'health'];
    if (id === undefined) return list(req, res, what, async () => health());
    const found = await measured(what, async () => health().find((part) => part.id === id) ?? null);
    if (found === undefined) return tell(req, res, what, 'unavailable');
    return tell(req, res, what, found ? 'ok' : 'nothing_found', found);
  }

  /** What stands at the root asks for no caller and tells nothing of the account. */
  function root(path, res) {
    switch (path) {
      case '/live': sendJson(res, 200, { live: true }); return true;
      case '/ready':
        if (callers.knowsNora) sendJson(res, 200, { ready: true });
        else sendJson(res, 503, { ready: false, reason: `${RECOGNISER_ENV} is not set, so Nora cannot be told from anybody else` });
        return true;
      case '/metrics':
        res.writeHead(200, { 'content-type': 'text/plain; version=0.0.4' }).end(metrics.text());
        return true;
      default: return false;
    }
  }

  async function serve(req, res) {
    const [path, search] = req.url.split(/\?(.*)/s, 2);
    if (req.method === 'GET' && root(path, res)) return undefined;
    const said = req.headersDistinct.authorization ?? [];
    const caller = said.length === 1 ? callers.identify(said[0]) : null;
    if (!caller) throw new Refusal(401, 'unauthorized');
    const [, version, contract, collection, raw, ...more] = path.split('/');
    let id;
    try { id = raw === undefined ? undefined : decodeURIComponent(raw); } catch { throw badRequest(); }
    if (version !== 'v1' || more.length || id?.trim() === '') throw notFound();
    const route = `${req.method} /${[version, contract, collection, id === undefined ? undefined : '{id}'].filter((s) => s !== undefined).join('/')}`;
    const serves = new Map([
      ['GET /v1/contract', () => sendJson(res, 200, DOCUMENT)],
      ['GET /v1/system/health', () => healthPart(req, res)],
      ['GET /v1/system/health/{id}', () => healthPart(req, res, id)],
      ['GET /v1/platform/own-accounts', () => list(req, res, ['platform', 'own-accounts'], () => reads['own-accounts']())],
      ['POST /v1/platform/queries', () => query(req, res, caller)],
      ['POST /v1/platform/operations', () => submit(req, res, caller)],
      ['GET /v1/platform/operations/{id}', () => record(req, res, caller, operationId(id))],
      ['GET /v1/platform/blobs/{id}', () => file(req, res, id)],
      ['PUT /v1/platform/blobs/{id}', () => take(req, res, id)],
    ]).get(route);
    if (typeof serves !== 'function') throw notFound();
    // A query names its collection in its body, and an operation's record is its caller's alone.
    const byBody = ['queries', 'operations'].includes(collection);
    if (contract !== 'contract' && !caller.reads(contract, byBody ? 'own-accounts' : collection)) throw notFound();
    if (search) throw badRequest();
    // A service is nobody's client: whoever it names, it is not them.
    if ((req.method === 'PUT' || collection === 'operations') && req.method !== 'GET' && 'nora-person' in req.headers) {
      throw new Refusal(403, 'different_person');
    }
    return serves();
  }

  return async function handle(req, res) {
    try {
      await serve(req, res);
    } catch (err) {
      if (res.headersSent) return res.destroy();
      const refusal = err instanceof Malformed ? badRequest() : err;
      if (!(refusal instanceof Refusal)) log(`request failed: ${err?.name || 'error'}`, 'ERROR');
      sendJson(res, refusal.status ?? 503, { error: refusal instanceof Refusal ? refusal.message : 'unavailable' });
      req.resume(); // what is still on its way is read off, or the sender never sees the answer
    }
    return undefined;
  };
}
