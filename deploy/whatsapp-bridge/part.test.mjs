/**
 * The bridge's part of Nora's API over real HTTP: who reaches what, what a caller may send, what is
 * asked of WhatsApp, what is recorded of an act, and the files. Postgres and WhatsApp's socket are
 * doubles here.
 */
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { createHash, randomUUID } from 'node:crypto';
import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { InMemorySpanExporter } from '@opentelemetry/sdk-trace';

import { Callers, registeredIn } from './callers.js';
import { healthParts } from './health.js';
import { AttachmentStore } from './media.js';
import { Metrics } from './obs.js';
import { Operations } from './operations.js';
import { createPart } from './part.js';
import { whatsappReads } from './reads.js';
import { ActionStore } from './store.js';
import { initTracing } from './tracing.js';
import ROSTER from './testdata/roster_read.json' with { type: 'json' };
import { fakeCtx, fakePg } from './testing/fakes.mjs';

const ROOM = ROSTER.conversation_id;
const LINE = '7';
const credential = (letter) => `nora_service_${letter.repeat(43)}`;
const [NORA, PROJECTION, OPERATOR] = ['a', 'b', 'c'].map(credential);
const recogniser = (said) => `sha256:${createHash('sha256').update(said).digest('hex')}`;
const digest = (bytes) => `sha-256=:${createHash('sha256').update(bytes).digest('base64')}:`;
const whole = { id: ROOM, subject: ROSTER.subject, size: ROSTER.participants.length, participants: ROSTER.participants };

/** The door over doubles. `world` may be changed by a test while it runs. */
async function door(t, { maxBytes, tracer = null } = {}) {
  const kept = mkdtempSync(path.join(tmpdir(), 'part-'));
  const pg = fakePg();
  pg.messages.set(LINE, { id: LINE, is_nora: 1, delivery_status: 'pending', platform: 'whatsapp', conversation_id: ROOM });
  const ctx = fakeCtx();
  const world = {
    pg, ctx, kept, logs: [], asked: 0, health: () => [{ id: 'session', state: 'ok', reason: null }],
    socket: { groupMetadata: async () => { world.asked += 1; return whole; } },
    self: { accounts: ['+85290000101'], name: 'Sample' },
    store: new ActionStore(pg, { platform: 'whatsapp', accountKey: 'acct-1' }),
    files: new AttachmentStore(path.join(kept, 'files'), maxBytes ? { maxBytes } : {}),
    linkings: new Map(), begun: [],
    links: { peek: (id) => world.linkings.get(id) ?? null, ask: async (id, how) => { world.begun.push(how); return world.linkings.get(id); } },
    callers: new Callers(registeredIn({ NORA_BRIDGE_RECOGNISER: recogniser(NORA),
      NORA_BRIDGE_PROJECTION_RECOGNISER: recogniser(PROJECTION),
      NORA_BRIDGE_OPERATOR_RECOGNISER: recogniser(OPERATOR) })),
  };
  const metrics = new Metrics();
  const server = http.createServer(createPart({
    callers: world.callers, metrics, tracer, log: (line) => world.logs.push(line),
    reads: whatsappReads({ socket: () => world.socket, self: () => world.self,
      maps: () => ({ lidToPhone: ROSTER.lid_to_phone, phoneToLid: {} }) }),
    operations: new Operations({ store: () => world.store, ctx, links: world.links, metrics, tracer }),
    files: () => world.files, health: () => world.health(),
  }));
  await new Promise((resolve) => { server.listen(0, '127.0.0.1', resolve); });
  t.after(() => { server.close(); server.closeAllConnections(); rmSync(kept, { recursive: true, force: true }); });
  world.address = `http://127.0.0.1:${server.address().port}`;
  world.ask = async (method, route, told, { as = NORA, headers = {}, signal } = {}) => {
    const answer = await fetch(world.address + route, { method, signal,
      headers: { ...(as ? { authorization: `Bearer ${as}` } : {}), ...headers },
      body: told === undefined || told instanceof Uint8Array || typeof told === 'string' ? told : JSON.stringify(told) });
    const raw = Buffer.from(await answer.arrayBuffer());
    const json = answer.headers.get('content-type') === 'application/json' ? JSON.parse(raw) : null;
    return { status: answer.status, headers: answer.headers, raw, json, outcome: json?.outcome, payload: json?.payload };
  };
  world.query = (collection, said = {}, more) => world.ask('POST', '/v1/platform/queries', { collection, ...said }, more);
  world.act = (said, more) => world.ask('POST', '/v1/platform/operations',
    { id: 'a1', kind: 'send', direct: false, authority: { kind: 'live_invocation', id: LINE }, subject: ROOM, text: 'hello', ...said }, more);
  world.record = (id, more) => world.ask('GET', `/v1/platform/operations/${encodeURIComponent(id)}`, undefined, more);
  return world;
}

// -- Who reaches what ---------------------------------------------------------

test('each caller reaches its own part, and the rest does not exist for it', async (t) => {
  const { ask, query, act, record } = await door(t);
  const reach = async (as) => ({
    contract: (await ask('GET', '/v1/contract', undefined, { as })).status,
    accounts: (await ask('GET', '/v1/platform/own-accounts', undefined, { as })).status,
    rooms: (await query('rooms', { room: ROOM }, { as })).status,
    members: (await query('members', { room: ROOM }, { as })).status,
    send: (await act({}, { as })).status,
    record: (await record('a1', { as })).status,
    file: (await ask('GET', '/v1/platform/blobs/none', undefined, { as })).json.error ?? 'read',
    upload: (await ask('PUT', `/v1/platform/blobs/${randomUUID()}`, 'x', { as, headers: { 'content-digest': digest('x') } })).status,
    health: (await ask('GET', '/v1/system/health', undefined, { as })).status,
  });
  assert.deepEqual(await reach(PROJECTION), { contract: 200, accounts: 200, rooms: 200, members: 404,
    send: 404, record: 200, file: 'not_found', upload: 404, health: 404 });
  assert.deepEqual(await reach(OPERATOR), { contract: 200, accounts: 404, rooms: 404, members: 404,
    send: 404, record: 404, file: 'not_found', upload: 404, health: 200 });
  assert.deepEqual(await reach(NORA), { contract: 200, accounts: 200, rooms: 200, members: 200,
    send: 200, record: 200, file: 'read', upload: 200, health: 200 });
});

test('a caller nobody knows is told so before anything else', async (t) => {
  const { ask, asked } = await door(t);
  for (const authorization of [undefined, 'Bearer ', 'Bearer t\u00f6ken', `Basic ${NORA}`, `Bearer ${credential('z')}`]) {
    for (const route of ['/v1/platform/own-accounts', '/v1/no/such', '/v1/%zz']) {
      const answer = await ask('GET', route, undefined, { as: null, headers: authorization ? { authorization } : {} });
      assert.deepEqual([answer.status, answer.json], [401, { error: 'unauthorized' }]);
    }
  }
  assert.equal(asked, 0);
});

test('what became of an act is told to whoever asked for it, and to nobody else', async (t) => {
  const world = await door(t);
  await world.act();
  assert.equal((await world.record('a1')).payload.outcome, 'complete');
  assert.equal((await world.record('a1', { as: PROJECTION })).outcome, 'nothing_found');
});

test('a service that says it is a person is refused before anything is done', async (t) => {
  const world = await door(t);
  const answer = await world.act({}, { headers: { 'nora-person': 'somebody' } });
  assert.deepEqual([answer.status, answer.json], [403, { error: 'different_person' }]);
  assert.equal(world.pg.actions.size, 0);
});

test('a text is as long as its characters, not as its code units', async (t) => {
  const { query } = await door(t);
  assert.equal((await query('rooms', { room: '\u{1f600}'.repeat(128) })).outcome, 'nothing_found');
  assert.equal((await query('rooms', { room: '\u{1f600}'.repeat(129) })).status, 400);
});

test('what a caller may not send is a bad request, and nothing is asked or done', async (t) => {
  const world = await door(t);
  const { ask, query, act } = world;
  const answers = await Promise.all([
    query('people'), query('rooms'), query('rooms', { room: ROOM, within: 'x' }), query('members', { room: ROOM, limit: 0 }),
    query('members', { room: ROOM, cursor: 'e30' }), query('members', { room: ROOM, cursor: '!' }), query('rooms', { room: ROOM, more: 1 }),
    act({ mentions: [{ start: 3, length: 3, account: 'x' }] }), act({ mentions: [{ start: 1, length: 2, account: 'x' }, { start: 0, length: 2, account: 'y' }] }),
    act({ attachments: Array(11).fill({ key: 'a', name: 'a', media_type: 'image/png' }) }),
    act({ kind: 'delete' }), act({ text: 7 }), act({ to: ROOM }), act({ id: 'a/b' }), act({ authority: { kind: 'nobody', id: '1' } }),
    ask('POST', '/v1/platform/operations', '{'), ask('POST', '/v1/platform/operations', 'null'),
    ask('GET', '/v1/platform/own-accounts?limit=1'), ask('GET', '/v1/platform/operations/bridge-projection%2Fa1'),
    ask('GET', '/v1/platform/operations/%21'),
  ]);
  assert.deepEqual(answers.map(({ status, json }) => [status, json]), answers.map(() => [400, { error: 'bad_request' }]));
  assert.equal(world.asked, 0);
  assert.equal(world.pg.actions.size, 0);
  assert.deepEqual(world.logs, []);
});

test('a body beyond its bound is refused, also when its length is not told', async (t) => {
  const { ask, address } = await door(t);
  const long = JSON.stringify({ collection: 'rooms', room: 'x'.repeat(5000) });
  assert.deepEqual((await ask('POST', '/v1/platform/queries', long)).json, { error: 'payload_too_large' });
  const answer = await fetch(`${address}/v1/platform/queries`, { method: 'POST', duplex: 'half',
    headers: { authorization: `Bearer ${NORA}` }, body: new Blob([long]).stream() });
  assert.equal(answer.status, 413);
});

// -- What WhatsApp is asked ---------------------------------------------------

test('members are told whole, under every id each is known by', async (t) => {
  const { query } = await door(t);
  const { outcome, payload, json } = await query('members', { room: ROOM });
  assert.equal(outcome, 'ok');
  assert.deepEqual(payload.items.map(({ id, accounts }) => ({ id, accounts })),
    ROSTER.members.toSorted((a, b) => (a.id < b.id ? -1 : 1)));
  assert.deepEqual(json.from, { source: 'whatsapp-bridge', complete: true, failed: [] });
});

test('pages name the last member told, so one who leaves in between moves nobody', async (t) => {
  const world = await door(t);
  const first = await world.query('members', { room: ROOM, limit: 2 });
  world.socket.groupMetadata = async () => ({ ...whole, size: 4, participants: whole.participants.slice(1) });
  const second = await world.query('members', { room: ROOM, limit: 10, cursor: first.payload.next_cursor });
  const ids = [...first.payload.items, ...second.payload.items].map(({ id }) => id);
  assert.equal(new Set(ids).size, ids.length);
  assert.equal(second.payload.next_cursor, null);
});

test('a list that is short, empty or names somebody without an id is unavailable, never told', async (t) => {
  const world = await door(t);
  for (const found of [{ ...whole, size: 6 }, { ...whole, size: 0, participants: [] }, { ...whole, participants: undefined },
    { ...whole, participants: [...whole.participants, { id: 'somebody@bot' }], size: 6 }, null]) {
    world.socket.groupMetadata = async () => found;
    const answer = await world.query('members', { room: ROOM });
    assert.deepEqual([answer.status, answer.outcome, answer.payload], [503, 'unavailable', null]);
  }
});

test('a room WhatsApp does not know is nothing found; a WhatsApp that fails is unavailable', async (t) => {
  const world = await door(t);
  const broken = (statusCode) => async () => { throw Object.assign(new Error('+85290000101'), { output: { statusCode } }); };
  for (const [groupMetadata, outcome] of [[broken(404), 'nothing_found'], [broken(403), 'unavailable'], [broken(408), 'unavailable']]) {
    world.socket.groupMetadata = groupMetadata;
    assert.equal((await world.query('rooms', { room: ROOM })).outcome, outcome);
  }
  assert.equal((await world.query('rooms', { within: 'a-server' })).outcome, 'nothing_found');
  assert.equal((await world.query('rooms', { room: '85290000101@s.whatsapp.net' })).outcome, 'nothing_found');
  assert.equal((await world.query('activity', { kind: 'online', people: ['+85290000101'] })).outcome, 'unavailable');
  world.socket = null;
  assert.equal((await world.query('rooms', { room: ROOM })).outcome, 'unavailable');
  assert.equal((await world.ask('GET', '/v1/platform/own-accounts')).outcome, 'unavailable');
  assert.doesNotMatch(world.logs.join(), /852/);
});

test('a short drop is not what a person must mend, and a lost sign-in or a broken journal is', () => {
  const well = { signedIn: true, connected: true, broken: false, unknown: null, stale: false, handOver: {} };
  const said = (more) => healthParts({ ...well, ...more }).filter(({ state }) => state !== 'ok').map(({ id, reason }) => `${id}: ${reason}`);
  assert.deepEqual(said({}), []);
  for (const more of [{}, { unknown: 'list_unreadable' }, { stale: true }]) {
    assert.deepEqual(said({ connected: false, ...more }), ['session: reconnecting']);
  }
  assert.deepEqual(said({ signedIn: false, connected: false }), ['session: signed_out', 'sign-in: signed_out']);
  assert.deepEqual(said({ connected: false, broken: true }), ['session: reconnecting', 'capture: journal_broken']);
  assert.deepEqual(said({ unknown: 'list_unreadable' }), ['capture: list_unreadable']);
  assert.deepEqual(
    said({ stale: true, handOver: { intake_refused: 'not_signed_in', set_aside: 2, set_aside_oldest_seconds: 12.5 } }),
    ['capture: list_stale', 'hand-over: not_signed_in'],
  );
  const handOverPart = healthParts({
    ...well, handOver: { intake_refused: 'not_signed_in', set_aside: 2, set_aside_oldest_seconds: 12.5 },
  }).find(({ id }) => id === 'hand-over');
  assert.equal(handOverPart.state, 'degraded');
  assert.equal(handOverPart.set_aside, 2);
  assert.equal(handOverPart.set_aside_oldest_seconds, 12.5);
});

test('one that was never linked says it is not set up, and no fault besides', () => {
  const said = healthParts({ setUp: false, signedIn: false, connected: false, broken: false,
    unknown: 'list_unreadable', stale: true, handOver: {} });
  assert.deepEqual(said.map(({ state, reason }) => [state, reason]), [['unavailable', 'not_set_up'],
    ['unavailable', 'not_set_up'], ['ok', null], ['ok', null]]);
});

test('health is what the bridge measured; what cannot be measured is unavailable', async (t) => {
  const world = await door(t);
  assert.equal((await world.ask('GET', '/v1/system/health/session')).payload.state, 'ok');
  assert.equal((await world.ask('GET', '/v1/system/health/printer')).outcome, 'nothing_found');
  world.health = () => { throw new Error('a secret'); };
  for (const route of ['/v1/system/health', '/v1/system/health/session']) {
    const answer = await world.ask('GET', route);
    assert.deepEqual([answer.status, answer.outcome], [503, 'unavailable']);
  }
  assert.doesNotMatch(world.logs.join(), /secret/);
});

// -- What Nora does -----------------------------------------------------------

test('an act is done once and told alike however often it is asked for', async (t) => {
  const world = await door(t);
  const answers = await Promise.all([world.act(), world.act(), world.act()]);
  for (const { outcome, payload } of [...answers, await world.act(), await world.record('a1')]) {
    assert.ok(['complete', 'ok'].includes(outcome));
    assert.equal(payload.outcome, 'complete');
    assert.deepEqual(payload.messages, ['S1']);
    assert.deepEqual(payload.authority, { kind: 'live_invocation', id: LINE, generation: null });
  }
  assert.equal(world.ctx.calls.length, 1);
});

test('an act is recorded in the words its row always had, so it stays the same act', async (t) => {
  const world = await door(t);
  const target = { kind: 'group', id: ROOM, thread: '' };
  const at = Date.parse('2023-11-14T22:13:20.123Z');
  await world.act({ mentions: [{ start: 0, length: 1, account: '+85290000102', handle: 'ada' }],
    styles: [{ start: 0, length: 5, style: 'bold' }], preview: { url: 'https://example.invalid', title: 'A' },
    quote: { id: 'm1', account: '+85290000102', sent_at: new Date(at).toISOString() } });
  await world.act({ id: 'a2' });
  const authority = { kind: 'live_invocation', id: LINE };
  await world.ask('POST', '/v1/platform/operations', { id: 'a3', kind: 'react', authority, direct: false, room: ROOM,
    subject: null, account: '+85290000102', sent_at: new Date(at).toISOString(), emoji: '\u{1f44d}' });
  await world.ask('POST', '/v1/platform/operations', { id: 'a4', kind: 'poll', authority, direct: false, subject: ROOM,
    question: 'Which?', options: ['one', 'two'], multiple: true });
  assert.deepEqual([...world.pg.actions.values()].map(({ op, request }) => [op, request]), [
    ['send', { target, text: 'hello', attachments: [],
      mentions: [{ start: 0, length: 1, recipient: '+85290000102', handle: 'ada' }],
      styles: [{ start: 0, length: 5, style: 'BOLD' }],
      preview: { url: 'https://example.invalid', title: 'A', description: '', image_data_uri: null },
      quote: { ts: at, author_id: '+85290000102', platform_message_id: 'm1' } }],
    ['send', { target, text: 'hello', mentions: [], styles: [], preview: null, attachments: [], quote: null }],
    ['react', { target, emoji: '\u{1f44d}', to_author: '+85290000102', to_timestamp: at, to_message_id: '', remove: false }],
    ['poll', { target, question: 'Which?', options: ['one', 'two'], multiple: true }],
  ]);
});

test('a second request waits until the first is written down, so neither is told it is uncertain', async (t) => {
  const world = await door(t);
  const [asked, goes] = [Promise.withResolvers(), Promise.withResolvers()];
  const really = world.store.reserve.bind(world.store);
  let reserved = 0;
  world.store.reserve = async (...said) => {
    reserved += 1;
    if (reserved === 1) { asked.resolve(); await goes.promise; }
    return really(...said);
  };
  const first = world.act();
  await asked.promise;
  const second = world.act();
  await new Promise((resolve) => { setTimeout(resolve, 100); });
  assert.equal(reserved, 1);
  goes.resolve();
  const told = [(await first).outcome, (await second).outcome];
  assert.equal(told[0], 'complete');
  assert.ok(['pending', 'complete'].includes(told[1]), told[1]);
  assert.equal(world.ctx.calls.length, 1);
});

test('while an act is under way its record is pending, and it is not begun a second time', async (t) => {
  const world = await door(t);
  const [begun, ends] = [Promise.withResolvers(), Promise.withResolvers()];
  const really = world.ctx.sendWithTimeout;
  world.ctx.sendWithTimeout = async (...said) => { begun.resolve(); await ends.promise; return really(...said); };
  const first = world.act();
  await begun.promise;
  assert.equal((await world.record('a1')).payload.outcome, 'pending');
  assert.equal((await world.act()).outcome === 'complete', false);
  ends.resolve();
  assert.equal((await first).outcome, 'complete');
  assert.equal(world.ctx.calls.length, 1);
});

test('an act goes on when its caller stops waiting, and its end is recorded', async (t) => {
  const world = await door(t);
  const [begun, ends] = [Promise.withResolvers(), Promise.withResolvers()];
  const really = world.ctx.sendWithTimeout;
  world.ctx.sendWithTimeout = async (...said) => { begun.resolve(); await ends.promise; return really(...said); };
  const leaving = new AbortController();
  const left = world.act({}, { signal: leaving.signal }).catch((err) => err.name);
  await begun.promise;
  leaving.abort();
  assert.equal(await left, 'AbortError');
  assert.equal((await world.record('a1')).payload.outcome, 'pending');
  ends.resolve();
  let told;
  while ((told = (await world.record('a1')).payload).outcome === 'pending');
  assert.deepEqual([told.outcome, told.messages], ['complete', ['S1']]);
  assert.equal(world.ctx.calls.length, 1);
});

test('an act belongs to its caller\'s trace, and a trace nobody can read stops nothing', async (t) => {
  const exporter = new InMemorySpanExporter();
  const tracer = initTracing({ exporter, serviceName: 'wa-test' });
  t.after(() => tracer.shutdown().catch(() => {}));
  const world = await door(t, { tracer });
  const [trace, span] = ['4bf92f3577b34da6a3ce929d0e0e4736', '00f067aa0ba902b7'];
  const known = await world.act({}, { headers: { traceparent: `00-${trace}-${span}-01` } });
  const unread = await world.act({ id: 'a2' }, { headers: { traceparent: 'not-a-traceparent' } });
  assert.deepEqual([known.outcome, known.json.trace, unread.outcome, unread.json.trace], ['complete', trace, 'complete', null]);
  await tracer.flush();
  const [first, second] = exporter.getFinishedSpans().filter((s) => s.name === 'bridge.action.attempt');
  assert.deepEqual([first.spanContext().traceId, first.parentSpanContext.spanId, second.parentSpanContext], [trace, span, undefined]);
});

test('an act that was begun and has no end is uncertain, and is never repeated', async (t) => {
  const world = await door(t);
  await world.act();
  Object.assign(world.pg.actions.get('a1'), { state: 'started', platform_ref: null, platform_refs: null });
  const again = await world.act();
  assert.deepEqual([again.status, again.outcome, again.payload], [503, 'uncertain', null]);
  assert.equal((await world.record('a1')).payload.outcome, 'uncertain');
  assert.equal(world.ctx.calls.length, 1);
});

test('an identity that names another act is refused, also between linking and the rest', async (t) => {
  const world = await door(t);
  await world.act();
  world.linkings.set('l1', { state: 'showing', code: ['##'], at: 1790000000000 });
  for (const [said, kind] of [[{ text: 'goodbye' }, 'send'], [{ id: 'l1' }, 'send']]) {
    const { payload } = await world.act(said);
    assert.deepEqual([payload.kind, payload.outcome, payload.reason], [kind, 'rejected', 'operation_conflict']);
  }
  const relink = await world.ask('POST', '/v1/platform/operations', { id: 'a1', kind: 'relink' });
  assert.deepEqual([relink.payload.kind, relink.payload.reason], ['relink', 'operation_conflict']);
  assert.equal(world.ctx.calls.length, 1);
});

test('what WhatsApp was not asked for is refused in the contract\'s words', async (t) => {
  const world = await door(t);
  world.ctx.recentMessages.remember({ key: { id: '3EB0AAAA', remoteJid: '85290000109@s.whatsapp.net', fromMe: false } });
  world.ctx.attachments.maxBytes = 1;
  world.ctx.custody.set('a', Buffer.from('12'));
  const file = (key) => [{ key, name: 'a.png', media_type: 'image/png' }];
  for (const [id, said, reason] of [['r1', { quote: { id: '3EB0AAAA', account: '+85290000109', sent_at: '2026-12-25T00:00:00Z' } }, 'other_room'],
    ['r2', { attachments: file('gone') }, 'no_such_file'], ['r3', { attachments: file('a') }, 'files_too_large']]) {
    const { status, payload } = await world.act({ id, ...said });
    assert.deepEqual([status, payload.outcome, payload.reason], [200, 'rejected', reason]);
  }
  assert.equal(world.ctx.calls.length, 0);
});

test('a video marked as an animation plays as a GIF, and one that is not stays a video', async (t) => {
  const world = await door(t);
  world.ctx.custody.set('v', Buffer.from('mp4')).set('p', Buffer.from('png'));
  const send = (id, file) => world.act({ id, attachments: [{ name: 'a.mp4', ...file }] });
  const video = { key: 'v', media_type: 'video/mp4' };
  assert.equal((await send('g1', { ...video, animated: true })).outcome, 'complete');
  assert.equal((await send('g2', video)).outcome, 'complete');
  assert.deepEqual(world.ctx.calls.map((c) => c[2].gifPlayback), [true, undefined]);
  // A row says the new word only where it is meant, so an act recorded before stays the same act.
  assert.deepEqual(['g1', 'g2'].map((id) => world.pg.actions.get(id).request.attachments[0]), [
    { key: 'v', file_name: 'a.mp4', media_type: 'video/mp4', animated: true },
    { key: 'v', file_name: 'a.mp4', media_type: 'video/mp4' }]);
  assert.equal((await send('g3', { key: 'p', media_type: 'image/png', animated: true })).payload.outcome, 'rejected');
  assert.equal(world.ctx.calls.length, 2);
});

test('an act nobody was entitled to is denied and leaves no record', async (t) => {
  const world = await door(t);
  const { status, payload } = await world.act({ authority: { kind: 'live_invocation', id: '8' } });
  assert.deepEqual([status, payload.outcome, payload.reason], [200, 'denied', 'not_authorised']);
  assert.equal((await world.record('a1')).outcome, 'nothing_found');
  assert.equal(world.ctx.calls.length, 0);
});

test('a kind WhatsApp has not is unsupported, and is not recorded', async (t) => {
  const world = await door(t);
  const { status, outcome } = await world.ask('POST', '/v1/platform/operations', { id: 'w1', kind: 'withdraw',
    authority: { kind: 'live_invocation', id: LINE }, direct: false, room: ROOM, subject: '3EB0AAAA',
    account: '+85290000101', sent_at: '2026-12-25T00:00:00Z' });
  assert.deepEqual([status, outcome], [200, 'unsupported']);
  assert.equal(world.pg.actions.size, 0);
});

test('without its ledger the bridge does nothing and says so', async (t) => {
  const world = await door(t);
  world.store = null;
  const { status, outcome } = await world.act();
  assert.deepEqual([status, outcome], [503, 'unavailable']);
  assert.equal((await world.record('a1')).outcome, 'unavailable');
  assert.equal(world.ctx.calls.length, 0);
});

test('a receipt the bridge sent by itself is nobody\'s operation', async (t) => {
  const world = await door(t);
  await world.act();
  world.pg.actions.get('a1').owner_kind = 'event_receipt';
  assert.equal((await world.record('a1')).outcome, 'nothing_found');
});

test('linking is told in the words of the contract', async (t) => {
  const world = await door(t);
  const at = Date.parse('2026-12-25T00:00:00Z');
  for (const [state, outcome, reason, linking] of [
    ['showing', 'pending', null, { state: 'showing', code: ['##'] }], ['linked', 'complete', null, null],
    ['other_number', 'rejected', 'other_number', null], ['working', 'rejected', 'working', null],
  ]) {
    world.linkings.set('l1', { state, code: state === 'showing' ? ['##'] : null, at });
    const { payload } = await world.ask('POST', '/v1/platform/operations', { id: 'l1', kind: 'relink' });
    assert.deepEqual([payload.outcome, payload.reason, payload.linking], [outcome, reason, linking]);
    assert.deepEqual((await world.record('l1')).payload, payload);
  }
  // Only the word itself says that it is the first.
  assert.ok(world.begun.length > 0 && world.begun.every(({ first }) => first === false));
  await world.ask('POST', '/v1/platform/operations', { id: 'l1', kind: 'relink', first: true });
  assert.deepEqual(world.begun.at(-1), { first: true });
  world.linkings.set('l1', { state: 'uncertain', code: null, at });
  assert.equal((await world.ask('POST', '/v1/platform/operations', { id: 'l1', kind: 'relink' })).outcome, 'uncertain');
  assert.doesNotMatch(world.logs.join(), /##/);
});

// -- Files --------------------------------------------------------------------

const put = (world, key, bytes, promised = bytes) => world.ask('PUT', `/v1/platform/blobs/${key}`, bytes,
  { headers: { 'content-digest': digest(promised) } });

test('a file is held whole or not at all, and its key names it for good', async (t) => {
  const world = await door(t, { maxBytes: 4_000_000 });
  const [key, bytes] = [randomUUID(), Buffer.alloc(3_000_000, 'nora')];
  assert.deepEqual((await put(world, key, bytes)).payload, { key, size: bytes.length, width: null, height: null,
    hash: createHash('sha256').update(bytes).digest('hex'), media_type: 'application/octet-stream' });
  assert.equal((await put(world, key, bytes)).outcome, 'ok');
  assert.deepEqual((await put(world, key, 'other')).json, { error: 'key_taken' });
  assert.deepEqual((await put(world, randomUUID(), 'came', 'promised')).json, { error: 'digest_mismatch' });
  assert.equal((await put(world, randomUUID(), Buffer.alloc(4_000_001))).status, 413);
  assert.equal((await put(world, 'not-a-uuid', 'x')).status, 400);
  assert.equal((await world.ask('PUT', `/v1/platform/blobs/${randomUUID()}`, 'x')).status, 400);
  assert.deepEqual(readdirSync(world.files.dir), [key]);
  const read = await world.ask('GET', `/v1/platform/blobs/${key}`);
  assert.ok(read.raw.equals(bytes));
});

test('a part of a file is told as a part; one beyond its end is refused', async (t) => {
  const world = await door(t);
  writeFileSync(path.join(world.files.dir, 'a1b2'), '0123456789');
  const read = (headers) => world.ask('GET', '/v1/platform/blobs/a1b2', undefined, { headers });
  const etag = (await read({})).headers.get('etag');
  for (const [headers, status, said, range] of [
    [{ range: 'bytes=2-4' }, 206, '234', 'bytes 2-4/10'], [{ range: 'bytes=-3' }, 206, '789', 'bytes 7-9/10'],
    [{ range: 'bytes=8-99' }, 206, '89', 'bytes 8-9/10'], [{ range: 'bytes=10-' }, 416, '', 'bytes */10'],
    [{ range: 'bytes=4-2' }, 200, '0123456789', null], [{ range: 'bytes=2-4', 'if-range': '"old"' }, 200, '0123456789', null],
    [{ 'if-none-match': etag }, 304, '', null],
  ]) {
    const answer = await read(headers);
    assert.deepEqual([answer.status, answer.raw.toString(), answer.headers.get('content-range')], [status, said, range]);
  }
});

test('a key that names a place outside the custody finds nothing', async (t) => {
  const world = await door(t);
  writeFileSync(path.join(world.kept, 'secret'), 'a secret');
  mkdirSync(path.join(world.files.dir, 'folder'));
  for (const key of ['..%2Fsecret', '%2e%2e%2fsecret', 'a1b2%23part', '.%2F..%2Fsecret', '%2e', 'folder']) {
    assert.equal((await world.ask('GET', `/v1/platform/blobs/${key}`)).status, 404);
  }
});

test('an upload that breaks off leaves nothing', async (t) => {
  const world = await door(t);
  const key = randomUUID();
  const req = http.request(`${world.address}/v1/platform/blobs/${key}`, { method: 'PUT', headers: {
    authorization: `Bearer ${NORA}`, 'content-digest': digest('whole'), 'content-length': 5 } });
  req.on('error', () => {});
  req.write('who');
  const until = async (test_) => { while (!test_()) await new Promise((resolve) => { setTimeout(resolve, 5); }); };
  await until(() => readdirSync(world.files.dir).length === 1);
  req.destroy();
  await until(() => readdirSync(world.files.dir).length === 0);
  assert.equal((await world.ask('GET', `/v1/platform/blobs/${key}`)).status, 404);
});
