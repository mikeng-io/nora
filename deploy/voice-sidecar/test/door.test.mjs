// The door of the process: who asks comes first, every body is bounded, and what it serves is what
// its committed document says.
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import net from 'node:net';

import { createCallers } from '../src/auth.mjs';
import { DOCUMENT } from '../src/contract.mjs';
import { GUILD, issue, makeHarness, NARROW, OPERATOR, OWNER } from './helpers.mjs';

// Raw HTTP over a socket, for the cases fetch will not produce (an unread body,
// a body that never finishes). Resolves with everything received before close.
function rawExchange(port, head, body = '', { after = 0 } = {}) {
  return new Promise((resolve, reject) => {
    const socket = net.connect({ host: '127.0.0.1', port }, () => {
      socket.write(head + body);
    });
    let data = '';
    socket.on('data', (chunk) => {
      data += chunk.toString();
    });
    socket.on('close', () => resolve({ data, closed: true }));
    socket.on('error', (err) => {
      if (err.code === 'ECONNRESET' || err.code === 'EPIPE') resolve({ data, closed: true });
      else reject(err);
    });
    if (after) setTimeout(() => { resolve({ data, closed: false }); socket.destroy(); }, after).unref();
  });
}

const ROUTES = [['GET', '/v1/contract'], ['GET', '/v1/system/health'], ['GET', '/v1/voice/connections'],
  ['POST', '/v1/voice/operations'], ['GET', '/v1/voice/operations/x'], ['GET', '/v1/nothing'], ['POST', '/voice/join']];
const headOf = (length, credential = OWNER.credential) => [
  'POST /v1/voice/operations HTTP/1.1', 'host: x', `authorization: Bearer ${credential}`,
  'content-type: application/json', `content-length: ${length}`, 'connection: keep-alive', '', ''].join('\r\n');

test('a stranger is told one thing, whatever it asks, and does nothing', async () => {
  const h = await makeHarness();
  for (const credential of [null, 'test', issue('somebody else').credential, OWNER.recogniser, 'nora_service_é']) {
    for (const [method, path] of ROUTES) {
      const { data } = await rawExchange(h.port, [`${method} ${path} HTTP/1.1`, 'host: x',
        ...(credential ? [`authorization: Bearer ${credential}`] : []), 'content-length: 0', 'connection: close', '', ''].join('\r\n'));
      assert.match(data, /^HTTP\/1\.1 401 /, `${method} ${path}`);
      assert.match(data, /\{"error":"unauthorized"\}$/);
    }
  }
  assert.deepEqual(h.joinCalls, []);
  await h.close();
});

test('two credentials at once are nobody, whichever comes first', async () => {
  const h = await makeHarness();
  const [hers, made] = [OWNER.credential, 'made-up'].map((one) => `authorization: Bearer ${one}`);
  for (const both of [[hers, made], [made, hers], [hers, hers]]) {
    const { data } = await rawExchange(h.port, ['GET /v1/voice/connections HTTP/1.1', 'host: x', ...both, 'connection: close', '', ''].join('\r\n'));
    assert.match(data, /^HTTP\/1\.1 401 /);
  }
  await h.close();
});

test('liveness, readiness and metrics ask for nobody', async () => {
  const missing = { reason: null };
  const h = await makeHarness({ doorOptions: { ready: () => missing.reason, metrics: () => 'a_number 1\n' } });
  const plain = { credential: null };
  assert.deepEqual(await h.ask('GET', '/live', plain), { status: 200, body: { live: true } });
  assert.deepEqual(await h.ask('GET', '/ready', plain), { status: 200, body: { ready: true } });
  missing.reason = 'A_SETTING is not set';
  assert.deepEqual(await h.ask('GET', '/ready', plain), { status: 503, body: { ready: false, reason: 'A_SETTING is not set' } });
  assert.equal(await (await fetch(`http://127.0.0.1:${h.port}/metrics`)).text(), 'a_number 1\n');
  await h.close();
});

test('a caller reaches what it is registered for, and the rest is not there', async () => {
  const h = await makeHarness();
  const status = async (method, path, credential, body) => (await h.ask(method, path, { credential, body })).status;
  assert.equal(await status('GET', '/v1/voice/connections', NARROW.credential), 200);
  assert.equal(await status('GET', '/v1/system/health', NARROW.credential), 404);
  assert.equal((await h.send('join', { room: 'c1' }, NARROW.credential)).status, 404);
  assert.equal(await status('GET', '/v1/system/health', OPERATOR.credential), 200);
  assert.equal(await status('GET', '/v1/voice/connections', OPERATOR.credential), 404);
  assert.deepEqual(h.joinCalls, []);
  await h.close();
});

test('it serves the document that is committed, and no route besides', async () => {
  const h = await makeHarness();
  assert.deepEqual((await h.ask('GET', '/v1/contract')).body, DOCUMENT);
  for (const [method, path] of [['GET', '/v1/voice/lists'], ['DELETE', '/v1/voice/connections'], ['GET', '/v1/voice/operations'],
    ['GET', '/v1/voice/connections/1'], ['POST', '/voice/join'], ['GET', '/health'], ['GET', '/voice/status']]) {
    assert.deepEqual(await h.ask(method, path), { status: 404, body: { error: 'not_found' } }, `${method} ${path}`);
  }
  assert.equal((await h.ask('GET', `/v1/voice/connections?guild=${GUILD}`)).status, 400);
  assert.equal((await h.ask('GET', '/v1/voice/%zz')).status, 400);
  await h.close();
});

test('a body that is not an operation of the document is refused, and the door goes on', async () => {
  const h = await makeHarness();
  const { run } = await h.connection();
  const good = { id: 'a', kind: 'set_volume', subject: GUILD, run, percent: 50 };
  const without = (name) => Object.fromEntries(Object.entries(good).filter(([key]) => key !== name));
  for (const body of [null, [], 'text', {}, { ...good, kind: 'add' }, { ...good, kind: 'constructor' }, { ...good, more: 1 },
    without('run'), without('id'), { ...good, percent: 201 }, { ...good, percent: 1.5 }, { ...good, percent: '50' },
    { ...good, id: 'a b' }, { ...good, id: '' }, { ...good, id: 'x'.repeat(129) }, { ...good, subject: null }]) {
    assert.deepEqual(await h.ask('POST', '/v1/voice/operations', { body }), { status: 400, body: { error: 'bad_request' } }, JSON.stringify(body));
  }
  assert.equal((await h.ask('POST', '/v1/voice/operations', { raw: '{' })).status, 400);
  assert.equal((await h.ask('POST', '/v1/voice/operations', { body: good })).body.payload.reason, 'not_connected');
  await h.close();
});

test('an over-limit body is answered 413 and the connection closed without reading the rest', async () => {
  const h = await makeHarness({ doorOptions: { maxBodyBytes: 64 * 1024 } });
  // Only the first slice is sent: a server that drains would sit waiting for the other 10 MB.
  const { data, closed } = await rawExchange(h.port, headOf(10_000_000), 'x'.repeat(70 * 1024), { after: 10_000 });
  assert.match(data, /^HTTP\/1\.1 413 /);
  assert.match(data, /payload_too_large/);
  assert.match(data, /connection: close/i);
  assert.equal(closed, true);
  await h.close();
});

test('a body that never finishes is cut by its deadline', { timeout: 20_000 }, async () => {
  const h = await makeHarness({ doorOptions: { bodyTimeoutMs: 200 } });
  const started = Date.now();
  const { closed } = await rawExchange(h.port, headOf(100), '{"id"', { after: 10_000 });
  assert.equal(closed, true, 'the stalled request is closed by the server');
  assert.ok(Date.now() - started < 8000, 'at the deadline, not after a socket timeout');
  await h.close();
});

test('the listener refuses connections beyond its limit', { timeout: 5000 }, async () => {
  const h = await makeHarness({ doorOptions: { maxConnections: 1 } });
  const holder = net.connect({ host: '127.0.0.1', port: h.port });
  await new Promise((resolve) => holder.once('connect', resolve));
  const { closed } = await rawExchange(h.port, '', '', { after: 500 });
  assert.equal(closed, true, 'the second connection is closed by the listener');
  holder.destroy();
  await h.close();
});

test('what recognises a caller has one form, and no two callers share one', () => {
  const one = { name: 'a', recogniser: OWNER.recogniser };
  assert.throws(() => createCallers([{ name: 'a', recogniser: OWNER.credential }]), /recogniser of a/);
  assert.throws(() => createCallers([one, { ...one, name: 'b' }]), /share one credential/);
  assert.equal(createCallers([])(`Bearer ${OWNER.credential}`), null);
});
