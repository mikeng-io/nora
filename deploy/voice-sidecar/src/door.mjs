// This process's part of Nora's API over HTTP (docs/design/api/conventions.md): who asks comes
// first, then the route, then the body, each bounded. What a route answers is given to it.

import http from 'node:http';
import { DOCUMENT, isOperation, isOperationId } from './contract.mjs';

const SOURCE = 'voice-controller';
// One spoken reply in base64 and what is around it, as nora/voice/adapters/contract.py says it.
const MAX_BODY_BYTES = 4 * Math.ceil((8 * 1024 * 1024) / 3) + 64 * 1024;
// The whole body's: a slow-drip upload would otherwise hold its socket until the peer gave up.
const BODY_TIMEOUT_MS = 15 * 1000;
const MAX_CONNECTIONS = 64;
const OPERATIONS = '/v1/voice/operations';
const NOT_DONE = new Set(['unavailable', 'uncertain']);

// Resolves { raw } or { refused: status }. Nothing past the limit or the deadline is read.
function readBody(req, limit, timeoutMs) {
  return new Promise((resolve) => {
    const chunks = [];
    let size = 0;
    const done = (result) => {
      clearTimeout(timer);
      req.off('data', onData);
      resolve(result);
    };
    const timer = setTimeout(() => {
      req.pause();
      done({ refused: 400 });
    }, timeoutMs);
    const onData = (chunk) => {
      size += chunk.length;
      if (size > limit) {
        req.pause();
        return done({ refused: 413 });
      }
      chunks.push(chunk);
    };
    req.on('data', onData);
    req.once('end', () => done({ raw: Buffer.concat(chunks).toString('utf8') }));
    req.once('error', () => done({ refused: 400 }));
    req.once('close', () => done({ refused: 400 }));
  });
}

/**
 * `identify(header)` knows the caller. `connections()` and `health()` are the lists, `submit(caller,
 * body)` and `recorded(caller, id)` the operations, `ready()` null or why not, `metrics()` the text.
 */
export function createDoor({
  identify, connections, health, submit, recorded, ready, metrics, log = () => {},
  maxBodyBytes = MAX_BODY_BYTES, bodyTimeoutMs = BODY_TIMEOUT_MS, maxConnections = MAX_CONNECTIONS,
}) {
  function send(res, status, body) {
    if (res.headersSent || res.destroyed) return;
    const said = JSON.stringify(body);
    res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(said), 'cache-control': 'no-store' });
    res.end(said);
  }

  // Answers and closes without reading the rest: draining would let a caller stream bytes for ever
  // into a listener that holds them only to discard them.
  function closeUnread(req, res, status, error) {
    req.pause();
    res.once('finish', () => req.socket.destroySoon());
    res.setHeader('connection', 'close');
    send(res, status, { error });
  }

  function envelope(outcome, payload) {
    const away = NOT_DONE.has(outcome);
    return {
      outcome,
      payload: away ? null : payload,
      when: new Date().toISOString(),
      from: { source: SOURCE, complete: !away, failed: away ? [SOURCE] : [] },
      scope: { kind: 'installation' },
      trace: null,
    };
  }
  const answer = (res, outcome, payload) => send(res, NOT_DONE.has(outcome) ? 503 : 200, envelope(outcome, payload));
  const found = (res, item) => (item ? answer(res, 'ok', item) : answer(res, 'nothing_found', null));

  function list(res, items) {
    const sorted = [...items].sort((a, b) => (a.id < b.id ? -1 : 1));
    answer(res, 'ok', { items: sorted, order: 'id', next_cursor: null, complete: true });
  }

  const reads = (caller, name) => caller.collections === null || caller.collections.has(name);
  const does = (caller, kind) => caller.kinds === null || caller.kinds.has(`voice.${kind}`);

  async function operation(req, res, caller) {
    const read = await readBody(req, maxBodyBytes, bodyTimeoutMs);
    if (read.refused) {
      return closeUnread(req, res, read.refused, read.refused === 413 ? 'payload_too_large' : 'bad_request');
    }
    let body;
    try {
      body = JSON.parse(read.raw);
    } catch {
      body = null;
    }
    if (!isOperation(body)) return send(res, 400, { error: 'bad_request' });
    if (!does(caller, body.kind)) return send(res, 404, { error: 'not_found' });
    const { outcome, item } = await submit(caller.name, body);
    return answer(res, outcome, item);
  }

  // The routes of the document. `undefined` is a route that is not there, for this caller at least.
  function route(req, res, caller, path) {
    if (req.method === 'POST') return path === OPERATIONS && caller.service ? () => operation(req, res, caller) : undefined;
    if (req.method !== 'GET') return undefined;
    if (path === '/v1/contract') return () => send(res, 200, DOCUMENT);
    const [name, id, ...more] = path.split('/').slice(3);
    if (id === '' || more.length) return undefined;
    if (path.startsWith('/v1/system/') && name === 'health' && reads(caller, 'system.health')) {
      return () => (id === undefined ? list(res, health()) : found(res, health().find((part) => part.id === id)));
    }
    if (!path.startsWith('/v1/voice/') || !caller.service) return undefined;
    if (name === 'connections' && id === undefined && reads(caller, 'voice.connections')) return () => list(res, connections());
    if (name === 'operations' && id !== undefined) {
      return () => (isOperationId(id) ? found(res, recorded(caller.name, id)) : send(res, 400, { error: 'bad_request' }));
    }
    return undefined;
  }

  const server = http.createServer((req, res) => {
    const [path, query] = String(req.url).split('?');
    if (req.method === 'GET' || req.method === 'HEAD') {
      if (path === '/live') return send(res, 200, { live: true });
      if (path === '/ready') {
        const reason = ready();
        return reason ? send(res, 503, { ready: false, reason }) : send(res, 200, { ready: true });
      }
      if (path === '/metrics') {
        res.writeHead(200, { 'content-type': 'text/plain; version=0.0.4' });
        return res.end(metrics());
      }
    }
    // Before the route and before any body is read: a stranger is told one thing, whatever it asks.
    // Node keeps the first of two credentials, so with two of them it is nobody.
    const [credential, ...others] = req.headersDistinct.authorization ?? [];
    const caller = others.length ? null : identify(credential);
    if (!caller) return closeUnread(req, res, 401, 'unauthorized');
    let handle;
    try {
      handle = route(req, res, caller, decodeURIComponent(path));
    } catch {
      return closeUnread(req, res, 400, 'bad_request');
    }
    if (!handle) return closeUnread(req, res, 404, 'not_found');
    if (query !== undefined) return closeUnread(req, res, 400, 'bad_request');
    Promise.resolve().then(handle).catch((err) => {
      log('error', { event: 'request_error', error: String(err?.message ?? err) });
      send(res, 503, envelope('unavailable', null));
    });
  });

  // One that dies on the way, or is no HTTP at all, never reaches the handler above.
  server.on('clientError', (err, socket) => {
    log('error', { event: 'client_error', error: String(err?.code ?? err?.message ?? err) });
    if (!socket.writable) return socket.destroy();
    const body = JSON.stringify({ error: 'bad_request' });
    socket.end(`HTTP/1.1 400 Bad Request\r\ncontent-type: application/json\r\nconnection: close\r\ncontent-length: ${Buffer.byteLength(body)}\r\n\r\n${body}`);
  });
  server.maxConnections = maxConnections;
  return server;
}
