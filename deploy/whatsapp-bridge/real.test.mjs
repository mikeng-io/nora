import { randomUUID } from 'node:crypto';
const generatedChallenge0 = randomUUID();
const generatedChallenge1 = randomUUID();
const generatedChallenge2 = randomUUID();
/**
 * Real-service proofs: local HTTP intake (replay, outage ordering, set-aside)
 * and throwaway Postgres (reservation CAS, work-owner fence, unfinishedSources).
 */
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';

import pg from 'pg';

import { IntakeProducer, IntakeSpool } from './intake.js';
import { Journal } from './journal.js';
import { createPipeline } from './pipeline.js';
import { ActionStore, requestHash } from './store.js';
import { AttachmentStore } from './media.js';

function which(cmd) {
  try {
    return execFileSync('sh', ['-c', `command -v ${cmd}`], { encoding: 'utf8' }).trim() || null;
  } catch { return null; }
}
const INITDB = which('initdb');
const PG_CTL = which('pg_ctl');
const havePg = !!(INITDB && PG_CTL);

const tmp = () => mkdtempSync(path.join(tmpdir(), 'wa-real-'));

async function freePort() {
  const srv = net.createServer();
  await new Promise((res) => srv.listen(0, '127.0.0.1', res));
  const port = srv.address().port;
  await new Promise((res) => srv.close(res));
  return port;
}

// -- local HTTP intake server -------------------------------------------------

async function intakeServer(port = 0) {
  const received = [];
  const bySource = new Map();
  let down = false;
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      if (down) { res.writeHead(503).end(); return; }
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      const env = body.envelope;
      const prior = bySource.get(env.source_key);
      const canonical = prior || env.event_id;
      if (!prior) {
        bySource.set(env.source_key, canonical);
        received.push(env);
      }
      res.writeHead(201, { 'content-type': 'application/json' });
      res.end(JSON.stringify({
        outcome: 'complete', payload: { event_id: canonical },
      }));
    });
  });
  await new Promise((resolve) => server.listen(port, '127.0.0.1', resolve));
  return {
    port: server.address().port,
    url: `http://127.0.0.1:${server.address().port}`,
    received,
    setDown: (v) => { down = v; },
    stop: () => new Promise((resolve) => server.close(resolve)),
  };
}

const EVENT = {
  type: 'message', id: '3EB0F1', chat_jid: '152099@g.us', is_group: true,
  from_me: false, sender_jid: '85290000100@s.whatsapp.net',
  sender_phone: '+85290000100', sender_lid: null, push_name: null,
  text: 'hello', timestamp_ms: 1730300000000,
  mentioned: [], quoted: null, media: [], edit_of: null,
};

function pipelineDeps(dir, producer, receipts) {
  const journal = new Journal(path.join(dir, 'journal.log'));
  return {
    journal,
    deps: {
      platform: 'whatsapp', accountKey: 'acct-real',
      correlationKey: Buffer.alloc(32, 0xa1), keyVersion: 1,
      journal, producer,
      projection: { revision: 1, admitted: () => true, addressed: () => true, receiptEmoji: '👀' },
      attachments: new AttachmentStore(path.join(dir, 'att')),
      runReceipt: async ({ event_id, request }) => {
        receipts.push({ event_id, request });
        return { state: 'confirmed' };
      },
      metrics: null, jlog: () => {},
    },
  };
}

test('real intake: restart replay — pending receipt completes, nothing re-posts', { timeout: 30000 }, async () => {
  const srv = await intakeServer();
  const dir = tmp();
  const receipts = [];
  try {
    const producer = new IntakeProducer({
      url: srv.url, credential: 'tok', spool: new IntakeSpool(path.join(dir, 'intake')),
    });
    const { journal, deps } = pipelineDeps(dir, producer, receipts);
    let crash = true;
    deps.runReceipt = async ({ event_id, request }) => {
      if (crash) throw new Error('simulated crash after hand-over');
      receipts.push({ event_id, request });
      return { state: 'confirmed' };
    };
    const p1 = createPipeline(deps);
    await p1.capture(EVENT, {});
    await p1.replay();
    assert.equal(srv.received.length, 1);
    assert.equal(journal.plan(journal.recover()).pendingReceipts, 1);
    crash = false;
    const p2 = createPipeline({ ...deps });
    await p2.replay();
    assert.equal(srv.received.length, 1);
    assert.equal(receipts.length, 1);
    assert.equal(receipts[0].request.to_message_id, '3EB0F1');
    assert.equal(receipts[0].request.emoji, '👀');
    const plan = journal.plan(journal.recover());
    assert.equal(plan.pendingEnqueues + plan.pendingReceipts, 0);
    await p2.replay();
    assert.equal(receipts.length, 1);
  } finally { await srv.stop(); rmSync(dir, { recursive: true, force: true }); }
});

test('real intake: outage — a later capture cannot overtake the journaled head', { timeout: 30000 }, async () => {
  const srv = await intakeServer();
  const dir = tmp();
  const receipts = [];
  try {
    srv.setDown(true);
    const producer = new IntakeProducer({
      url: srv.url, credential: 'tok', spool: new IntakeSpool(path.join(dir, 'intake')),
    });
    const { journal, deps } = pipelineDeps(dir, producer, receipts);
    const p = createPipeline(deps);
    await p.capture({ ...EVENT, id: '3EB0F2', text: 'first' }, {});
    await p.capture({ ...EVENT, id: '3EB0F3', text: 'second' }, {});
    await p.replay();
    assert.equal(journal.plan(journal.recover()).pendingEnqueues, 2);
    srv.setDown(false);
    await p.replay();
    assert.deepEqual(srv.received.map((e) => e.message.body), ['first', 'second']);
    assert.deepEqual(receipts.map((r) => r.request.to_message_id), ['3EB0F2', '3EB0F3']);
  } finally { await srv.stop(); rmSync(dir, { recursive: true, force: true }); }
});

// -- disposable postgres --------------------------------------------------------

const PG_DDL = `
  CREATE TABLE messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform text NOT NULL,
    conversation_id text NOT NULL,
    is_nora integer NOT NULL DEFAULT 0,
    delivery_status text NOT NULL DEFAULT 'pending',
    raw_json text
  );
  CREATE TABLE otp_challenge (
    challenge_id uuid PRIMARY KEY,
    person_id text NOT NULL,
    purpose text NOT NULL,
    platform text NOT NULL,
    code_hash text,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
  );
  CREATE TABLE otp_claim (
    challenge_id uuid PRIMARY KEY,
    code_hash text
  );
  CREATE TABLE bridge_event (
    id text PRIMARY KEY,
    platform text NOT NULL,
    account_key text NOT NULL,
    conversation_id text NOT NULL,
    source_digest text NOT NULL,
    state text NOT NULL DEFAULT 'open'
  );
  CREATE TABLE bridge_event_alias (
    event_id text PRIMARY KEY,
    event_ref text NOT NULL REFERENCES bridge_event(id)
  );
  CREATE TABLE bridge_work (
    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    event_id text REFERENCES bridge_event(id),
    kind text NOT NULL,
    ordinal integer NOT NULL,
    platform text NOT NULL,
    account_key text NOT NULL,
    conversation_id text NOT NULL,
    due_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'pending',
    generation integer NOT NULL DEFAULT 0,
    attempts integer NOT NULL DEFAULT 0,
    payload jsonb NOT NULL,
    result jsonb,
    lease_owner text,
    leased_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (event_id, kind, ordinal),
    CHECK (state IN ('pending','running','done','intentional_skip',
                     'retryable_failure','failed_retained','uncertain','cancelled'))
  );
  CREATE TABLE bridge_action (
    action_id text PRIMARY KEY,
    platform text NOT NULL,
    account_key text NOT NULL,
    owner_kind text NOT NULL,
    owner_id text NOT NULL,
    owner_generation integer,
    op text NOT NULL,
    request jsonb NOT NULL,
    request_hash text NOT NULL,
    state text NOT NULL DEFAULT 'prepared',
    platform_ref text,
    platform_refs jsonb,
    platform_ms bigint,
    error jsonb,
    message_id bigint REFERENCES messages(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    completed_at timestamptz,
    CHECK (state IN ('prepared','started','confirmed','rejected','uncertain')),
    CHECK (owner_kind IN ('work','event_receipt','otp_challenge','live_invocation'))
  );
`;

async function pgHarness() {
  const dir = tmp();
  const data = path.join(dir, 'data');
  const port = await freePort();
  execFileSync(INITDB, ['-D', data, '-A', 'trust', '-U', 'postgres', '--no-sync'], { stdio: 'ignore' });
  execFileSync(PG_CTL, [
    '-D', data, '-w', '-t', '30', '-l', path.join(dir, 'pg.log'),
    '-o', `-p ${port} -F -c listen_addresses=127.0.0.1 -c unix_socket_directories=${dir}`,
    'start',
  ], { stdio: 'ignore' });
  const pool = new pg.Pool({ host: '127.0.0.1', port, user: 'postgres', database: 'postgres', max: 8 });
  await pool.query(PG_DDL);
  const store = new ActionStore(pool, { platform: 'whatsapp', accountKey: 'acct-real' });
  const other = new ActionStore(pool, { platform: 'whatsapp', accountKey: 'acct-other' });
  return {
    dir, pool, store, other,
    async stop() {
      try { await pool.end(); } catch { /* down already */ }
      try { execFileSync(PG_CTL, ['-D', data, '-m', 'immediate', 'stop'], { stdio: 'ignore' }); } catch { /* best effort */ }
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

const OWNER_WORK = { kind: 'work', id: 'w-7', generation: 3 };
const REQ = { target: { kind: 'dm', id: 'conv-1' }, text: 'hi' };

test('real pg: concurrent reserve of one action_id executes exactly once', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    await h.pool.query(
      `INSERT INTO bridge_work (id, kind, ordinal, platform, account_key, conversation_id, state, generation, payload, lease_owner, leased_until)
       VALUES (7, 'send', 0, 'whatsapp', 'acct-real', 'conv-1', 'running', 3, '{}', 'w-test', now() + interval '5 minutes')`);
    const args = { actionId: 'w-7:send:0', owner: OWNER_WORK, op: 'send', request: REQ };
    // Two truly concurrent reservations on separate pool connections — the
    // row lock serializes them; only one can win 'execute'.
    const [a, b] = await Promise.all([h.store.reserve(args), h.store.reserve(args)]);
    const verdicts = [a.verdict, b.verdict].sort();
    assert.deepEqual(verdicts, ['execute', 'replay']);
    const replay = a.verdict === 'replay' ? a : b;
    assert.equal(replay.row.state, 'started');            // the winner's mark
    // A third caller never re-executes the in-flight action.
    const c = await h.store.reserve(args);
    assert.equal(c.verdict, 'replay');
    assert.equal(c.row.state, 'started');
  } finally { await h.stop(); }
});

test('real pg: immutable context conflicts and no-blind-retry replay', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    await h.pool.query(
      `INSERT INTO bridge_work (id, kind, ordinal, platform, account_key, conversation_id, state, generation, payload, lease_owner, leased_until)
       VALUES (7, 'send', 0, 'whatsapp', 'acct-real', 'conv-1', 'running', 3, '{}', 'w-test', now() + interval '5 minutes')`);
    const base = { actionId: 'w-7:send:0', owner: OWNER_WORK, op: 'send', request: REQ };
    const r1 = await h.store.reserve(base);
    assert.equal(r1.verdict, 'execute');
    // Same id, different op → conflict (not a replay of the started row).
    const c1 = await h.store.reserve({ ...base, op: 'react' });
    assert.equal(c1.verdict, 'conflict');
    // The same act asked for by a later claim of the work → replay, and so once the work ended.
    await h.pool.query('UPDATE bridge_work SET generation=4 WHERE id=7');
    const c2 = await h.store.reserve({ ...base, owner: { ...OWNER_WORK, generation: 4 } });
    assert.equal(c2.verdict, 'replay');
    assert.equal((await h.store.reserve(base)).verdict, 'replay');
    await h.pool.query('UPDATE bridge_work SET generation=3 WHERE id=7');
    // Same id, different request body → conflict.
    const c3 = await h.store.reserve({ ...base, request: { ...REQ, text: 'other' } });
    assert.equal(c3.verdict, 'conflict');
    // Same id + identical context → replay, never a second execute.
    const c4 = await h.store.reserve(base);
    assert.equal(c4.verdict, 'replay');
    assert.equal(c4.row.state, 'started');
    // finish + re-reserve returns the recorded verdict.
    assert.equal(await h.store.finish('w-7:send:0', 'confirmed', { platformRef: '3EB0', platformMs: 99 }), 1);
    const c5 = await h.store.reserve(base);
    assert.equal(c5.verdict, 'replay');
    assert.equal(c5.row.state, 'confirmed');
    assert.equal(c5.row.platform_ref, '3EB0');
  } finally { await h.stop(); }
});

test('real pg: work-owner fence — stale/unknown/wrong-target owners denied, and nothing is written', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    await h.pool.query(
      `INSERT INTO bridge_work (id, kind, ordinal, platform, account_key, conversation_id, state, generation, payload, lease_owner, leased_until)
       VALUES (7, 'send', 0, 'whatsapp', 'acct-real', 'conv-1', 'running', 3, '{}', 'w-test', now() + interval '5 minutes')`);
    // Current generation ≠ claimed → fenced.
    const stale = await h.store.reserve({
      actionId: 'w-7:send:1', owner: { ...OWNER_WORK, generation: 2 }, op: 'send', request: REQ });
    assert.deepEqual(stale, { verdict: 'denied', reason: 'stale_generation' });
    // New, and WhatsApp away: nothing is written either, so it can still be done later.
    const away = await h.store.reserve({
      actionId: 'w-7:send:2', owner: OWNER_WORK, op: 'send', request: REQ, ready: () => false });
    assert.equal(away.verdict, 'not_ready');
    // Sanity mid-sequence: a current running owner still executes.
    const live = await h.store.reserve({
      actionId: 'w-7:send:2', owner: OWNER_WORK, op: 'send', request: REQ });
    assert.equal(live.verdict, 'execute');
    // Work row finished → fenced.
    await h.pool.query(`UPDATE bridge_work SET state='done' WHERE id=7`);
    const notRunning = await h.store.reserve({
      actionId: 'w-7:send:3', owner: OWNER_WORK, op: 'send', request: REQ });
    assert.equal(notRunning.verdict, 'denied');
    // Unknown work id → fenced, never guessed.
    const ghost = await h.store.reserve({
      actionId: 'w-99:send:0', owner: { kind: 'work', id: 'w-99', generation: 0 }, op: 'send', request: REQ });
    assert.equal(ghost.verdict, 'denied');
    // Different target conversation than the work row's → fenced.
    await h.pool.query(`UPDATE bridge_work SET state='running' WHERE id=7`);
    const wrongConv = await h.store.reserve({
      actionId: 'w-7:send:4', owner: OWNER_WORK, op: 'send',
      request: { ...REQ, target: { kind: 'dm', id: 'conv-OTHER' } } });
    assert.equal(wrongConv.verdict, 'denied');
    const { rows } = await h.pool.query('SELECT action_id FROM bridge_action');
    assert.deepEqual(rows.map((row) => row.action_id), ['w-7:send:2']);
  } finally { await h.stop(); }
});

test('real pg: scoped get/finish + CAS — one bridge cannot see or overwrite another', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    await h.pool.query(
      `INSERT INTO bridge_work (id, kind, ordinal, platform, account_key, conversation_id, state, generation, payload, lease_owner, leased_until)
       VALUES (7, 'send', 0, 'whatsapp', 'acct-real', 'conv-1', 'running', 3, '{}', 'w-test', now() + interval '5 minutes')`);
    const args = { actionId: 'w-7:send:0', owner: OWNER_WORK, op: 'send', request: REQ };
    await h.store.reserve(args);
    // The OTHER account's store sees nothing and writes nothing.
    assert.equal(await h.other.get('w-7:send:0'), null);
    assert.equal(await h.other.finish('w-7:send:0', 'confirmed', { platformRef: 'x' }), 0);
    // The work is not the other account's, so the same id is denied to it, never taken over.
    assert.equal((await h.other.reserve(args)).verdict, 'denied');
    // CAS: a late finish cannot overwrite the terminal verdict.
    assert.equal(await h.store.finish('w-7:send:0', 'confirmed', { platformRef: '3EB0', platformMs: 5 }), 1);
    assert.equal(await h.store.finish('w-7:send:0', 'rejected', { error: { kind: 'late' } }), 0);
    assert.equal(await h.store.finish('w-7:send:0', 'started', {}), 0);
    const row = await h.store.get('w-7:send:0');
    assert.equal(row.state, 'confirmed');
    assert.equal(row.platform_ref, '3EB0');
    assert.ok(row.completed_at);
  } finally { await h.stop(); }
});

test('real pg: requestHash is canonical-JSON stable', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    // Key order must not matter — the app hashes the same canonical shape.
    const a = requestHash({ target: { kind: 'dm', id: 'c' }, text: 'x', emoji: '👀' });
    const b = requestHash({ emoji: '👀', text: 'x', target: { id: 'c', kind: 'dm' } });
    assert.equal(a, b);
    assert.match(a, /^[0-9a-f]{64}$/);
  } finally { await h.stop(); }
});

test('real pg: non-work owner parity — otp/live/receipt/lease against real rows', { skip: !havePg, timeout: 90000 }, async () => {
  const h = await pgHarness();
  try {
    const CID = generatedChallenge0;
    await h.pool.query(
      `INSERT INTO otp_challenge (challenge_id, person_id, purpose, platform, code_hash, issued_at, expires_at)
       VALUES ($1, 'person-1', 'sign_in', 'whatsapp', '00', now(), now() + interval '10 minutes')`, [CID]);
    await h.pool.query(
      `INSERT INTO messages (platform, conversation_id, is_nora, delivery_status, raw_json)
       VALUES ('whatsapp', 'conv-1', 1, 'pending', $1)`, [JSON.stringify({ tag_id: `otp-${CID}` })]);

    // otp_challenge → execute, message_id persisted, request rests redacted.
    const otp = await h.store.reserve({ actionId: 'otp-r1',
      owner: { kind: 'otp_challenge', id: CID, generation: null }, op: 'send',
      request: { ...REQ, text: 'code 123456' } });
    assert.equal(otp.verdict, 'execute');
    const otpRow = await h.store.get('otp-r1');
    assert.ok(Number(otpRow.message_id) > 0);  // int8 arrives as a string
    assert.equal(otpRow.request.text, '[redacted]');
    // The hash is over the redacted text: a second text on the id replays, never sent.
    assert.equal(otpRow.request_hash, requestHash({ ...REQ, text: '[redacted]' }));
    const again = await h.store.reserve({ actionId: 'otp-r1',
      owner: { kind: 'otp_challenge', id: CID, generation: null }, op: 'send',
      request: { ...REQ, text: 'code 999999' } });
    assert.equal(again.verdict, 'replay');
    // A request whose code no sender has made is no owner; its claim makes it one.
    const UNCODED = generatedChallenge1;
    await h.pool.query(
      `INSERT INTO otp_challenge (challenge_id, person_id, purpose, platform, issued_at, expires_at)
       VALUES ($1, 'person-1', 'sign_in', 'whatsapp', now(), now() + interval '10 minutes')`, [UNCODED]);
    await h.pool.query(
      `INSERT INTO messages (platform, conversation_id, is_nora, delivery_status, raw_json)
       VALUES ('whatsapp', 'conv-1', 1, 'pending', $1)`, [JSON.stringify({ tag_id: `otp-${UNCODED}` })]);
    const early = await h.store.reserve({ actionId: 'otp-r3',
      owner: { kind: 'otp_challenge', id: UNCODED, generation: null }, op: 'send', request: REQ });
    assert.equal(early.verdict, 'denied');
    await h.pool.query(`INSERT INTO otp_claim (challenge_id, code_hash) VALUES ($1, $2)`,
      [UNCODED, 'a'.repeat(64)]);
    const claimed = await h.store.reserve({ actionId: 'otp-r4',
      owner: { kind: 'otp_challenge', id: UNCODED, generation: null }, op: 'send', request: REQ });
    assert.equal(claimed.verdict, 'execute');
    // A request closed without a code, its account having changed, is no owner either.
    const CLOSED = generatedChallenge2;
    await h.pool.query(
      `INSERT INTO otp_challenge (challenge_id, person_id, purpose, platform, issued_at, expires_at)
       VALUES ($1, 'person-1', 'sign_in', 'whatsapp', now(), now() + interval '10 minutes')`, [CLOSED]);
    await h.pool.query(
      `INSERT INTO messages (platform, conversation_id, is_nora, delivery_status, raw_json)
       VALUES ('whatsapp', 'conv-1', 1, 'pending', $1)`, [JSON.stringify({ tag_id: `otp-${CLOSED}` })]);
    await h.pool.query(`INSERT INTO otp_claim (challenge_id, code_hash) VALUES ($1, NULL)`, [CLOSED]);
    const shut = await h.store.reserve({ actionId: 'otp-r5',
      owner: { kind: 'otp_challenge', id: CLOSED, generation: null }, op: 'send', request: REQ });
    assert.equal(shut.verdict, 'denied');
    // Expired challenge → fenced.
    await h.pool.query(`UPDATE otp_challenge SET expires_at = now() - interval '1 minute' WHERE challenge_id = $1`, [CID]);
    const dead = await h.store.reserve({ actionId: 'otp-r2',
      owner: { kind: 'otp_challenge', id: CID, generation: null }, op: 'send', request: REQ });
    assert.equal(dead.verdict, 'denied');

    // live_invocation → the named pending row, scoped by platform+conversation.
    const li = await h.store.reserve({ actionId: 'li-r1',
      owner: { kind: 'live_invocation', id: String(otpRow.message_id), generation: null },
      op: 'send', request: REQ });
    assert.equal(li.verdict, 'execute');
    // A foreign-platform row is not an owner.
    await h.pool.query(
      `INSERT INTO messages (platform, conversation_id, is_nora, delivery_status, raw_json)
       VALUES ('signal', 'conv-1', 1, 'pending', '{}')`);
    const foreign = await h.pool.query(`SELECT max(id) AS id FROM messages`);
    const alien = await h.store.reserve({ actionId: 'li-r2',
      owner: { kind: 'live_invocation', id: String(foreign.rows[0].id), generation: null },
      op: 'send', request: REQ });
    assert.equal(alien.verdict, 'denied');

    // event_receipt → journal intents injected; terminal event revokes.
    const recStore = new ActionStore(h.pool, { platform: 'whatsapp', accountKey: 'acct-real',
      receiptIntents: () => new Set(['v1:zzz']) });
    const minted = await recStore.reserve({ actionId: 'er-r1',
      owner: { kind: 'event_receipt', id: 'v1:ghost', generation: null }, op: 'react', request: REQ });
    assert.equal(minted.reason, 'no_journaled_receipt_intent');
    const ok = await recStore.reserve({ actionId: 'er-r2',
      owner: { kind: 'event_receipt', id: 'v1:zzz', generation: null }, op: 'react', request: REQ });
    assert.equal(ok.verdict, 'execute');
    await h.pool.query(
      `INSERT INTO bridge_event (id, platform, account_key, conversation_id, source_digest, state)
       VALUES ('e-real', 'whatsapp', 'acct-real', 'conv-1', 'v1:zzz', 'done')`);
    const revoked = await recStore.reserve({ actionId: 'er-r3',
      owner: { kind: 'event_receipt', id: 'v1:zzz', generation: null }, op: 'react', request: REQ });
    assert.equal(revoked.reason, 'receipt_event_terminal');

    // Lease-dead running work → fenced on the DB clock, sweep or no sweep.
    await h.pool.query(
      `INSERT INTO bridge_work (id, kind, ordinal, platform, account_key, conversation_id, state, generation, payload, lease_owner, leased_until)
       VALUES (8, 'send', 0, 'whatsapp', 'acct-real', 'conv-1', 'running', 3, '{}', 'w-dead', now() - interval '1 minute')`);
    const lapsed = await h.store.reserve({ actionId: 'w-8:send:0',
      owner: { kind: 'work', id: 'w-8', generation: 3 }, op: 'send', request: REQ });
    assert.deepEqual(lapsed, { verdict: 'denied', reason: 'lease_expired' });

    // unfinishedSources reports only non-terminal bridge_event rows for this bridge account.
    await h.pool.query(
      `INSERT INTO bridge_event (id, platform, account_key, conversation_id, source_digest, state)
       VALUES ('e-open', 'whatsapp', 'acct-real', 'conv-1', 'dig-open', 'open'),
              ('e-other', 'whatsapp', 'acct-other', 'conv-1', 'dig-other', 'open')`);
    const unfinished = await h.store.unfinishedSources();
    assert.deepEqual([...unfinished], ['dig-open']);
  } finally { await h.stop(); }
});
