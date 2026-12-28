import { randomUUID } from 'node:crypto';
const generatedChallenge0 = randomUUID();
const generatedChallenge1 = randomUUID();
const generatedChallenge2 = randomUUID();
const generatedChallenge3 = randomUUID();
/**
 * /v1 surface tests: media custody, bridge_action reservation semantics
 * (fake pg that behaves like Postgres, including conflict rows), the
 * reserve→fence→execute→record pipeline, Baileys payload shapes, and the
 * capture pipeline end to end with fake Redis.
 *
 * Run: node --test v1.test.mjs
 */
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { AttachmentStore, validAttachmentKey } from './media.js';
import { ActionStore, requestHash } from './store.js';
import { ActionRejected, executors, recipientToJid, runAction } from './actions.js';
import { createPipeline } from './pipeline.js';
import { Projection } from './projection.js';
import { Journal } from './journal.js';
import { StreamProducer } from './queue.js';
import { Metrics } from './obs.js';
import { REQ, fakeCtx, fakePg, workRow } from './testing/fakes.mjs';

const tmpDir = () => mkdtempSync(path.join(tmpdir(), 'wa-bridge-'));

// -- attachment custody ---------------------------------------------------------

test('attachment keys reject traversal and non-charset forms', () => {
  assert.equal(validAttachmentKey('out-act-1-0'), true);
  assert.equal(validAttachmentKey('a'.repeat(128)), true);
  assert.equal(validAttachmentKey('../secret'), false);
  assert.equal(validAttachmentKey('a/b'), false);
  assert.equal(validAttachmentKey('..'), false);
  assert.equal(validAttachmentKey('x'.repeat(129)), false);
});

test('custody is immutable: same bytes idempotent, different bytes refused', () => {
  const dir = tmpDir();
  try {
    const s = new AttachmentStore(dir);
    assert.equal(s.put('k1', Buffer.from('abc')), 'created');
    assert.equal(s.put('k1', Buffer.from('abc')), 'identical');
    assert.equal(s.put('k1', Buffer.from('xyz')), 'conflict');
    assert.deepEqual(s.read('k1'), Buffer.from('abc'));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('reads never join untrusted path segments', () => {
  const dir = tmpDir();
  try {
    const s = new AttachmentStore(dir);
    assert.equal(s.read('../../etc/passwd'), null);
    assert.equal(s.read('..'), null);
    assert.throws(() => s.put('../x', Buffer.alloc(1)), /invalid attachment key/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('inbound custody keys are sha256[:32] content addresses', () => {
  const dir = tmpDir();
  try {
    const s = new AttachmentStore(dir);
    const { key, size } = s.putInbound(Buffer.from('media-bytes'));
    assert.match(key, /^[0-9a-f]{32}$/);
    assert.equal(size, 11);
    assert.ok(existsSync(path.join(dir, key)));
    // A second identical blob dedupes to the same key.
    assert.equal(s.putInbound(Buffer.from('media-bytes')).key, key);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('only a file is a key, and what was left half taken in goes at the start', () => {
  const dir = tmpDir();
  writeFileSync(path.join(dir, 'whole'), 'a');
  writeFileSync(path.join(dir, `whole#1-abc`), 'b');
  mkdirSync(path.join(dir, 'folder'));
  const store = new AttachmentStore(dir);
  assert.deepEqual([store.has('whole'), store.has('.'), store.has('folder')], [true, false, false]);
  assert.deepEqual(readdirSync(dir).sort(), ['folder', 'whole']);
});

test('oversized inbound/outbound bodies are refused', () => {
  const dir = tmpDir();
  try {
    const s = new AttachmentStore(dir, { maxBytes: 8 });
    assert.throws(() => s.put('big', Buffer.alloc(9)), /over bound/);
    assert.throws(() => s.putInbound(Buffer.alloc(9)), /over bound/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

// -- bridge_action store -------------------------------------------------------------

test('reserve: fresh id executes, same request replays, different request conflicts', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'acct-1' });
  pg.works.set('1', workRow(3, { accountKey: 'acct-1' }));
  const owner = { kind: 'work', id: 'w-1', generation: 3 };

  const v1 = await store.reserve({ actionId: 'a1', owner, op: 'send', request: REQ });
  assert.equal(v1.verdict, 'execute');
  assert.equal(pg.actions.get('a1').state, 'started');   // may-have-happened marker

  const v2 = await store.reserve({ actionId: 'a1', owner, op: 'send', request: REQ });
  assert.equal(v2.verdict, 'replay');
  assert.equal(v2.row.state, 'started');                // NEVER re-executed

  const v3 = await store.reserve({ actionId: 'a1', owner, op: 'send', request: { ...REQ, text: 'different' } });
  assert.equal(v3.verdict, 'conflict');
});

test('reserve: identical request under a DIFFERENT immutable context conflicts', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'acct-1',
    receiptIntents: () => new Set(['e1', 'e2']) });
  const owner = { kind: 'event_receipt', id: 'e1', generation: null };
  await store.reserve({ actionId: 'a2', owner, op: 'send', request: REQ });
  // Same action_id, same request bytes, different op → NOT a replay.
  const v = await store.reserve({ actionId: 'a2', owner, op: 'typing', request: REQ });
  assert.equal(v.verdict, 'conflict');
  const v2 = await store.reserve({ actionId: 'a2',
    owner: { ...owner, id: 'e2' }, op: 'send', request: REQ });
  assert.equal(v2.verdict, 'conflict');
});

test('work fence is inside reserve: a stale generation is denied and nothing is written', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.works.set('1', workRow(5));                         // claimer bumped to 5
  const v = await store.reserve({ actionId: 'a3',
    owner: { kind: 'work', id: 'w-1', generation: 3 }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'denied');
  assert.equal(pg.actions.size, 0);
});

test('what was done stands when its work is claimed anew or has ended', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.works.set('1', workRow(3));
  const asked = { actionId: 'w1:send:0', op: 'send', request: REQ };
  await store.reserve({ ...asked, owner: { kind: 'work', id: 'w-1', generation: 3 } });
  await store.finish('w1:send:0', 'confirmed', { platformRef: 'S1' });
  pg.works.set('1', workRow(4));
  const claimed = await store.reserve({ ...asked, owner: { kind: 'work', id: 'w-1', generation: 4 } });
  pg.works.set('1', { ...workRow(4), state: 'done' });
  const ended = await store.reserve({ ...asked, owner: { kind: 'work', id: 'w-1', generation: 4 } });
  assert.deepEqual([claimed, ended].map((v) => [v.verdict, v.row?.state]), [['replay', 'confirmed'], ['replay', 'confirmed']]);
});

test('work owner not in running state is fenced', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.works.set('1', { ...workRow(3), state: 'pending' });
  const v = await store.reserve({ actionId: 'a4',
    owner: { kind: 'work', id: 'w-1', generation: 3 }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'denied');
});

test('work target mismatch fences — the action cannot leave its work context', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.works.set('1', workRow(3, { conversationId: 'OTHER@g.us' }));
  const v = await store.reserve({ actionId: 'a5',
    owner: { kind: 'work', id: 'w-1', generation: 3 }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'denied');
});

test('unmappable work owner id fences honestly', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const v = await store.reserve({ actionId: 'a6',
    owner: { kind: 'work', id: 'not-a-work-id', generation: 1 }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'denied');
});

test('a lease-dead running work owner is fenced — the sweep need not have run', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.works.set('1', { ...workRow(3), lease_live: false });
  const v = await store.reserve({ actionId: 'a7',
    owner: { kind: 'work', id: 'w-1', generation: 3 }, op: 'send', request: REQ });
  assert.deepEqual(v, { verdict: 'denied', reason: 'lease_expired' });
});

test('event_receipt needs a JOURNALED intent — a minted id denies, a terminal event revokes', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a',
    receiptIntents: () => new Set(['v1:abc']) });
  // No journaled intent for 'ghost' — an HTTP caller cannot mint authority.
  const ghost = await store.reserve({ actionId: 'er-1',
    owner: { kind: 'event_receipt', id: 'ghost', generation: null }, op: 'react', request: REQ });
  assert.deepEqual(ghost, { verdict: 'denied', reason: 'no_journaled_receipt_intent' });
  // A real intent executes…
  const ok = await store.reserve({ actionId: 'er-2',
    owner: { kind: 'event_receipt', id: 'v1:abc', generation: null }, op: 'react', request: REQ });
  assert.equal(ok.verdict, 'execute');
  // …until a later-phase event row closes — revocation wins over the intent.
  pg.events.set('v1:abc', { state: 'done', platform: 'whatsapp', account_key: 'a' });
  const dead = await store.reserve({ actionId: 'er-3',
    owner: { kind: 'event_receipt', id: 'v1:abc', generation: null }, op: 'react', request: REQ });
  assert.deepEqual(dead, { verdict: 'denied', reason: 'receipt_event_terminal' });
});

test('event_receipt without an intents collaborator denies, never fabricates', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const v = await store.reserve({ actionId: 'er-4',
    owner: { kind: 'event_receipt', id: 'v1:abc', generation: null }, op: 'react', request: REQ });
  assert.deepEqual(v, { verdict: 'denied', reason: 'no_journaled_receipt_intent' });
});

const CID = generatedChallenge0;

test('otp_challenge binds the real challenge row and the pending outbound row', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  // The app-side seam: live challenge + committed pending outbound row
  // tagged `otp-{id}` — the action's message_id links them.
  pg.otps.set(CID, { platform: 'whatsapp', expired: false });
  pg.messages.set(41, { id: 41, is_nora: 1, delivery_status: 'pending',
    platform: 'whatsapp', conversation_id: REQ.target.id, tag_id: `otp-${CID}` });
  const v = await store.reserve({ actionId: 'otp-1',
    owner: { kind: 'otp_challenge', id: CID, generation: null }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'execute');
  assert.equal(pg.actions.get('otp-1').message_id, 41);
});

test('otp_challenge deny matrix: malformed, expired, foreign, missing pending row, no code', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const cases = [
    ['malformed', { kind: 'otp_challenge', id: 'not-a-uuid', generation: null }],
    ['expired', { kind: 'otp_challenge', id: CID, generation: null }],
    ['foreign platform', { kind: 'otp_challenge', id: CID, generation: null }],
    ['no pending outbound', { kind: 'otp_challenge', id: CID, generation: null }],
    ['no code yet', { kind: 'otp_challenge', id: generatedChallenge3, generation: null }],
  ];
  pg.otps.set(generatedChallenge3, { platform: 'whatsapp', expired: false, coded: false });
  pg.messages.set(43, { id: 43, is_nora: 1, delivery_status: 'pending',
    platform: 'whatsapp', conversation_id: REQ.target.id, tag_id: `otp-${generatedChallenge3}` });
  pg.otps.set(CID, { platform: 'whatsapp', expired: true });
  cases[1][1].id = CID;
  pg.otps.set(generatedChallenge1, { platform: 'discord', expired: false });
  cases[2][1].id = generatedChallenge1;
  pg.otps.set(generatedChallenge2, { platform: 'whatsapp', expired: false });
  cases[3][1].id = generatedChallenge2;
  for (const [i, [name, owner]] of cases.entries()) {
    const v = await store.reserve({ actionId: `otp-d-${i}`, owner, op: 'send', request: REQ });
    assert.equal(v.verdict, 'denied', name);
  }
});

test('an otp_challenge send rests REDACTED, and its hash gives no code back', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.otps.set(CID, { platform: 'whatsapp', expired: false });
  pg.messages.set(41, { id: 41, is_nora: 1, delivery_status: 'pending',
    platform: 'whatsapp', conversation_id: REQ.target.id, tag_id: `otp-${CID}` });
  const owner = { kind: 'otp_challenge', id: CID, generation: null };
  await store.reserve({ actionId: 'otp-red',
    owner, op: 'send', request: { ...REQ, text: 'code 123456' } });
  // What rests is the redacted form — the live code never lands in JSONB.
  const row = pg.actions.get('otp-red');
  assert.equal(row.request.text, '[redacted]');
  // The hash is over the redacted form, so trying every code finds none.
  assert.equal(row.request_hash, requestHash({ ...REQ, text: '[redacted]' }));
  for (let n = 0; n < 1_000_000; n += 1) {
    const guess = requestHash({ ...REQ, text: `code ${String(n).padStart(6, '0')}` });
    assert.notEqual(guess, row.request_hash);
  }
  // One challenge has one code: a second text on the id replays and is never sent.
  const again = await store.reserve({ actionId: 'otp-red', owner, op: 'send',
    request: { ...REQ, text: 'code 999999' } });
  assert.equal(again.verdict, 'replay');
});

test('live_invocation binds the named pending row, scoped platform+conversation', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  pg.messages.set(7, { id: 7, is_nora: 1, delivery_status: 'pending',
    platform: 'whatsapp', conversation_id: REQ.target.id });
  const v = await store.reserve({ actionId: 'li-1',
    owner: { kind: 'live_invocation', id: '7', generation: null }, op: 'send', request: REQ });
  assert.equal(v.verdict, 'execute');
  assert.equal(pg.actions.get('li-1').message_id, 7);
  // A resolved or foreign row is not an owner.
  pg.messages.set(8, { id: 8, is_nora: 1, delivery_status: 'sent',
    platform: 'whatsapp', conversation_id: REQ.target.id });
  const done = await store.reserve({ actionId: 'li-2',
    owner: { kind: 'live_invocation', id: '8', generation: null }, op: 'send', request: REQ });
  assert.equal(done.reason, 'live_no_pending_outbound');
  const malformed = await store.reserve({ actionId: 'li-3',
    owner: { kind: 'live_invocation', id: 'app', generation: null }, op: 'send', request: REQ });
  assert.equal(malformed.reason, 'malformed_live_id');
});

test('GET and finish are scoped to platform+account — foreign rows invisible', async () => {
  const pg = fakePg();
  pg.actions.set('foreign', {
    action_id: 'foreign', platform: 'whatsapp', account_key: 'OTHER',
    owner_kind: 'work', owner_id: 'w-1', owner_generation: 1,
    op: 'send', request: REQ, request_hash: 'x', state: 'confirmed',
    platform_ref: 'S1', platform_ms: 1, error: null,
  });
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  assert.equal(await store.get('foreign'), null);        // scoped out
  // A finish against a row already terminal is a CAS no-op.
  pg.actions.set('done', {
    action_id: 'done', platform: 'whatsapp', account_key: 'a',
    owner_kind: 'work', owner_id: 'w-1', owner_generation: 1,
    op: 'send', request: REQ, request_hash: 'x', state: 'confirmed',
    platform_ref: 'S1', platform_ms: 1, error: null,
  });
  assert.equal(await store.finish('done', 'rejected', { error: { kind: 'x' } }), 0);
  assert.equal(pg.actions.get('done').state, 'confirmed');   // CAS held
});

// -- runAction ------------------------------------------------------------------

test('runAction executes once and answers confirmed with the stanza ref', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(4));

  const res = await runAction({ store, ctx, actionId: 'a1',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'send', request: REQ });
  assert.equal(res.state, 'confirmed');
  assert.equal(res.platform_ref, 'S1');
  assert.equal(res.platform_ms, 1730300005000);
  assert.equal(ctx.calls.length, 1);
  assert.deepEqual(ctx.calls[0][1], '85290000100@s.whatsapp.net');
  assert.deepEqual(ctx.calls[0][2], { text: 'hi' });
});

test('multi-post send keeps every stanza ref, also when it is asked again', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(4));
  ctx.custody.set('aud1', Buffer.from('generated-audio'));
  // Text plus a captionless audio attachment: the text goes out as its own
  // stanza first, so ONE action produces TWO native message ids.
  const req = { ...REQ,
    attachments: [{ key: 'aud1', media_type: 'audio/ogg', file_name: 'a.ogg' }] };

  const res = await runAction({ store, ctx, actionId: 'm1',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'send', request: req });
  assert.equal(res.state, 'confirmed');
  assert.equal(ctx.calls.length, 2);
  assert.deepEqual(res.platform_refs, ['S1', 'S2']);
  assert.equal(res.platform_ref, 'S1');              // the first one names them all

  const replay = await runAction({ store, ctx, actionId: 'm1',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'send', request: req });
  assert.equal(replay.state, 'confirmed');
  assert.deepEqual(replay.platform_refs, ['S1', 'S2']);
  assert.equal(ctx.calls.length, 2);                 // replayed, not re-sent
});

test('a stalemated generation fence rejects before any upstream bytes', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(5));

  const res = await runAction({ store, ctx, actionId: 'a2',
    owner: { kind: 'work', id: 'w-1', generation: 3 }, op: 'send', request: REQ });
  assert.equal(res.state, 'rejected');
  assert.equal(res.error.kind, 'owner');
  assert.equal(ctx.calls.length, 0);
});

test('unknown work id fences the same as a mismatch — never guessed', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const res = await runAction({ store, ctx: fakeCtx(), actionId: 'a3',
    owner: { kind: 'work', id: 'ghost', generation: 1 }, op: 'send', request: REQ });
  assert.equal(res.state, 'rejected');
  assert.equal(res.error.kind, 'owner');
});

test('a started row is NEVER blindly retried — the replay answers uncertain', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(1));
  let effects = 0;
  ctx.sendWithTimeout = async () => { effects++; throw new Error('generated-private-sdk-detail'); };

  const first = await runAction({ store, ctx, actionId: 'a4',
    owner: { kind: 'work', id: 'w-1', generation: 1 }, op: 'send', request: REQ });
  assert.equal(first.state, 'uncertain');      // may have gone out

  const second = await runAction({ store, ctx, actionId: 'a4',
    owner: { kind: 'work', id: 'w-1', generation: 1 }, op: 'send', request: REQ });
  assert.equal(second.state, 'uncertain');     // recorded state replayed
  assert.equal(JSON.stringify([first, second]).includes('generated-private-sdk-detail'), false);
  assert.equal(effects, 1);
});

test('same id + different request conflicts without an upstream call', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(1));
  await runAction({ store, ctx, actionId: 'a5',
    owner: { kind: 'work', id: 'w-1', generation: 1 }, op: 'send', request: REQ });
  const res = await runAction({ store, ctx, actionId: 'a5',
    owner: { kind: 'work', id: 'w-1', generation: 1 }, op: 'send',
    request: { ...REQ, text: 'tampered' } });
  assert.equal(res.state, 'rejected');
  assert.equal(res.error.kind, 'conflict');
  assert.equal(ctx.calls.length, 1);
});

test('while WhatsApp is away a new act is not begun, and one that was done is told as it ended', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(1));
  const owner = { kind: 'work', id: 'w-1', generation: 1 };
  await runAction({ store, ctx, actionId: 'done', owner, op: 'send', request: REQ });
  ctx.connected = () => false;
  const fresh = await runAction({ store, ctx, actionId: 'new', owner, op: 'send', request: REQ });
  const again = await runAction({ store, ctx, actionId: 'done', owner, op: 'send', request: REQ });
  assert.deepEqual([fresh.state, again.state, again.platform_ref], ['unavailable', 'confirmed', 'S1']);
  assert.deepEqual([...pg.actions.keys()], ['done']);     // no row pretends that it was begun
  assert.equal(ctx.calls.length, 1);
});

test('an act whose end cannot be written down is uncertain, and is not done again', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(1));
  const { query } = pg;
  pg.query = async () => { throw new Error('the database is gone'); };
  const asked = { store, ctx, actionId: 'a1', owner: { kind: 'work', id: 'w-1', generation: 1 }, op: 'send', request: REQ };
  assert.equal((await runAction(asked)).state, 'uncertain');
  pg.query = query;
  assert.equal((await runAction(asked)).state, 'started');
  assert.equal(ctx.calls.length, 1);
});

test('a missing store answers unavailable, never an unreserved effect', async () => {
  const ctx = fakeCtx();
  const res = await runAction({ store: null, ctx, actionId: 'a7',
    owner: { kind: 'event_receipt', id: 'e1', generation: null }, op: 'send', request: REQ });
  assert.equal(res.state, 'unavailable');
  assert.equal(ctx.calls.length, 0);
});

test('validation failures are rejected (definitely not submitted)', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a',
    receiptIntents: () => new Set(['e1']) });
  const ctx = fakeCtx();
  const res = await runAction({ store, ctx, actionId: 'a8',
    owner: { kind: 'event_receipt', id: 'e1', generation: null }, op: 'send',
    request: { target: { kind: 'group', id: 'not-a-group' }, text: 'hi' } });
  assert.equal(res.state, 'rejected');
  assert.equal(res.error.kind, 'bad_request');
  assert.equal(ctx.calls.length, 0);
});

// -- executors: the real Baileys shapes -------------------------------------------

test('recipientToJid maps +phone → s.whatsapp.net, digits → lid', () => {
  assert.equal(recipientToJid('+85290000100'), '85290000100@s.whatsapp.net');
  assert.equal(recipientToJid('1234'), '1234@lid');
  assert.equal(recipientToJid('1@lid'), '1@lid');
  assert.equal(recipientToJid('+abc'), null);
  assert.equal(recipientToJid(''), null);
});

test('react builds Baileys {react:{text,key}} — removal sends empty text', async () => {
  const ctx = fakeCtx();
  await executors.react({
    target: { kind: 'group', id: '90000180@g.us' },
    to_message_id: '3EB0F0', to_author: '+85290000111', emoji: '👍', remove: false,
  }, ctx);
  const [, jid, payload] = ctx.calls[0];
  assert.equal(jid, '90000180@g.us');
  assert.equal(payload.react.text, '👍');
  assert.deepEqual(payload.react.key, {
    remoteJid: '90000180@g.us', id: '3EB0F0', fromMe: false,
    participant: '85290000111@s.whatsapp.net',
  });

  await executors.react({
    target: { kind: 'group', id: '90000180@g.us' },
    to_message_id: '3EB0F0', to_author: '+85290000111', emoji: '', remove: true,
  }, ctx);
  assert.equal(ctx.calls[1][2].react.text, '');
});

test('an act about a message is for the room it was said in, and is refused for another\'s', async () => {
  const ROOM = '90000180@g.us', LID = '99000000000001@lid', PHONE = '85290000111@s.whatsapp.net';
  const said = (remoteJid, text, more = {}) => ({ key: { id: '3EB0F0', remoteJid, fromMe: false, ...more },
    message: { conversation: text }, messageTimestamp: 1 });
  const done = async (id, ...messages) => {
    const ctx = { ...fakeCtx(), lidToPhone: { 99000000000001: '85290000111' }, phoneToLid: {} };
    messages.forEach((one) => ctx.recentMessages.remember(one));
    const target = { kind: id.endsWith('@g.us') ? 'group' : 'dm', id };
    const ends = [];
    for (const [op, request] of [['send', { text: 'hi', quote: { platform_message_id: '3EB0F0' } }],
      ['react', { to_message_id: '3EB0F0', to_author: '+85290000111', emoji: '\u{1f44d}' }],
      ['edit', { message_id: '3EB0F0', text: 'ho' }]]) {
      ends.push(await executors[op]({ target, ...request }, ctx).then(() => 'done', (err) => err.kind));
    }
    return { ends, quoted: ctx.calls[0]?.[3].quoted?.message.conversation, key: ctx.calls[1]?.[2].react.key };
  };
  const all = ['done', 'done', 'done'];
  const here = said(ROOM, 'here', { participant: 'x@lid' });
  assert.deepEqual(await done(ROOM, here, said('90000181@g.us', 'elsewhere'), said(PHONE, 'private')),
    { ends: all, quoted: 'here', key: here.key });
  for (const other of [said('90000181@g.us', 'elsewhere'), said(PHONE, 'private'), said(LID, 'private')]) {
    assert.deepEqual(await done(ROOM, other),
      { ends: ['other_room', 'other_room', 'other_room'], quoted: undefined, key: undefined });
  }
  // One the bridge no longer remembers: the reply goes without its quote, the reaction by its id.
  assert.deepEqual(await done(ROOM), { ends: all, quoted: undefined,
    key: { remoteJid: ROOM, id: '3EB0F0', fromMe: false, participant: PHONE } });
  // One person's chat, whichever of its two addresses WhatsApp used.
  assert.deepEqual(await done(PHONE, said(LID, 'theirs')), { ends: all, quoted: 'theirs', key: said(LID).key });
  assert.equal((await done(PHONE, said('99000000000002@lid', 'a stranger\'s'))).ends[0], 'other_room');
});

test('the files of a send are all looked for before one is read, and bounded together', async () => {
  const ctx = fakeCtx();
  ctx.attachments.maxBytes = 5;
  ctx.custody.set('a', Buffer.from('123')).set('b', Buffer.from('45')).set('c', Buffer.from('678'));
  const read = ctx.attachments.read;
  let reads = 0;
  ctx.attachments.read = (key) => { reads += 1; return read(key); };
  const send = (...keys) => executors.send({ target: { kind: 'group', id: '90000180@g.us' }, text: 'hi',
    attachments: keys.map((key) => ({ key, media_type: 'image/png' })) }, ctx).then(() => 'done', (err) => err.kind);
  assert.deepEqual([await send('a', 'gone'), await send('a', 'c'), reads, ctx.calls.length], ['attachment', 'files_too_large', 0, 0]);
  assert.deepEqual([await send('a', 'b'), ctx.calls.length], ['done', 2]);
});

test('edit builds Baileys {text, edit:{id,fromMe:true,remoteJid}}', async () => {
  const ctx = fakeCtx();
  await executors.edit({
    target: { kind: 'dm', id: '85290000100@s.whatsapp.net' },
    message_id: '3EB0F0', text: 'corrected',
  }, ctx);
  const [, jid, payload] = ctx.calls[0];
  assert.equal(jid, '85290000100@s.whatsapp.net');
  assert.deepEqual(payload, {
    text: 'corrected',
    edit: { id: '3EB0F0', fromMe: true, remoteJid: '85290000100@s.whatsapp.net' },
  });
});

test('send attaches the caption once across multi-media payloads', async () => {
  const ctx = fakeCtx();
  ctx.custody.set('k-img', Buffer.from('img'));
  ctx.custody.set('k-doc', Buffer.from('doc'));
  await executors.send({
    target: { kind: 'dm', id: '85290000100@s.whatsapp.net' }, text: 'cap',
    attachments: [
      { key: 'k-img', media_type: 'image/jpeg' },
      { key: 'k-doc', media_type: 'application/pdf', file_name: 'f.pdf' },
    ],
  }, ctx);
  const [img, doc] = ctx.calls.map((c) => c[2]);
  assert.equal(img.image.toString(), 'img');
  assert.equal(img.caption, 'cap');
  assert.equal(doc.document.toString(), 'doc');
  assert.equal(doc.caption, undefined);          // caption is on ONE payload only
});

test('send with audio-only attachments sends text as its own stanza first', async () => {
  const ctx = fakeCtx();
  ctx.custody.set('k-a', Buffer.from('audio'));
  await executors.send({
    target: { kind: 'dm', id: '85290000100@s.whatsapp.net' }, text: 'note',
    attachments: [{ key: 'k-a', media_type: 'audio/mpeg' }],
  }, ctx);
  assert.deepEqual(ctx.calls[0][2], { text: 'note' });
  assert.deepEqual(ctx.calls[1][2].audio, Buffer.from('audio'));
});

test('a missing custody key is rejected, never an absent-blob send', async () => {
  const ctx = fakeCtx();
  await assert.rejects(() => executors.send({
    target: { kind: 'dm', id: '1@s.whatsapp.net' }, text: 'x',
    attachments: [{ key: 'ghost', media_type: 'image/png' }],
  }, ctx), ActionRejected);
  assert.equal(ctx.calls.length, 0);
});

test('typing hits sendPresenceUpdate, no stanza ref', async () => {
  const ctx = fakeCtx();
  const out = await executors.typing({ target: { kind: 'dm', id: '1@s.whatsapp.net' } }, ctx);
  assert.deepEqual(ctx.calls[0], ['presence', 'composing', '1@s.whatsapp.net']);
  assert.equal(out.platform_ref, null);
});

// -- projection -----------------------------------------------------------------

test('projection admits rooms and listed DM senders only', () => {
  const dir = tmpDir();
  try {
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 7, generated_ms: 1, enabled: true, account_key: 'acct-1',
      rooms: ['90000180@g.us'], dm_allowed_senders: ['+85290000100'],
      self_aliases: ['+999'], deterministic_triggers: ['nora'], receipt_emoji: '👀',
    }));
    const p = new Projection(dir, 'whatsapp');
    p._tick(true);
    assert.equal(p.revision, 7);
    assert.equal(p.admitted('90000180@g.us', '+anyone', 'group'), true);
    assert.equal(p.admitted('999@g.us', '+anyone', 'group'), false);
    assert.equal(p.admitted('85290000100@s.whatsapp.net', '+85290000100', 'dm'), true);
    assert.equal(p.admitted('1@s.whatsapp.net', '+stranger', 'dm'), false);
    assert.equal(p.receiptEmoji, '👀');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a stranger is taken for the one command of a first account, and only while it is asked for', async () => {
  const dir = tmpDir();
  try {
    const publish = (more) => writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 1, enabled: true, rooms: [], dm_allowed_senders: [], ...more }));
    const waits = (told) => writeFileSync(path.join(dir, 'whatsapp.first-account.json'),
      typeof told === 'string' ? told : JSON.stringify(told));
    const said = (body, over = {}) => ({ type: 'message', id: `m-${body}-${over.id ?? ''}`,
      chat_jid: '15550100001@s.whatsapp.net', is_group: false, from_me: false,
      sender_jid: '15550100001@s.whatsapp.net', sender_phone: '+15550100001', sender_lid: '900100',
      push_name: 'Ash', text: body, media: [], timestamp_ms: 1730300000000, ...over });
    const p = new Projection(dir, 'whatsapp');
    const { journal, stream, deps } = captureDeps(dir);
    const pipeline = createPipeline({ ...deps, projection: p });
    const taken = async (...messages) => {
      p._tick(true);
      for (const one of messages) await pipeline.capture(one, {});
      await pipeline.replay();
      return stream.length;
    };
    publish({});
    assert.equal(await taken(said('!!!link')), 0);
    waits({ link_until_ms: Date.now() - 1, unlink_senders: ['+15550100009'] });
    assert.equal(await taken(said('!!!link'), said('!!!unlink')), 0);
    waits('{"link_until_ms":');
    assert.equal(await taken(said('!!!link')), 0);
    waits({ link_until_ms: Date.now() + 60000, unlink_senders: ['+15550100001'] });
    assert.equal(await taken(said('hello'), said('!!!link please'), said('!!!link', { edit_of: 'x' }),
      said('!!!link', { chat_jid: '1@g.us', is_group: true })), 0);
    assert.equal(journal.recover().length, 0);
    assert.equal(await taken(said(' !!!Link '), said('!!!unlink')), 2);
    assert.equal(stream[0].conversation_type, 'dm');
    assert.equal(stream[0].message.raw.sender_lid, '900100');
    publish({ enabled: false });
    assert.equal(await taken(said('!!!link', { id: 'again' })), 2);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('disabled projection admits nothing', () => {
  const dir = tmpDir();
  try {
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 1, enabled: false, rooms: ['90000180@g.us'], dm_allowed_senders: [],
    }));
    const p = new Projection(dir, 'whatsapp');
    p._tick(true);
    assert.equal(p.admitted('90000180@g.us', '+x', 'group'), false);
    assert.equal(p.admitted('1@s.whatsapp.net', '+x', 'dm'), false);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('addressed: group receipts need sender grant AND deterministic addressed-ness', () => {
  const dir = tmpDir();
  try {
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 1, enabled: true, rooms: ['90000180@g.us'],
      dm_allowed_senders: ['+85290000100'],
      room_receipt_senders: {
        '90000180@g.us': ['+85290000100', '+85290000105'],
        '90000181@g.us': ['*'],
      },
      self_aliases: ['+999', '999'], deterministic_triggers: ['hey nora'],
      receipt_emoji: '👀',
    }));
    const p = new Projection(dir, 'whatsapp');
    p._tick(true);
    const g = (over) => ({ conversation_type: 'group', conversation_id: '90000180@g.us',
      sender_id: '+85290000100', mentions: [], quote: null, body: 'x', ...over });
    // Granted sender + each deterministic addressed form → receipt eligible.
    assert.equal(p.addressed(g({ mentions: ['+999'] })), true);
    assert.equal(p.addressed(g({ quote: { author_id: '+999' } })), true);
    assert.equal(p.addressed(g({ body: 'hey nora whats up' })), true);
    // Tagging everyone is addressed-ness too, for a granted sender only.
    assert.equal(p.addressed(g({ tags_everyone: true })), true);
    assert.equal(p.addressed(g({ tags_everyone: false })), false);
    assert.equal(p.addressed(g({ sender_id: '+85290000106', tags_everyone: true })), false);
    // Granted sender, NOT addressed → no receipt.
    assert.equal(p.addressed(g({ body: 'unrelated' })), false);
    // DENIED sender mentioning Nora in an allowed room → captured, no receipt.
    assert.equal(p.admitted('90000180@g.us', '+85290000106', 'group'), true);
    assert.equal(p.addressed(g({ sender_id: '+85290000106', mentions: ['+999'] })), false);
    // Room member in the map with NO dm grant → addressed → receipt.
    assert.equal(p.addressed(g({ sender_id: '+85290000105', mentions: ['+999'] })), true);
    // Unknown participation: no entry for the room → deny even when addressed.
    assert.equal(p.addressed(g({ conversation_id: '90000182@g.us', mentions: ['+999'] })), false);
    // Wildcard grant + addressed → receipt.
    assert.equal(p.addressed(g({ conversation_id: '90000181@g.us', sender_id: '+anyone', mentions: ['+999'] })), true);
    // Wildcard grant, still NOT addressed → no receipt.
    assert.equal(p.addressed(g({ conversation_id: '90000181@g.us', sender_id: '+anyone', body: 'unrelated' })), false);
    // DM is person-scoped by dm_allowed_senders — the group map never helps.
    assert.equal(p.addressed({ conversation_type: 'dm', conversation_id: 'x', sender_id: '+85290000100' }), true);
    assert.equal(p.addressed({ conversation_type: 'dm', conversation_id: 'x', sender_id: '+85290000105' }), false);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a projection with an out-of-range or missing revision is invalid', () => {
  const dir = tmpDir();
  try {
    for (const rev of [9007199254740992, -1, 'big', null, 1.5]) {
      writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({ revision: rev, enabled: true, rooms: ['r'] }));
      const p = new Projection(dir, 'whatsapp');
      p._tick(true);
      assert.equal(p.valid, false, `revision ${rev} must fail closed`);
    }
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({ revision: 9007199254740991, enabled: true, rooms: ['r'] }));
    const ok = new Projection(dir, 'whatsapp');
    ok._tick(true);
    assert.equal(ok.revision, 9007199254740991);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a missing projection file leaves last-good applied, marked stale', () => {
  const dir = tmpDir();
  try {
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 2, enabled: true, rooms: ['90000180@g.us'], dm_allowed_senders: [],
    }));
    const p = new Projection(dir, 'whatsapp');
    p._tick(true);
    rmSync(path.join(dir, 'whatsapp.json'));
    p._tick(false);
    assert.equal(p.stale, true);
    assert.equal(p.admitted('90000180@g.us', '+x', 'group'), true);  // last-good, never widened
    rmSync(dir, { recursive: true, force: true });
    const p2 = new Projection(dir, 'whatsapp');
    p2._tick(true);
    assert.equal(p2.valid, false);
    assert.equal(p2.admitted('90000180@g.us', '+x', 'group'), false); // fail closed
  } catch { /* cleanup best effort */ }
});

// -- /v1 HTTP surface ------------------------------------------------------------

// -- capture pipeline end-to-end -------------------------------------------------

function fakeProjection() {
  return {
    revision: 9,
    admitted: (conv, sender, type) => conv === '90000180@g.us' || (type === 'dm' && sender === '+85290000100'),
    admitsCommand: () => false,
    addressed: (msg) => msg.conversation_type === 'dm' || (msg.mentions || []).includes('+999'),
    receiptEmoji: '👀',
  };
}

function captureDeps(dir) {
  const journal = new Journal(path.join(dir, 'journal.log'));
  const stream = [];
  const dedupe = new Map();       // event_id → streamId
  const srcMap = new Map();       // source_key → canonical event_id
  const producer = {
    async enqueue(env) {
      // Contract semantics: source-key-first, then alias dedupe; returns
      // {stream_id, canonical_event_id}.
      const orig = srcMap.get(env.source_key);
      if (orig && dedupe.has(orig)) return { streamId: dedupe.get(orig), eventId: orig };
      if (dedupe.has(env.event_id)) {
        srcMap.set(env.source_key, env.event_id);
        return { streamId: dedupe.get(env.event_id), eventId: env.event_id };
      }
      const id = `1-${stream.length}`;
      stream.push(JSON.parse(JSON.stringify(env)));
      dedupe.set(env.event_id, id);
      srcMap.set(env.source_key, env.event_id);
      return { streamId: id, eventId: env.event_id };
    },
  };
  const receipts = [];
  return {
    journal, stream, dedupe, srcMap, receipts,
    deps: {
      platform: 'whatsapp', accountKey: 'acct-1',
      correlationKey: Buffer.alloc(32, 0xa1), keyVersion: 1,
      journal, producer,
      projection: fakeProjection(),
      attachments: new AttachmentStore(path.join(dir, 'att')),
      downloadMedia: async () => Buffer.from('blob'),
      runReceipt: async ({ event_id, request }) => {
        receipts.push({ event_id, request });
        return { state: 'confirmed' };
      },
      metrics: new Metrics(),
      jlog: () => {},
    },
  };
}

const EVENT = {
  type: 'message', id: '3EB0F1', chat_jid: '90000180@g.us', is_group: true,
  from_me: false, sender_jid: '85290000100@s.whatsapp.net',
  sender_phone: '+85290000100', sender_lid: null, push_name: null,
  text: 'hello', timestamp_ms: 1730300000000,
  mentioned: [{ phone: '+999', lid: null, jid: '999@s.whatsapp.net' }],
  quoted: null,
  media: [{ kind: 'image', mimetype: 'image/jpeg', voice_note: false, seconds: null,
    size: 4, caption: null, filename: null }],
  edit_of: null,
};

test('capture keeps complete bytes and media facts for every attachment type', async (t) => {
  for (const [kind, mime, voice] of [
    ['image', 'image/png', false], ['video', 'video/mp4', false],
    ['audio', 'audio/mpeg', false], ['audio', 'audio/ogg', true],
    ['document', 'application/pdf', false], ['document', 'application/octet-stream', false],
  ]) {
    await t.test(mime, async () => {
      const dir = tmpDir();
      try {
        const { stream, deps } = captureDeps(dir);
        const payload = Buffer.alloc(1319325, 0x5a);
        const raw = { generated: mime };
        deps.downloadMedia = async (message, desc) => {
          assert.equal(message, raw);
          assert.equal(desc.mimetype, mime);
          return payload;
        };
        const pipeline = createPipeline(deps);
        await pipeline.capture({ ...EVENT, media: [
          { kind, mimetype: mime, voice_note: voice, size: payload.length },
        ] }, raw);
        await pipeline.replay();
        assert.equal(stream.length, 1);
        const ref = stream[0].message.media[0];
        assert.equal(ref.media_type, mime);
        assert.equal(ref.voice_note, voice);
        assert.deepEqual(deps.attachments.read(ref.platform_id), payload);
        assert.equal(stream[0].attachments[0].key, ref.platform_id);
      } finally { rmSync(dir, { recursive: true, force: true }); }
    });
  }
});

test('capture: denied rooms produce no journal row, no bytes, no enqueue', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    await p.capture({ ...EVENT, chat_jid: 'denied@g.us' }, {});
    assert.equal(journal.recover().length, 0);
    assert.equal(stream.length, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('capture: admitted events journal, enqueue, and send the queued receipt', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, receipts, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    await p.capture(EVENT, {});
    await p.replay();                       // capture returns at fsync; the drain publishes
    const env = stream[0];
    assert.equal(env.platform, 'whatsapp');
    assert.equal(env.account_key, 'acct-1');
    assert.equal(env.kind, 'message');
    assert.equal(env.admission_rev, 9);
    assert.match(env.event_id, /^v1:[0-9a-f]{64}$/);
    assert.equal(env.message.media[0].platform_id.length, 32);  // custody key landed
    assert.equal(env.attachments[0].media_type, 'image/jpeg');
    // Journal: envelope + enqueued + receipted — all three phases settled.
    const records = journal.recover();
    assert.equal(records.filter((r) => r.envelope).length, 1);
    assert.equal(records.filter((r) => r.enqueued).length, 1);
    assert.equal(records.filter((r) => r.receipted).length, 1);
    const plan = journal.plan(records);
    assert.equal(plan.pendingEnqueues + plan.pendingReceipts, 0);
    // Receipt fired with the deterministic react request under the alias.
    assert.equal(receipts.length, 1);
    assert.equal(receipts[0].event_id, env.event_id);
    assert.equal(receipts[0].request.emoji, '👀');
    assert.equal(receipts[0].request.to_message_id, '3EB0F1');
    assert.equal(env.receipt.emoji, '👀');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('no receipt is sent for unaddressed group messages', async () => {
  const dir = tmpDir();
  try {
    const { stream, receipts, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    await p.capture({ ...EVENT, mentioned: [] }, {});
    await p.replay();
    assert.equal(stream.length, 1);
    assert.equal(stream[0].receipt, null);
    assert.equal(receipts.length, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('redis-down events stay journaled and replay enqueues exactly once', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, receipts, deps } = captureDeps(dir);
    let down = true;
    deps.producer = {
      async enqueue(env) {
        if (down) throw new Error('ECONNREFUSED');
        const id = `1-${stream.push(env) - 1}`;
        return { streamId: id, eventId: env.event_id };
      },
    };
    const p = createPipeline(deps);
    await p.capture(EVENT, {});
    await p.replay();                       // the drain fails the head enqueue
    assert.equal(stream.length, 0);
    assert.equal(journal.plan(journal.recover()).pendingEnqueues, 1);
    assert.equal(receipts.length, 0);               // NO receipt without enqueue
    down = false;
    await p.replay();
    assert.equal(stream.length, 1);
    const plan = journal.plan(journal.recover());
    assert.equal(plan.pendingEnqueues + plan.pendingReceipts, 0);
    assert.equal(receipts.length, 1);
    // A second replay is a no-op — the pending set is empty.
    await p.replay();
    assert.equal(stream.length, 1);
    assert.equal(receipts.length, 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a later capture never overtakes an older journaled head', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, deps } = captureDeps(dir);
    let down = true;
    const published = [];
    deps.producer = {
      async enqueue(env) {
        if (down) throw new Error('ECONNREFUSED');
        const id = `1-${stream.push(env) - 1}`;
        published.push(env.message.body);
        return { streamId: id, eventId: env.event_id };
      },
    };
    const p = createPipeline(deps);
    // Two captures while Redis is down — both journal, neither publishes.
    await p.capture(EVENT, {});
    await p.capture({ ...EVENT, id: '3EB0F2', text: 'second' }, {});
    await p.replay();
    assert.equal(stream.length, 0);
    assert.equal(journal.plan(journal.recover()).pendingEnqueues, 2);
    // Recovery: head-first — the first capture MUST publish before the second.
    down = false;
    await p.replay();
    assert.deepEqual(published.map((b) => b.split(' ')[0]), ['hello', 'second']);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a crash between enqueue and receipt re-runs ONLY the receipt', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, receipts, deps } = captureDeps(dir);
    let crash = true;
    deps.runReceipt = async ({ event_id, request }) => {
      if (crash) throw new Error('crash before receipt resolves');
      receipts.push({ event_id, request });
      return { state: 'confirmed' };
    };
    const p = createPipeline(deps);
    await p.capture(EVENT, {});
    await p.replay();                       // enqueue landed; receipt attempt crashed
    assert.equal(stream.length, 1);
    let plan = journal.plan(journal.recover());
    assert.equal(plan.pendingEnqueues, 0);
    assert.equal(plan.pendingReceipts, 1);  // the owed receipt survives
    // Simulate restart: a NEW pipeline over the same journal.
    crash = false;
    const p2 = createPipeline({ ...deps, journal });
    await p2.replay();
    assert.equal(stream.length, 1);         // NOT re-enqueued
    assert.equal(receipts.length, 1);       // the pending receipt ran
    assert.equal(receipts[0].event_id, stream[0].event_id);
    plan = journal.plan(journal.recover());
    assert.equal(plan.pendingReceipts, 0);  // receipted marker landed
    assert.equal(journal.recover().filter((r) => r.receipted).length, 1);
    // Third party: a later replay is a no-op — receipted is durable.
    await p2.replay();
    assert.equal(receipts.length, 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a rotated-alias replay binds the ORIGINAL event id for the receipt', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, receipts, deps, srcMap, dedupe } = captureDeps(dir);
    const p = createPipeline(deps);
    await p.capture(EVENT, {});
    await p.replay();
    assert.equal(stream.length, 1);
    const origAlias = stream[0].event_id;
    assert.equal(receipts[0].event_id, origAlias);

    // Key rotation: a SECOND pipeline (keyVersion 2) re-captures the same
    // transition — same source_key, new alias. The producer resolves to the
    // original stream entry; the receipt/action owner stays the ORIGINAL id.
    const p2 = createPipeline({ ...deps, keyVersion: 2 });
    await p2.capture(EVENT, {});
    await p2.replay();
    assert.equal(stream.length, 1);                    // still one stream entry
    const markers = journal.recover().filter((r) => r.enqueued);
    const rotated = markers.find((m) => m.enqueued.orig_event_id === origAlias
      && m.enqueued.event_id !== origAlias);
    assert.ok(rotated, 'the rotated capture recorded orig_event_id');
    // The rotated envelope's receipt is owed under the ORIGINAL alias —
    // runReceipt received the canonical id, never v2's.
    assert.equal(receipts.filter((r) => r.event_id === origAlias).length, 2);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('re-delivery of the same stanza dedupes on event_id at the stream', async () => {
  const dir = tmpDir();
  try {
    const { stream, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    await p.capture(EVENT, {});
    await p.capture(EVENT, {});                    // Baileys upsert replay
    await p.replay();
    assert.equal(stream.length, 1);                // one entry, two journal rows
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a stanza-less reaction/message is retained ambiguous, never queued', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    // A reaction whose stanza carries no id has no stable transition
    // identity — a guess would collapse two distinct touches into one.
    await p.capture({
      type: 'reaction', id: '', chat_jid: '90000180@g.us', is_group: true,
      from_me: false, sender_jid: '85290000100@s.whatsapp.net',
      sender_phone: '+85290000100', target_id: '3EB0F0',
      emoji: '👍', removed: false, timestamp_ms: 1730300000000,
    }, {});
    await p.replay();
    assert.equal(stream.length, 0);
    const rec = journal.recover().find((r) => r.ambiguous);
    assert.ok(rec, 'ambiguous record retained');
    assert.equal(rec.ambiguous.kind, 'reaction');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('ambiguous undecryptable edits are retained, never enqueued', async () => {
  const dir = tmpDir();
  try {
    const { journal, stream, deps } = captureDeps(dir);
    const p = createPipeline(deps);
    p.noteAmbiguous({
      conversationId: '90000180@g.us', conversationType: 'group',
      senderId: '+85290000100', stanzaId: 'S1', targetId: 'T1', reason: 'no_key',
    });
    const rec = journal.recover().find((r) => r.ambiguous);
    assert.ok(rec);
    assert.equal(rec.ambiguous.stanza_id, 'S1');
    assert.equal(stream.length, 0);
    // Denied rooms: nothing retained at all.
    p.noteAmbiguous({ conversationId: 'other@g.us', conversationType: 'group',
      senderId: '+x', stanzaId: 'S2', targetId: null, reason: 'x' });
    assert.equal(journal.recover().filter((r) => r.ambiguous).length, 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('e2e: denied sender in an allowed room is captured but receipted never', async () => {
  const dir = tmpDir();
  try {
    // Real projection file + real Projection — not a stub.
    writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify({
      revision: 1, enabled: true, account_key: 'acct-1',
      rooms: ['90000180@g.us'], dm_allowed_senders: ['+85290000100'],
      room_receipt_senders: { '90000180@g.us': ['+85290000100'] },
      self_aliases: ['+999'], deterministic_triggers: [], receipt_emoji: '👀',
    }));
    const projection = new Projection(dir, 'whatsapp');
    projection._tick(true);
    const { journal, stream, receipts, deps } = captureDeps(dir);
    const p = createPipeline({ ...deps, projection });
    // A stranger IN the allowed room mentions Nora: captured (room admits),
    // but the receipt grant is per-sender — the mention never fires one.
    await p.capture({ ...EVENT, sender_jid: '999000@s.whatsapp.net',
      sender_phone: '+999000', id: '3EB0X1' }, {});
    // The granted sender's identical mention does fire.
    await p.capture({ ...EVENT, id: '3EB0X2' }, {});
    await p.replay();
    assert.equal(stream.length, 2);                          // both captured
    const denied = stream.find((e) => e.message_id === '3EB0X1' || e.message.message_id === '3EB0X1');
    const granted = stream.find((e) => e.message.message_id === '3EB0X2');
    assert.equal(denied.receipt, null);
    assert.equal(granted.receipt.emoji, '👀');
    assert.equal(receipts.length, 1);                        // only the granted one
    assert.equal(receipts[0].request.to_message_id, '3EB0X2');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('while nobody can say which rooms are allowed, a drop is counted and told once', async () => {
  const dir = tmpDir();
  try {
    const publish = (doc) => writeFileSync(path.join(dir, 'whatsapp.json'), JSON.stringify(doc));
    const projection = new Projection(dir, 'whatsapp');
    projection._tick(true);
    const { journal, deps } = captureDeps(dir);
    const lines = [];
    const metrics = new Metrics();
    const p = createPipeline({ ...deps, projection, metrics,
      jlog: (event, fields) => lines.push({ event, ...fields }) });
    const told = () => lines.filter((l) => l.event === 'capture.access_unknown').length;
    const withheld = { revision: 2, enabled: false, rooms: [], access_unknown: 'settings_unloaded' };

    await p.capture(EVENT, {});                    // no list was ever read
    publish(withheld);
    projection._tick(true);
    await p.capture(EVENT, {});
    p.noteAmbiguous({ conversationId: EVENT.chat_jid, conversationType: 'group', senderId: '+999' });
    assert.equal(told(), 1);
    assert.match(metrics.text(), /access_unknown_drops_total\{platform="whatsapp",reason="list_unreadable"\} 1/);
    assert.match(metrics.text(), /access_unknown_drops_total\{platform="whatsapp",reason="settings_unloaded"\} 2/);
    assert.doesNotMatch(metrics.text(), /outcome="denied"/);

    publish({ revision: 3, enabled: true, rooms: ['other@g.us'] });
    projection._tick(true);
    await p.capture(EVENT, {});                    // a denied room is only that
    assert.match(metrics.text(), /outcome="denied",platform="whatsapp"\} 1/);
    publish({ ...withheld, revision: 4 });
    projection._tick(true);
    await p.capture(EVENT, {});
    assert.equal(told(), 2);
    assert.equal(journal.recover().length, 0);
    assert.ok(!JSON.stringify(lines).includes(EVENT.text));

    publish({ revision: 5, enabled: true, rooms: [EVENT.chat_jid] });
    projection._tick(true);
    await p.capture(EVENT, {});
    await p.replay();
    assert.equal(journal.recover().filter((r) => r.envelope).length, 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

// -- metrics ----------------------------------------------------------------------

test('metrics accumulate low-cardinality counters and render text', () => {
  const m = new Metrics();
  m.inc('bridge_capture_total', { platform: 'whatsapp', outcome: 'enqueued' });
  m.inc('bridge_capture_total', { platform: 'whatsapp', outcome: 'enqueued' });
  m.set('bridge_journal_pending', { platform: 'whatsapp' }, 3);
  const text = m.text();
  assert.match(text, /bridge_capture_total\{[^}]*outcome="enqueued"[^}]*\} 2/);
  assert.match(text, /bridge_journal_pending\{[^}]*platform="whatsapp"[^}]*\} 3/);
});

test('a poll goes out as Baileys poll content, caches its secret and records her definition', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  const captured = [];
  ctx.captureOwn = async (msg) => { captured.push(msg); };
  pg.works.set('1', workRow(4, { conversationId: '120363000000000001@g.us' }));
  const request = { target: { kind: 'group', id: '120363000000000001@g.us' },
    question: 'Dinner?', options: ['Ramen', 'Sushi'], multiple: true };

  const res = await runAction({ store, ctx, actionId: 'p1',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'poll', request });
  assert.equal(res.state, 'confirmed');
  assert.equal(res.platform_ref, 'S1');
  assert.deepEqual(ctx.calls[0][2], { poll: { name: 'Dinner?', values: ['Ramen', 'Sushi'], selectableCount: 2 } });
  assert.equal(ctx.recentMessages.getBound('S1', () => true)?.key?.id, 'S1');
  assert.deepEqual(captured.map((m) => m.key.id), ['S1']);

  const replay = await runAction({ store, ctx, actionId: 'p1',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'poll', request });
  assert.equal(replay.state, 'confirmed');
  assert.equal(ctx.calls.length, 1);          // replayed, never posted twice
  assert.equal(captured.length, 1);
});

test('a poll past WhatsApp limits is rejected before any bytes', async () => {
  const pg = fakePg();
  const store = new ActionStore(pg, { platform: 'whatsapp', accountKey: 'a' });
  const ctx = fakeCtx();
  pg.works.set('1', workRow(4, { conversationId: '120363000000000001@g.us' }));
  const request = { target: { kind: 'group', id: '120363000000000001@g.us' },
    question: 'Pick', options: Array.from({ length: 13 }, (_, i) => `o${i}`) };
  const res = await runAction({ store, ctx, actionId: 'p2',
    owner: { kind: 'work', id: 'w-1', generation: 4 }, op: 'poll', request });
  assert.equal(res.state, 'rejected');
  assert.equal(ctx.calls.length, 0);
});
