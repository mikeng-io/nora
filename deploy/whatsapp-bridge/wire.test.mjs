/** Frozen-wire parity tests against CPython vectors: canonical JSON, envelope, intake, journal. */
import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import { mkdtempSync, rmSync, statSync, writeFileSync, appendFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { canonicalJson } from './canon.js';
import {
  buildEnvelope, canonicalDigest, canonicalSourceKey, eventId, validateTraceparent,
} from './envelope.js';
import { Journal, JournalError } from './journal.js';
import {
  EventSetAside, IntakeProducer, IntakeRefusedError, IntakeSpool,
  IntakeUnavailableError, intakeFromEnv, sendable, wireOk,
} from './intake.js';
import { requestHash } from './store.js';

// -- canonical JSON (Python json.dumps parity) --------------------------------

test('canonicalJson matches Python sort_keys+separators+ensure_ascii', () => {
  // Vector: python3 json.dumps({...}, sort_keys=True, separators=(",",":"))
  assert.equal(
    canonicalJson({
      emoji: '👍', remove: false,
      target: { id: '152099@g.us', kind: 'group' },
      to_author: '+85290000100', to_message_id: '3EB0F1', to_timestamp: 1730300000000,
    }),
    '{"emoji":"\\ud83d\\udc4d","remove":false,"target":{"id":"152099@g.us","kind":"group"},'
    + '"to_author":"+85290000100","to_message_id":"3EB0F1","to_timestamp":1730300000000}',
  );
  assert.equal(
    canonicalJson({ text: '你好 héllo 👍', n: 5, f: 1.5, nil: null, arr: [1, 'x'], b: true }),
    '{"arr":[1,"x"],"b":true,"f":1.5,"n":5,"nil":null,"text":"\\u4f60\\u597d h\\u00e9llo \\ud83d\\udc4d"}',
  );
});

test('requestHash matches the Python bridge_store digest', () => {
  // Vector: hashlib.sha256(canonical_json.encode()).hexdigest()
  const req = {
    emoji: '👍', remove: false,
    target: { id: '152099@g.us', kind: 'group' },
    to_author: '+85290000100', to_message_id: '3EB0F1', to_timestamp: 1730300000000,
  };
  assert.equal(
    requestHash(req),
    '0094a6fb5dcc9291fef406d3cabf19e12ce66d7859dbd18983dddd5b3207b659',
  );
});

test('canonicalJson refuses values Python could not hash identically', () => {
  assert.throws(() => canonicalJson({ n: 2 ** 60 }), /safe range/);
  assert.throws(() => canonicalJson({ n: NaN }), /non-finite/);
  assert.throws(() => canonicalJson({ f: () => {} }), /unserializable/);
});

// -- source identity ------------------------------------------------------------

const KEY = Buffer.alloc(32, 0xa1);
const SK = 'whatsapp\x1facct-1\x1f152099000000000000@g.us\x1fmessage\x1fm:3EB0F1:+85290000100';

test('canonicalSourceKey joins U+001F and validates kinds/parts', () => {
  assert.equal(
    canonicalSourceKey({
      platform: 'whatsapp', accountKey: 'acct-1',
      conversationId: '152099000000000000@g.us', kind: 'message',
      upstream: 'm:3EB0F1:+85290000100',
    }),
    SK,
  );
  assert.throws(() => canonicalSourceKey({
    platform: 'whatsapp', accountKey: 'a', conversationId: 'c', kind: 'nope', upstream: 'u',
  }), /unknown bridge kind/);
  assert.throws(() => canonicalSourceKey({
    platform: 'whatsapp', accountKey: 'a', conversationId: 'c', kind: 'message', upstream: 'x\x1fy',
  }), /separator-free/);
});

test('event_id and canonical_digest match the generated vectors', () => {
  // Vectors: hmac.new(key, sk, sha256).hexdigest() / sha256(sk).hexdigest()
  assert.equal(
    eventId(SK, KEY, 2),
    'v2:3f7097256a174991eb2a6e9449590d80b38c653cff1c5e43b6385bf4760bcf72',
  );
  assert.equal(
    canonicalDigest(SK),
    'c1b63d308396a11f9c876a807d3a154127bc3e78cee43247bb08e63baaa0bd9f',
  );
  // A key rotation mints a NEW ALIAS of the same source — digests agree.
  assert.equal(canonicalDigest(SK), canonicalDigest(SK));
  assert.notEqual(eventId(SK, KEY, 2), eventId(SK, KEY, 3));
});

test('traceparent validation accepts spec shapes only', () => {
  assert.equal(validateTraceparent('00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'), true);
  assert.equal(validateTraceparent('ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'), false);
  assert.equal(validateTraceparent('00-short-00f067aa0ba902b7-01'), false);
  assert.equal(validateTraceparent(42), false);
});

test('buildEnvelope emits every required field with clean trace', () => {
  const env = buildEnvelope({
    platform: 'whatsapp', accountKey: 'acct-1', kind: 'message',
    upstream: 'm:3EB0F1:+85290000100',
    conversationId: '152099000000000000@g.us', conversationType: 'group',
    senderId: '+85290000100', senderName: 'Someone',
    sentMs: 1730300000000, receivedMs: 1730300000120, queuedMs: 1730300000125,
    timeQuality: 'upstream', message: { body: 'hi' },
    attachments: [{ key: 'abc', media_type: 'image/png', file_name: null, size: 3 }],
    trace: { traceparent: '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
      tracestate: 'x=1', bogus: 'dropped' },
    receipt: null, admissionRev: 3, correlationKey: KEY, keyVersion: 1,
  });
  for (const f of ['v', 'platform', 'account_key', 'kind', 'source_key', 'event_id',
    'conversation_id', 'conversation_type', 'sender_id', 'sender_name', 'sent_ms',
    'received_ms', 'queued_ms', 'time_quality', 'message', 'attachments', 'trace',
    'receipt', 'admission_rev']) {
    assert.ok(f in env, `missing ${f}`);
  }
  assert.equal(env.v, 1);
  assert.equal(env.source_key, SK);
  assert.equal(env.event_id, eventId(SK, KEY, 1));
  assert.deepEqual(Object.keys(env.trace).sort(), ['traceparent', 'tracestate']);
});

// -- intake contract -----------------------------------------------------------

test('intakeFromEnv requires URL and credential, rejecting malformed URLs', () => {
  assert.throws(() => intakeFromEnv({}), /NORA_BRIDGE_INTAKE_URL is not set/);
  assert.throws(() => intakeFromEnv({ NORA_BRIDGE_INTAKE_URL: 'http://nora:9110' }), /NORA_BRIDGE_INTAKE_CREDENTIAL is not set/);
  assert.throws(() => intakeFromEnv({
    NORA_BRIDGE_INTAKE_URL: 'ftp://nora:9110', NORA_BRIDGE_INTAKE_CREDENTIAL: 'tok',
  }), /http or https/);
  assert.deepEqual(intakeFromEnv({
    NORA_BRIDGE_INTAKE_URL: 'http://nora:9110/', NORA_BRIDGE_INTAKE_CREDENTIAL: 'tok',
  }), { url: 'http://nora:9110', credential: 'tok' });
});

test('sendable rejects null bytes, lone surrogates, deep nesting, and oversized ids', () => {
  assert.equal(sendable({ event_id: 'v1:ok', body: 'hi' }), true);
  assert.equal(sendable({ event_id: 'v1:ok', body: 'nul\x00byte' }), false);
  assert.equal(sendable({ event_id: 'v1:ok', body: '\ud800' }), false);
  assert.equal(sendable({ event_id: 'x'.repeat(129) }), false);
  let deep = {};
  let cur = deep;
  for (let i = 0; i < 40; i += 1) { cur.a = {}; cur = cur.a; }
  assert.equal(wireOk(deep), false);
});

test('IntakeProducer posts event to /v1/intake/operations and returns canonical event id', async () => {
  const dir = tmpDir();
  try {
    const calls = [];
    const fetchImpl = async (url, init) => {
      calls.push({ url, headers: init.headers, body: JSON.parse(init.body) });
      return new Response(JSON.stringify({
        outcome: 'complete', payload: { event_id: 'v1:canonical' },
      }), { status: 201, headers: { 'content-type': 'application/json' } });
    };
    const spool = new IntakeSpool(path.join(dir, 'intake'));
    const producer = new IntakeProducer({
      url: 'http://nora.internal:9110', credential: 'secret-tok', spool, fetchImpl,
    });
    const res = await producer.enqueue({ event_id: 'v2:alias', source_key: 'SK', message: { body: 'hi' } });
    assert.deepEqual(res, { streamId: 'intake', eventId: 'v1:canonical' });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, 'http://nora.internal:9110/v1/intake/operations');
    assert.equal(calls[0].headers.Authorization, 'Bearer secret-tok');
    assert.equal(calls[0].body.kind, 'event');
    assert.equal(calls[0].body.id, 'v2:alias');
    assert.equal(producer.report().intake_refused, null);
    assert.equal(producer.report().set_aside, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('IntakeProducer sets aside unsendable or event-refused payloads, and holds installation refusals', async () => {
  const dir = tmpDir();
  try {
    const spool = new IntakeSpool(path.join(dir, 'intake'));
    let response = null;
    const producer = new IntakeProducer({
      url: 'http://nora:9110', credential: 'tok', spool,
      fetchImpl: async () => response,
    });
    // Event refused with outcome=rejected → set aside in spool, throws EventSetAside
    response = new Response(JSON.stringify({
      outcome: 'rejected', payload: { reason: 'bad_envelope' },
    }), { status: 200 });
    await assert.rejects(
      () => producer.enqueue({ event_id: 'v1:bad', source_key: 'SK' }),
      EventSetAside,
    );
    assert.equal(spool.setAsideEntries().length, 1);
    assert.equal(producer.report().set_aside, 1);

    // Installation refusal (401) → throws IntakeRefusedError, nothing set aside
    response = new Response(JSON.stringify({ error: 'unauthorized' }), { status: 401 });
    await assert.rejects(
      () => producer.enqueue({ event_id: 'v1:auth', source_key: 'SK2' }),
      IntakeRefusedError,
    );
    assert.equal(spool.setAsideEntries().length, 1);
    assert.equal(producer.report().intake_refused, 'not_signed_in');

    // Transient 503 → throws IntakeUnavailableError
    response = new Response('down', { status: 503 });
    await assert.rejects(
      () => producer.enqueue({ event_id: 'v1:down', source_key: 'SK3' }),
      IntakeUnavailableError,
    );

    // Resend set-aside once operator writes resend marker and Nora accepts
    writeFileSync(spool.resendPath, '');
    response = new Response(JSON.stringify({
      outcome: 'complete', payload: { event_id: 'v1:bad' },
    }), { status: 201 });
    await producer.resendSetAside();
    assert.equal(spool.setAsideEntries().length, 0);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

// -- journal contract -----------------------------------------------------------

function tmpDir() { return mkdtempSync(path.join(tmpdir(), 'journal-')); }

test('journal capacity is checked on the file actually opened for append', (t) => {
  const dir = tmpDir();
  const file = path.join(dir, 'capture');
  const nativeOpen = fs.openSync;
  let replaced = false;
  try {
    writeFileSync(file, '');
    t.mock.method(fs, 'openSync', (name, flags, ...args) => {
      if (name === file && flags === 'a' && !replaced) {
        replaced = true;
        const large = new Journal(`${file}.replacement`);
        large.append({ filler: 'x'.repeat(65) });
        fs.renameSync(`${file}.replacement`, file);
      }
      return nativeOpen(name, flags, ...args);
    });
    syncBuiltinESMExports();
    assert.throws(() => new Journal(file, { maxBytes: 64 }).append({ probe: true }), /capacity/);
    assert.equal(replaced, true);
    assert.equal(new Journal(file).recover().length, 1);
  } finally {
    t.mock.restoreAll();
    syncBuiltinESMExports();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('journal lines match the frozen <len> <crc32> <json> format', () => {
  const dir = tmpDir();
  try {
    const j = new Journal(path.join(dir, 'j.log'));
    j.append({ probe: true });
    const raw = readFileSync(j.path);
    // Vector: python zlib.crc32 of the payload bytes.
    assert.deepEqual(raw, Buffer.from('14 3139119017 {"probe":true}\n'));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('recover: two valid records, torn tail truncates, interior corruption refuses', () => {
  const dir = tmpDir();
  try {
    const file = path.join(dir, 'j.log');
    const j = new Journal(file);
    j.append({ a: 1 });
    j.append({ b: 2 });
    assert.equal(j.recover().length, 2);
    // Torn tail: unterminated garbage after valid records → prefix survives.
    appendFileSync(file, Buffer.from('99 1 {"partial'));
    assert.equal(j.recover().length, 2);
    // Interior corruption: bad line WITH valid data after it → refuse.
    const [whole] = readFileSync(file, 'utf8').split('\n');
    appendFileSync(file, Buffer.from(`garbage line nope\n${whole}\n`));
    assert.throws(() => j.recover(), JournalError);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

for (const [what, torn] of [['half a line', '99 1 {"envel'], ['a whole line that is wrong', '99 1 {"a":1}\n']]) {
  test(`${what} left by a crash is taken away before a new process writes`, () => {
    const dir = tmpDir();
    try {
      const file = path.join(dir, 'j.log');
      new Journal(file).append({ a: 1 });
      appendFileSync(file, torn);
      const next = new Journal(file);
      next.probe();
      next.append({ b: 2 });
      assert.deepEqual(new Journal(file).recover(), [{ a: 1 }, { probe: true }, { b: 2 }]);
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
}

/** Run `during` on a disk that takes half of a line and then no more. */
function onAFullDisk(t, during) {
  const write = fs.writeSync;
  t.mock.method(fs, 'writeSync', (fd, bytes, at = 0) => {
    write(fd, bytes, at, Math.floor((bytes.length - at) / 2));
    throw Object.assign(new Error('no space left on device'), { code: 'ENOSPC' });
  });
  syncBuiltinESMExports();
  try { during(); } finally { t.mock.restoreAll(); syncBuiltinESMExports(); }
}

test('a full disk: what is held goes on, is written first, and leaves no half line', async (t) => {
  const dir = tmpDir();
  try {
    const file = path.join(dir, 'j.log');
    const j = new Journal(file, { mostHeld: 2 });
    j.append({ a: 1 });
    let shortened;
    onAFullDisk(t, () => {
      j.append({ b: 2 }, { hold: true });
      j.append({ c: 3 }, { hold: true });
      assert.equal(j.unwritable, true);
      assert.deepEqual(j.recover(), [{ a: 1 }, { b: 2 }, { c: 3 }]);
      assert.throws(() => j.append({ d: 4 }, { hold: true }), JournalError); // memory is full too
      assert.throws(() => j.append({ d: 4 }), JournalError);
      shortened = j.without(new Set([0]), 1);
    });
    assert.equal(await shortened, false, 'what waits in memory would be written twice');
    j.append({ e: 5 });
    assert.equal(j.unwritable, false);
    assert.deepEqual(new Journal(file).recover(), [{ a: 1 }, { b: 2 }, { c: 3 }, { e: 5 }]);
    const taking = j.without(new Set([0, 1, 2]), 4);
    j.append({ f: 6 });
    assert.equal(await taking, true);
    assert.equal(await j.without(new Set(), 2), true, 'it knows where the shorter one ends');
    assert.deepEqual(new Journal(file).recover(), [{ e: 5 }, { f: 6 }]);
    j.append({ g: 7 });
    assert.deepEqual(new Journal(file).recover(), [{ e: 5 }, { f: 6 }, { g: 7 }]);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('a journal that cannot be read is a broken journal, whatever the disk calls it', () => {
  const dir = tmpDir();
  try { assert.throws(() => new Journal(dir).recover(), JournalError); } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('plan() phases: enqueue-pending, receipt-pending, settled — in order', () => {
  const j = new Journal('/nonexistent');
  const records = [
    { probe: true },
    { envelope: { event_id: 'v1:a' } },
    { enqueued: { event_id: 'v1:a', stream_id: 'intake', orig_event_id: 'v1:a' } },
    { envelope: { event_id: 'v1:b' }, react: { emoji: '👍' } },
    { enqueued: { event_id: 'v1:b', stream_id: 'intake', orig_event_id: 'v1:b' } },
    { envelope: { event_id: 'v1:c' }, react: { emoji: '👍' } },
    { ambiguous: { stanza_id: 'X' } },
    { envelope: { event_id: 'v1:d' }, react: { emoji: '👍' } },
    { enqueued: { event_id: 'v1:d', stream_id: 'intake', orig_event_id: 'v1:d' } },
    { receipted: { event_id: 'v1:d', action_id: 'v1:d:react:0', state: 'confirmed' } },
    // An older Redis stream id mark is NOT handed over to intake and must be re-posted.
    { envelope: { event_id: 'v1:legacy' } },
    { enqueued: { event_id: 'v1:legacy', stream_id: '1700000000000-0', orig_event_id: 'v1:legacy' } },
  ];
  const plan = j.plan(records);
  assert.deepEqual(plan.work.map((w) => w.envelope.event_id), ['v1:b', 'v1:c', 'v1:legacy']);
  assert.equal(plan.pendingEnqueues, 2);
  assert.equal(plan.pendingReceipts, 2);
  assert.equal(plan.work[0].enqueued.stream_id, 'intake');
  assert.equal(plan.work[1].enqueued, null);
  assert.equal(plan.work[2].enqueued, null);
});

test('IntakeSpool uses private permissions and IntakeProducer caps oversized answers', async () => {
  const dir = tmpDir();
  try {
    const spool = new IntakeSpool(path.join(dir, 'intake'));
    spool.setAside({ event_id: 'v1:priv', source_key: 'sk' }, 'broken', 1000);
    assert.equal(statSync(spool.directory).mode & 0o777, 0o700);
    assert.equal(statSync(spool.setAsidePath).mode & 0o777, 0o600);
    const producer = new IntakeProducer({
      url: 'http://nora:9110', credential: 'tok', spool,
      fetchImpl: async () => new Response(
        `{"outcome":"complete","payload":{"event_id":"${'a'.repeat(1100000)}"}}`, { status: 201 },
      ),
    });
    await assert.rejects(() => producer.handOver({ event_id: 'v1:big-resp' }), IntakeUnavailableError);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('IntakeSpool.setAside adds a separator newline when the existing file has no trailing newline', () => {
  const dir = tmpDir();
  try {
    const spool = new IntakeSpool(path.join(dir, 'intake'));
    fs.mkdirSync(spool.directory, { recursive: true, mode: 0o700 });
    writeFileSync(spool.setAsidePath, JSON.stringify({
      at_ms: 1000, reason: 'broken', envelope: { event_id: 'v1:first' },
    }));
    spool.setAside({ event_id: 'v1:second', source_key: 'sk2' }, 'too_large', 2000);
    const reloaded = new IntakeSpool(path.join(dir, 'intake')).setAsideEntries();
    assert.deepEqual(reloaded.map((e) => e.envelope.event_id), ['v1:first', 'v1:second']);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('journal capacity refuses instead of dropping oldest', () => {
  const dir = tmpDir();
  try {
    const j = new Journal(path.join(dir, 'j.log'), { maxBytes: 80 });
    j.append({ probe: true });                    // 24 bytes
    j.append({ envelope: { event_id: 'v1:big' } }); // 46 → 70 total
    assert.throws(() => j.append({ more: 'data'.repeat(10) }), JournalError);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
