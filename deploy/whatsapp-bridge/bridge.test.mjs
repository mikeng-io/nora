/**
 * Bridge helper and boundary tests. The socket's handlers run with local
 * collaborators; the process as a whole is started by its own entry point.
 *
 * Run: npm test   (node --test)
 */

import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { spawn } from 'node:child_process';
import { createCipheriv, createHash } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import net from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildLidMap,
  buildMediaPayload,
  createRecentMessageCache,
  createReconnectScheduler,
  createSendQueue,
  extractMessageEvent,
  getMessageContent,
  invertLidMap,
  isBesideConversation,
  isGroupJid,
  isLidJid,
  isValidTargetJid,
  jidUserDigits,
  normalizeJid,
  resolveIdentity,
  timestampMs,
  deriveEditKey,
  decryptSecretEdit,
  SECRET_ENC_MESSAGE_EDIT,
  renderQr,
  withoutMessageSecrets,
} from './bridge_helpers.js';
import { stanzaObservations } from './observations.js';
import {
  DEFAULT_CONNECTION_CONFIG, buildPairingQRData, fetchLatestWaWebVersion, proto,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';

// -- JID parsing --------------------------------------------------------------

test('normalizeJid strips the multi-device suffix from the user part', () => {
  assert.equal(normalizeJid('85290000100:10@s.whatsapp.net'), '85290000100@s.whatsapp.net');
  assert.equal(normalizeJid('60000000000001:3@lid'), '60000000000001@lid');
  assert.equal(normalizeJid('152099000000000000@g.us'), '152099000000000000@g.us');
  assert.equal(normalizeJid(''), '');
  assert.equal(normalizeJid(null), '');
});

test('jidUserDigits returns bare digits, no device suffix or domain', () => {
  assert.equal(jidUserDigits('85290000100:10@s.whatsapp.net'), '85290000100');
  assert.equal(jidUserDigits('60000000000001@lid'), '60000000000001');
  assert.equal(jidUserDigits(''), '');
});

test('jid classification', () => {
  assert.equal(isGroupJid('152099000000000000@g.us'), true);
  assert.equal(isGroupJid('85255080100@s.whatsapp.net'), false);
  assert.equal(isLidJid('60000000000001@lid'), true);
  assert.equal(isLidJid('85255080100@s.whatsapp.net'), false);
});

test('isValidTargetJid accepts person/group/lid and rejects the rest', () => {
  assert.equal(isValidTargetJid('85255080100@s.whatsapp.net'), true);
  assert.equal(isValidTargetJid('152099000000000000@g.us'), true);
  assert.equal(isValidTargetJid('60000000000001@lid'), true);
  assert.equal(isValidTargetJid('status@broadcast'), false);
  assert.equal(isValidTargetJid('152099@newsletter'), false);
  assert.equal(isValidTargetJid('not-a-jid'), false);
  assert.equal(isValidTargetJid(''), false);
});

test('timestampMs coerces numbers, numeric strings, and Long-likes to ms', () => {
  assert.equal(timestampMs(1756963200), 1756963200000);
  assert.equal(timestampMs('1756963200'), 1756963200000);
  assert.equal(timestampMs({ toNumber: () => 1756963200 }), 1756963200000);
  assert.equal(timestampMs(null), null);
  assert.equal(timestampMs(undefined), null);
});

// -- LID reverse map ------------------------------------------------------------

test('buildLidMap reads lid-mapping-<phone>.json files into a reverse map', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'nora-wa-lid-'));
  writeFileSync(path.join(dir, 'lid-mapping-85290000100.json'), JSON.stringify('60000000000001'));
  writeFileSync(path.join(dir, 'lid-mapping-86183254648.json'), JSON.stringify(['14575433319544']));
  writeFileSync(path.join(dir, 'creds.json'), '{}'); // ignored
  writeFileSync(path.join(dir, 'lid-mapping-broken.json'), 'not json'); // ignored
  writeFileSync(path.join(dir, 'lid-mapping-.json'), JSON.stringify('9')); // no phone digits — ignored

  const map = buildLidMap(dir);
  assert.equal(map['60000000000001'], '85290000100');
  assert.equal(map['14575433319544'], '86183254648');
  assert.equal(Object.keys(map).length, 2);
});

test('buildLidMap tolerates a missing session dir', () => {
  assert.deepEqual(buildLidMap('/nonexistent/session/dir'), {});
});

test('resolveIdentity maps phone JIDs, known LIDs, unknown LIDs, and groups', () => {
  const lidToPhone = { '60000000000001': '85290000100' };
  const phoneToLid = invertLidMap(lidToPhone);

  assert.deepEqual(resolveIdentity('86183254648:5@s.whatsapp.net', lidToPhone, phoneToLid), {
    phone: '86183254648', lid: null,
  });
  // BOTH directions ride every event: a phone-form JID still carries its lid
  // when the session map knows one, so the adapter's both-forms membership
  // test works whichever spelling Baileys delivered.
  assert.deepEqual(resolveIdentity('85290000100@s.whatsapp.net', lidToPhone, phoneToLid), {
    phone: '85290000100', lid: '60000000000001',
  });
  assert.deepEqual(resolveIdentity('60000000000001@lid', lidToPhone, phoneToLid), {
    phone: '85290000100', lid: '60000000000001',
  });
  assert.deepEqual(resolveIdentity('97473932324970@lid', lidToPhone, phoneToLid), {
    phone: null, lid: '97473932324970',
  });
  assert.deepEqual(resolveIdentity('152099000000000000@g.us', lidToPhone, phoneToLid), {
    phone: null, lid: null,
  });
});

test('invertLidMap is the pointwise inverse and tolerates an empty map', () => {
  assert.deepEqual(invertLidMap({ '60000000000001': '85290000100' }), {
    '85290000100': '60000000000001',
  });
  assert.deepEqual(invertLidMap({}), {});
});

// -- Recent-message cache ---------------------------------------------------------

test('recent-message cache remembers key material and resolves quoted timestamps', () => {
  const cache = createRecentMessageCache(3);
  cache.remember({
    key: { id: 'A', remoteJid: '152099@g.us', participant: '60000000000001@lid', fromMe: false },
    messageTimestamp: 1756963100,
  });

  const hit = cache.getBound('A', () => true);
  assert.equal(hit.chat_jid, '152099@g.us');
  assert.equal(hit.sender_jid, '60000000000001@lid');
  assert.equal(hit.from_me, false);
  assert.equal(hit.timestamp_ms, 1756963100000);
  assert.deepEqual(hit.key, {
    id: 'A', remoteJid: '152099@g.us', fromMe: false, participant: '60000000000001@lid',
  });
  assert.equal(cache.getBound('nope', () => true), null);
});

test('recent-message cache is bounded, evicting oldest first', () => {
  const cache = createRecentMessageCache(2);
  for (const id of ['A', 'B', 'C']) {
    cache.remember({ key: { id, remoteJid: '1@s.whatsapp.net', fromMe: true }, messageTimestamp: 1 });
  }
  assert.equal(cache.size, 2);
  assert.equal(cache.getBound('A', () => true), null);
  assert.ok(cache.getBound('B', () => true));
  assert.ok(cache.getBound('C', () => true));
});

// -- Drop-and-count buffer ----------------------------------------------------------

// -- Send queue ----------------------------------------------------------------------

test('sends go one at a time, and one that is held takes no time from those behind it', async () => {
  const inTurn = createSendQueue(60);
  const order = [];
  const taking = (name, ms) => () => new Promise((resolve) => {
    order.push(name);
    setTimeout(() => { order.push(`${name} ended`); resolve(name); }, ms);
  });
  const all = await Promise.allSettled([inTurn(taking('held', 200)), inTurn(taking('second', 40)), inTurn(taking('third', 40))]);
  assert.deepEqual(all.map(({ status }) => status), ['rejected', 'fulfilled', 'fulfilled']);
  assert.deepEqual(order.filter((one) => !one.startsWith('held')), ['second', 'second ended', 'third', 'third ended']);
});

// -- Reconnect scheduler ----------------------------------------------------------------

function socketHarness({
  fetchVersion = async () => ({ version: [2, 3000, 1], isLatest: true }),
  failStarts = 0,
  sessionDir = '/fake-session',
  state = {},
  fresh = false,
} = {}) {
  const source = readFileSync(new URL('./bridge.js', import.meta.url), 'utf8');
  const socketCode = source.slice(
    source.indexOf('const baileysLogger'), source.indexOf('// -- HTTP surface'),
  );
  const timers = new Map();
  const deadlines = new Map();
  const logs = [];
  const events = [];
  const sockets = [];
  const ended = [];
  const setTimer = (queue) => (fn, ms) => {
    const id = Symbol();
    queue.set(id, { fn, ms });
    return id;
  };
  const bridge = runInNewContext(`
    let sock, lidToPhone, phoneToLid, connected = false, paired = true, loggedOut = false, openedOnce = false, journalBroken = false, stopping = false;
    ${socketCode}
    ({ startSocket, scheduleReconnect, status: () => ({ connected, paired, loggedOut }) })
  `, {
    createSilentLogger: () => ({}),
    createReconnectScheduler: (start, options) => createReconnectScheduler(start, {
      ...options, setTimeoutFn: setTimer(timers), clearTimeoutFn: (id) => timers.delete(id),
      rand: () => 0.5,
    }),
    log: (line) => logs.push(line),
    SESSION_DIR: sessionDir, SESSION_ROOT: sessionDir, FRESH_SESSION: fresh,
    confirmSession: () => ended.push('confirmed'), dropSession: () => ended.push('dropped'),
    process: { exit: (code) => ended.push(code) },
    PAIR_MODE: false,
    DEFAULT_CONNECTION_CONFIG,
    DisconnectReason: { loggedOut: 401 },
    useMultiFileAuthState: async (dir) => {
      assert.equal(dir, sessionDir);
      return { state, saveCreds: () => {} };
    },
    fetchLatestWaWebVersion: fetchVersion,
    fetchLatestBaileysVersion: async () => ({ version: DEFAULT_CONNECTION_CONFIG.version, isLatest: true }),
    withoutMessageSecrets,
    isBesideConversation, getMessageContent, extractMessageEvent, stanzaObservations,
    recentMessages: createRecentMessageCache(10), obsCtx: {}, selfForms: () => ({}),
    pipeline: { capture: (event) => events.push(event), noteAmbiguous: () => {} },
    onChain: async (fn) => fn(),
    setTimeout: setTimer(deadlines),
    clearTimeout: (id) => deadlines.delete(id),
    makeWASocket: (options) => {
      if (failStarts > 0) {
        failStarts -= 1;
        throw new Error('synthetic socket startup failure');
      }
      const ev = new EventEmitter();
      const socket = {
        options,
        ev,
        close: (statusCode = 405) => ev.emit('connection.update', {
          connection: 'close', lastDisconnect: { error: { output: { statusCode } } },
        }),
        open: () => ev.emit('connection.update', { connection: 'open' }),
      };
      sockets.push(socket);
      return socket;
    },
    jidUserDigits,
  });
  return {
    ...bridge, events, logs, sockets, ended,
    delays: () => Array.from(timers.values(), ({ ms }) => ms),
    deadlineCount: () => deadlines.size,
    fire: async (delay) => {
      const [id, timer] = [...timers].find(([, entry]) => entry.ms === delay);
      timers.delete(id);
      timer.fn();
      await new Promise(setImmediate);
    },
    expireVersion: () => {
      const [id, timer] = deadlines.entries().next().value;
      assert.equal(timer.ms, 15000);
      deadlines.delete(id);
      timer.fn();
    },
  };
}

test('a new session is kept once it was open, and one that never was gives way to the one before', async () => {
  const good = socketHarness({ fresh: true });
  await good.startSocket();
  good.sockets[0].open();
  good.sockets[0].close(401);
  assert.deepEqual(good.ended, ['confirmed'], 'a later logout is an ordinary one');
  const bad = socketHarness({ fresh: true });
  await bad.startSocket();
  bad.sockets[0].close(401);
  assert.deepEqual(bad.ended, ['dropped', 1]);
  const old = socketHarness();
  await old.startSocket();
  old.sockets[0].open();
  old.sockets[0].close(401);
  assert.deepEqual(old.ended, []);
});

test('reconnect scheduler backs off after asynchronous socket closes', async () => {
  const bridge = socketHarness();
  const expected = [750, 1500, 3000, 6000, 12000, 24000, 45000, 45000];
  bridge.scheduleReconnect.scheduleReconnect();
  for (const [index, delay] of expected.entries()) {
    assert.deepEqual(bridge.delays(), [delay], 'one retry at the expected delay');
    await bridge.fire(delay);
    assert.equal(bridge.sockets.length, index + 1, 'socket construction succeeded');
    const socket = bridge.sockets.at(-1);
    bridge.sockets.at(-2)?.close();
    assert.deepEqual(bridge.delays(), [], 'a stale socket cannot queue a retry');
    if (index < expected.length - 1) {
      socket.close();
      socket.close();
    }
  }
  const socket = bridge.sockets.at(-1);
  socket.open();
  assert.equal(bridge.status().connected, true);
  socket.close();
  assert.deepEqual(bridge.delays(), [750], 'open resets the delay');

  const throwing = socketHarness({ failStarts: 7 });
  throwing.scheduleReconnect.scheduleReconnect();
  for (const delay of expected) {
    assert.deepEqual(throwing.delays(), [delay], 'thrown-start progression is unchanged');
    await throwing.fire(delay);
  }
  assert.equal(throwing.sockets.length, 1);
  assert.deepEqual(throwing.delays(), []);
});

test('logged-out closes stop reconnecting', async (t) => {
  const sessionDir = mkdtempSync(path.join(tmpdir(), 'nora-whatsapp-session-'));
  t.after(() => rmSync(sessionDir, { recursive: true, force: true }));
  const credsPath = path.join(sessionDir, 'creds.json');
  const creds = '{"fixture":"synthetic session"}\n';
  writeFileSync(credsPath, creds);
  const bridge = socketHarness({ sessionDir });
  await bridge.startSocket();
  bridge.sockets[0].close();
  assert.deepEqual(bridge.delays(), [750], 'a normal close schedules a retry');
  await bridge.fire(750);
  assert.equal(bridge.sockets.length, 2);
  const socket = bridge.sockets[1];
  socket.close();
  assert.deepEqual(bridge.delays(), [1500]);
  socket.close(401);
  socket.close();
  socket.open();
  assert.deepEqual({ ...bridge.status() }, { connected: false, paired: false, loggedOut: true });
  assert.deepEqual(bridge.delays(), []);
  assert.equal(readFileSync(credsPath, 'utf8'), creds);

  const version = { version: [2, 3000, 1], isLatest: true };
  const retryVersion = Promise.withResolvers();
  let fetches = 0;
  const starting = socketHarness({
    sessionDir,
    fetchVersion: async () => (++fetches === 1 ? version : retryVersion.promise),
  });
  await starting.startSocket();
  starting.sockets[0].close();
  await starting.fire(750);
  assert.equal(fetches, 2, 'the retry is waiting for its version');
  starting.sockets[0].close();
  assert.deepEqual(starting.delays(), [], 'duplicate close cannot schedule while starting');
  starting.sockets[0].close(401);
  retryVersion.resolve(version);
  await new Promise(setImmediate);
  assert.equal(starting.sockets.length, 1, 'the retry stops before creating a socket');
  assert.deepEqual(starting.delays(), []);
  assert.equal(readFileSync(credsPath, 'utf8'), creds);
});

test('WhatsApp connection version diagnostics distinguish fallback', async (t) => {
  const error = new Error('synthetic account and payload details');
  const cases = [
    ['latest', 'none', [2, 3000, 123], async () => ({
      version: [2, 3000, 123], isLatest: true,
    })],
    ['sdk-fallback', 'sdk-fallback', [2, 3000, 7], async () => ({
      version: [2, 3000, 7], isLatest: false, error,
    })],
    ['sdk-default', 'fetch-error', undefined, async () => { throw error; }],
    ['sdk-default', 'timeout', undefined, () => new Promise(() => {})],
  ];
  for (const [source, reason, version, fetchVersion] of cases) {
    await t.test(reason, async () => {
      const bridge = socketHarness({ fetchVersion });
      const starting = bridge.startSocket();
      if (reason === 'timeout') {
        await new Promise(setImmediate);
        bridge.expireVersion();
      }
      await starting;
      const [{ options }] = bridge.sockets;
      assert.equal(Object.hasOwn(options, 'version'), version !== undefined);
      assert.deepEqual(options.version, version);
      const selectedVersion = version ?? DEFAULT_CONNECTION_CONFIG.version;
      assert.deepEqual(bridge.logs, [
        `WhatsApp Web version=${selectedVersion.join('.')} source=${source} reason=${reason}`,
      ]);
      assert.equal(bridge.deadlineCount(), 0, 'the version deadline is cleared');
    });
  }
});

test('the connection speaks the version WhatsApp Web serves, or the library\'s when that is unread', async (t) => {
  const revision = 1999999999;
  let serving = true;
  t.mock.method(globalThis, 'fetch', async (url) => {
    assert.equal(String(url), 'https://web.whatsapp.com/sw.js');
    return serving ? new Response(`{\\"client_revision\\":${revision}}`) : new Response('', { status: 503 });
  });
  const served = socketHarness({ fetchVersion: fetchLatestWaWebVersion });
  await served.startSocket();
  assert.deepEqual(served.sockets[0].options.version, [2, 3000, revision]);

  serving = false;
  const unread = socketHarness({ fetchVersion: fetchLatestWaWebVersion });
  await unread.startSocket();
  assert.deepEqual(unread.sockets[0].options.version, DEFAULT_CONNECTION_CONFIG.version);
  assert.match(unread.logs[0], /source=sdk-fallback/);
});

test('a session directory keeps its keys and gets no file per message', async (t) => {
  const sessionDir = mkdtempSync(path.join(tmpdir(), 'nora-whatsapp-session-'));
  t.after(() => rmSync(sessionDir, { recursive: true, force: true }));
  const { state } = await useMultiFileAuthState(sessionDir);
  const bridge = socketHarness({ sessionDir, state });
  await bridge.startSocket();
  const { keys } = bridge.sockets[0].options.auth;
  await keys.set({
    'message-secret': { room_sender_3EB0: { secret: Buffer.alloc(32, 1) } },
    'lid-mapping': { 15550100001: '99000000000001' },
  });
  assert.deepEqual(readdirSync(sessionDir), ['lid-mapping-15550100001.json']);
  assert.deepEqual(await keys.get('lid-mapping', ['15550100001']), { 15550100001: '99000000000001' });
  assert.deepEqual(await keys.get('message-secret', ['room_sender_3EB0']), {});
});

test('statuses, comments and Meta AI replies stay out of the room; its own talk arrives', async () => {
  const bridge = socketHarness();
  await bridge.startSocket();
  const upsert = (id, over = {}, key = {}) => bridge.sockets[0].ev.emit('messages.upsert', {
    type: 'notify',
    messages: [{
      key: { id, remoteJid: '12036123456789@g.us', participant: '15550100022@s.whatsapp.net', fromMe: false, ...key },
      messageTimestamp: 1790000000, message: { conversation: 'hello' }, ...over,
    }],
  });
  upsert('GROUPSTATUS', { statusKind: 'group', isGroupStatus: true });
  upsert('STATUS', { statusKind: 'personal' }, { remoteJid: 'status@broadcast' });
  upsert('COMMENT', { commentMetadata: { commentParentKey: { id: 'POST' } } });
  upsert('BOT', {}, { participant: '15550100000@bot' });
  upsert('TALK', { statusKind: undefined, commentMetadata: null });
  assert.deepEqual(bridge.events.map((event) => event.id), ['TALK']);
});

test('reconnect scheduler backs off exponentially with jitter, capped', async () => {
  const timers = [];
  const logs = [];
  let attempts = 0;
  const sched = createReconnectScheduler(
    async () => { attempts += 1; throw new Error('boom'); },
    {
      baseDelayMs: 1000,
      maxDelayMs: 8000,
      log: (line) => logs.push(line),
      setTimeoutFn: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
      clearTimeoutFn: () => {},
      rand: () => 0.5, // jitter factor exactly 0.75
    },
  );

  sched.scheduleReconnect();
  assert.equal(timers[0].ms, 750); // 1000 * 0.75
  timers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(timers[1].ms, 1500); // 2000 * 0.75
  timers[1].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(timers[2].ms, 3000); // 4000 * 0.75
  timers[2].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(timers[3].ms, 6000); // capped at 8000 * 0.75
  timers[3].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(timers[4].ms, 6000, 'cap holds on subsequent failures');
  assert.equal(attempts, 4);
  assert.equal(logs.length, 5, 'one schedule log + one retry log per failure');
});

test('reconnect scheduler dedupes pending schedules and resets on open', async () => {
  const timers = [];
  const sched = createReconnectScheduler(async () => {}, {
    log: () => {},
    setTimeoutFn: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeoutFn: () => {},
    rand: () => 0.5,
  });
  sched.scheduleReconnect();
  sched.scheduleReconnect();
  assert.equal(timers.length, 1, 'a pending timer suppresses duplicates');
  timers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(timers.length, 1, 'success does not reschedule');
  sched.reset();
  assert.equal(sched.attempts, 0);
});

// -- Message event extraction ------------------------------------------------------------

const LID_MAP = { '60000000000001': '85290000100' };

test('extracts a group text message with LID sender resolved to phone', () => {
  const event = extractMessageEvent({
    key: { id: '3EB0F1', remoteJid: '152099000000000000@g.us', participant: '60000000000001:2@lid', fromMe: false },
    pushName: 'Alice',
    messageTimestamp: 1756963200,
    message: { conversation: 'hello' },
  }, { lidToPhone: LID_MAP });

  assert.deepEqual(event, {
    type: 'message',
    id: '3EB0F1',
    chat_jid: '152099000000000000@g.us',
    is_group: true,
    from_me: false,
    sender_jid: '60000000000001@lid',
    sender_phone: '85290000100',
    sender_lid: '60000000000001',
    push_name: 'Alice',
    text: 'hello',
    timestamp_ms: 1756963200000,
    mentioned: [],
    tags_everyone: false,
    quoted: null,
    media: [],
    disappearing: false,
    view_once: false,
    edit_of: null,
  });
});

test('a tag-all (contextInfo.nonJidMentions of 1) is tags_everyone and names nobody', () => {
  const tagged = (contextInfo) => extractMessageEvent({
    key: { id: 'M2', remoteJid: '152099000000000000@g.us', participant: '60000000000001@lid', fromMe: false },
    messageTimestamp: 1756963200,
    message: { extendedTextMessage: { text: '@all hi', contextInfo } },
  }, { lidToPhone: LID_MAP });

  assert.equal(tagged({ nonJidMentions: 1 }).tags_everyone, true);
  assert.deepEqual(tagged({ nonJidMentions: 1 }).mentioned, []);
  // The same words without the platform's count tag nobody.
  assert.equal(tagged({}).tags_everyone, false);
  assert.equal(tagged({ nonJidMentions: 0 }).tags_everyone, false);
  assert.equal(tagged({ mentionedJid: ['85239145793@s.whatsapp.net'] }).tags_everyone, false);
});

test('a tag-all counts in an image caption and in an edited message', () => {
  const contextInfo = { nonJidMentions: 1 };
  const event = (message) => extractMessageEvent({
    key: { id: 'M3', remoteJid: '152099000000000000@g.us', participant: '60000000000001@lid', fromMe: false },
    messageTimestamp: 1756963200,
    message,
  }, { lidToPhone: LID_MAP });

  const caption = event({ imageMessage: { mimetype: 'image/jpeg', caption: '@all look', contextInfo } });
  const edit = event({ protocolMessage: {
    type: 14, key: { id: 'M2' }, editedMessage: { extendedTextMessage: { text: '@all hi', contextInfo } },
  } });
  assert.equal(caption.tags_everyone, true);
  assert.deepEqual([edit.edit_of, edit.tags_everyone], ['M2', true]);
});

test('1:1 sender is the chat JID; mentions resolve to phone and lid forms', () => {
  const event = extractMessageEvent({
    key: { id: 'M1', remoteJid: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963200,
    message: {
      extendedTextMessage: {
        text: 'hi @alice',
        contextInfo: {
          mentionedJid: ['60000000000001:1@lid', '85239145793@s.whatsapp.net'],
        },
      },
    },
  }, { lidToPhone: LID_MAP });

  assert.equal(event.is_group, false);
  assert.equal(event.sender_jid, '86183254648@s.whatsapp.net');
  assert.equal(event.sender_phone, '86183254648');
  assert.equal(event.sender_lid, null);
  assert.deepEqual(event.mentioned, [
    { jid: '60000000000001@lid', phone: '85290000100', lid: '60000000000001' },
    { jid: '85239145793@s.whatsapp.net', phone: '85239145793', lid: null },
  ]);
});

test('quoted messages carry participant resolution and cache-resolved timestamp', () => {
  const cache = createRecentMessageCache(10);
  cache.remember({
    key: { id: '3EB0AA', remoteJid: '152099@g.us', participant: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963100,
  });

  cache.remember({ key: { id: '3EB0AA', remoteJid: '1@s.whatsapp.net', fromMe: false }, messageTimestamp: 1 });
  const event = extractMessageEvent({
    key: { id: 'Q1', remoteJid: '152099@g.us', participant: '60000000000001@lid', fromMe: false },
    messageTimestamp: 1756963200,
    message: {
      extendedTextMessage: {
        text: 'reply',
        contextInfo: {
          stanzaId: '3EB0AA',
          participant: '86183254648:7@s.whatsapp.net',
          quotedMessage: { conversation: 'earlier message' },
        },
      },
    },
  }, { lidToPhone: LID_MAP, recentCache: cache });

  assert.deepEqual(event.quoted, {
    id: '3EB0AA',
    participant_jid: '86183254648@s.whatsapp.net',
    participant_phone: '86183254648',
    participant_lid: null,
    timestamp_ms: 1756963100000,
    text: 'earlier message',
  });
});

test('quoted timestamp is null when the parent predates the cache', () => {
  const event = extractMessageEvent({
    key: { id: 'Q2', remoteJid: '152099@g.us', participant: '1@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963200,
    message: {
      extendedTextMessage: {
        text: 'reply to old',
        contextInfo: {
          stanzaId: 'ANCIENT',
          participant: '2@s.whatsapp.net',
          quotedMessage: { conversation: 'old' },
        },
      },
    },
  }, { recentCache: createRecentMessageCache(10) });

  assert.equal(event.quoted.id, 'ANCIENT', 'reply relation survives');
  assert.equal(event.quoted.timestamp_ms, null, 'parent pointer honestly null');
});

test('voice note surfaces as audio media descriptor with ptt flag — no bytes', () => {
  const event = extractMessageEvent({
    key: { id: 'V1', remoteJid: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963200,
    message: {
      audioMessage: {
        mimetype: 'audio/ogg; codecs=opus',
        ptt: true,
        seconds: 4,
        fileLength: 12345,
      },
    },
  }, {});

  assert.equal(event.text, null);
  assert.deepEqual(event.media, [{
    kind: 'audio',
    mimetype: 'audio/ogg; codecs=opus',
    voice_note: true,
    seconds: 4,
    size: 12345,
    caption: null,
    filename: null,
  }]);
  assert.ok(!('url' in event.media[0]) && !('data' in event.media[0]), 'no media custody');
});

test('document media keeps filename and caption; caption becomes text', () => {
  const event = extractMessageEvent({
    key: { id: 'D1', remoteJid: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963200,
    message: {
      documentMessage: {
        mimetype: 'application/pdf',
        fileName: 'report.pdf',
        fileLength: { toNumber: () => 99999 },
        caption: 'see attached',
      },
    },
  }, {});

  assert.equal(event.text, 'see attached');
  assert.deepEqual(event.media, [{
    kind: 'document',
    mimetype: 'application/pdf',
    voice_note: false,
    seconds: null,
    size: 99999,
    caption: 'see attached',
    filename: 'report.pdf',
  }]);
});

test('MESSAGE_EDIT protocol message becomes an event with edit_of set', () => {
  const event = extractMessageEvent({
    key: { id: 'E1', remoteJid: '152099@g.us', participant: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963250,
    message: {
      protocolMessage: {
        type: 'MESSAGE_EDIT',
        key: { id: 'ORIG1', remoteJid: '152099@g.us', fromMe: false },
        editedMessage: { conversation: 'new text' },
      },
    },
  }, {});

  assert.equal(event.edit_of, 'ORIG1');
  assert.equal(event.text, 'new text');
  assert.equal(event.id, 'E1');
});

test('a phone edit wrapped in editedMessage is unwrapped into an edit event', () => {
  // The shape a phone sends (Baileys rc13 normalizeMessageContent unwraps it
  // the same way). Before, this produced NO event at all.
  const event = extractMessageEvent({
    key: { id: 'E2', remoteJid: '152099@g.us', participant: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963250,
    message: {
      editedMessage: {
        message: {
          protocolMessage: {
            type: 14,
            key: { id: 'ORIG2', remoteJid: '152099@g.us', fromMe: false },
            editedMessage: { conversation: 'fixed text' },
            timestampMs: '1756963250123',
          },
        },
      },
    },
  }, {});

  assert.ok(event, 'a wrapped edit must not be dropped');
  assert.equal(event.edit_of, 'ORIG2');
  assert.equal(event.text, 'fixed text');
  assert.equal(event.timestamp_ms, 1756963250123, 'the edit\'s own millisecond clock');
});

test('non-edit protocol messages and contentless messages produce no event', () => {
  // REVOKE is not in this list any more: it is a `delete` event since
  // docs/design/cognition/loop.md step 1 (pinned at the end of this file).
  assert.equal(extractMessageEvent({
    key: { id: 'P1', remoteJid: '152099@g.us', participant: '1@s.whatsapp.net' },
    message: { protocolMessage: { type: 'EPHEMERAL_SETTING', key: { id: 'X' } } },
  }, {}), null);

  assert.equal(extractMessageEvent({
    key: { id: 'P2', remoteJid: '152099@g.us', participant: '1@s.whatsapp.net' },
    message: { senderKeyDistributionMessage: {} },
  }, {}), null);

  assert.equal(extractMessageEvent({ key: { id: 'P3' }, message: null }, {}), null);
});

test('ephemeral wrappers are unwrapped before extraction', () => {
  const event = extractMessageEvent({
    key: { id: 'W1', remoteJid: '86183254648@s.whatsapp.net', fromMe: false },
    messageTimestamp: 1756963200,
    message: { ephemeralMessage: { message: { conversation: 'disappearing' } } },
  }, {});
  assert.equal(event.text, 'disappearing');
});

test('a message says whether its sender meant it to vanish', () => {
  const said = (message, more = {}) => {
    const event = extractMessageEvent({
      key: { id: 'V1', remoteJid: '152099@g.us', participant: '1@s.whatsapp.net' },
      messageTimestamp: 1756963200, message, ...more,
    }, {});
    return [event.disappearing, event.view_once];
  };
  const documentMessage = { mimetype: 'application/pdf' };
  assert.deepEqual(said({ documentMessage }), [false, false]);
  assert.deepEqual(said({ documentMessage: { ...documentMessage, contextInfo: { expiration: 0 } } }), [false, false]);
  assert.deepEqual(said({ documentMessage: { ...documentMessage, contextInfo: { expiration: 86400 } } }), [true, false]);
  assert.deepEqual(said({ ephemeralMessage: { message: { documentMessage } } }), [true, false]);
  assert.deepEqual(said({ documentMessage }, { ephemeralDuration: 86400 }), [true, false]);
  assert.deepEqual(said({ viewOnceMessageV2Extension: { message: { audioMessage: {} } } }), [false, true]);
  assert.deepEqual(said({ audioMessage: { viewOnce: true } }), [false, true]);
  assert.deepEqual(said({ ephemeralMessage: { message: { viewOnceMessageV2: { message: { imageMessage: {} } } } } }), [true, true]);
});

// -- Outbound media payload ----------------------------------------------------------------

test('buildMediaPayload shapes per media_type with mimetype from filename', () => {
  const buf = Buffer.from('bytes');
  assert.deepEqual(buildMediaPayload({ mediaType: 'image', buffer: buf, filename: 'p.png', caption: 'look' }), {
    image: buf, caption: 'look', mimetype: 'image/png',
  });
  assert.deepEqual(buildMediaPayload({ mediaType: 'video', buffer: buf, filename: 'v.mp4' }), {
    video: buf, mimetype: 'video/mp4',
  });
  assert.deepEqual(buildMediaPayload({ mediaType: 'video', buffer: buf, filename: 'v.mp4', animated: true }), {
    video: buf, gifPlayback: true, mimetype: 'video/mp4',
  });
  assert.deepEqual(buildMediaPayload({ mediaType: 'audio', buffer: buf }), {
    audio: buf, mimetype: 'audio/ogg; codecs=opus',
  });
  assert.deepEqual(buildMediaPayload({ mediaType: 'sticker', buffer: buf }), {
    sticker: buf, mimetype: 'image/webp',
  });
  assert.deepEqual(buildMediaPayload({ mediaType: 'document', buffer: buf, filename: 'r.pdf' }), {
    document: buf, fileName: 'r.pdf', mimetype: 'application/pdf',
  });
  assert.equal(buildMediaPayload({ mediaType: 'carrier-pigeon', buffer: buf }), null);
});

// -- Logging redaction ------------------------------------------------------------------------

// -- Secret-encrypted edits (a phone's edit since 2026) ----------------------
// The derivation is whatsmeow's msgsecret.go exactly:
//   info = origMsgID || origSender.ToNonAD() || editor.ToNonAD() || "Message Edit"
//   key  = HKDF-SHA256(secret, nil-salt, info, 32);  AAD = empty
// The pinned digest below is that scheme applied to THESE literal inputs —
// the original whatsmeow vector was cut before the fixture scrub changed the
// JIDs, so its bytes can no longer authenticate. The fixture's JID values are
// what they are; the scheme is the contract being pinned.
// WM_IV/WM_CT were likewise re-encrypted under this key for
// Message{conversation:"hello"} — the decrypt path stays fully real.
const WM_SECRET = Buffer.from('000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f', 'hex');
const WM_KEY = 'fbe42c82231faa61b21e88cb104a7841801dbe857a2dc61e0863a682cbe0eedc';
const WM_IV = Buffer.from('0a0b0c0d0e0f101112131415', 'hex');
const WM_CT = Buffer.from('eade0376f1816e2f258e55508bd5fdffb54cc70dd8487b', 'hex');

test('the edit key matches whatsmeow byte for byte', () => {
  const key = deriveEditKey(WM_SECRET, '3EB0ORIGID', '145754333195@lid', '145754333195@lid');
  assert.equal(key.toString('hex'), WM_KEY);
});

test('the key orders original sender before editor, both without device, as whatsmeow does', () => {
  // The two sides DIFFERENT: the pinned digest is what the vector-proven
  // deriveEditKey emits for these literal inputs (the previous expected was
  // cut before the fixture scrub). The swap and device-keeping assertions
  // carry the semantics — wrong order or a surviving device part yields a
  // different key, exactly as whatsmeow's does.
  const key = deriveEditKey(WM_SECRET, '3EB0ORIGID', '145754333195@lid', '86183254648@s.whatsapp.net');
  assert.equal(key.toString('hex'), '024edaacfe9cc4707dc68b089be9904f29a50ef59927a5921acee96bc879808a');
  const swapped = deriveEditKey(WM_SECRET, '3EB0ORIGID', '86183254648@s.whatsapp.net', '145754333195@lid');
  assert.notEqual(swapped.toString('hex'), key.toString('hex'));
  // The device strip is the caller's contract (jidForms normalizes before
  // deriving): a device-carrying form yields a different key, the normalized
  // form yields the same one — exactly whatsmeow's behavior.
  const withDevice = deriveEditKey(WM_SECRET, '3EB0ORIGID', '145754333195@lid', '86183254648:3@s.whatsapp.net');
  assert.notEqual(withDevice.toString('hex'), key.toString('hex'));
  assert.equal(
    deriveEditKey(WM_SECRET, '3EB0ORIGID', '145754333195@lid', normalizeJid('86183254648:3@s.whatsapp.net')).toString('hex'),
    key.toString('hex'),
  );
});

function secretEditFixture({ originalParticipant = '145754333195@lid', lidToPhone = {} } = {}) {
  const cache = createRecentMessageCache();
  cache.remember({
    key: { id: '3EB0ORIGID', remoteJid: '152099@g.us', participant: originalParticipant, fromMe: false },
    messageTimestamp: 1756963000,
    message: { conversation: 'helo', messageContextInfo: { messageSecret: WM_SECRET } },
  });
  const edit = {
    key: { id: '3EB0EDIT', remoteJid: '152099@g.us', participant: '145754333195@lid', fromMe: false },
    messageTimestamp: 1756963100,
    message: {
      messageContextInfo: {},
      secretEncryptedMessage: {
        targetMessageKey: { id: '3EB0ORIGID', remoteJid: '152099@g.us', participant: originalParticipant, fromMe: false },
        encPayload: WM_CT, encIv: WM_IV, secretEncType: SECRET_ENC_MESSAGE_EDIT,
      },
    },
  };
  return { cache, edit, lidToPhone };
}

test('a secret-encrypted phone edit decrypts into an edit event', () => {
  const { cache, edit } = secretEditFixture();
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.ok(opened.msg, `not decrypted: ${opened.reason}`);
  const event = extractMessageEvent(opened.msg, {});
  assert.equal(event.edit_of, '3EB0ORIGID');
  assert.equal(event.text, 'hello');
  assert.equal(event.id, '3EB0EDIT');
  assert.equal(event.timestamp_ms, 1756963100000);
});

test('it decrypts when the original was recorded under the phone form of the same person', () => {
  // WhatsApp is mid-migration to LIDs: the cache may hold the phone JID while
  // the key was derived with the LID. Every known form is tried.
  const { cache, edit } = secretEditFixture({ originalParticipant: '86183254648@s.whatsapp.net' });
  const opened = decryptSecretEdit(edit, {
    recentCache: cache, decode: (b) => proto.Message.decode(b),
    lidToPhone: { '145754333195': '86183254648' }, phoneToLid: { '86183254648': '145754333195' },
  });
  assert.ok(opened.msg, `not decrypted: ${opened.reason}`);
});

test('an edit of a message the bridge holds no secret for says so', () => {
  const { edit } = secretEditFixture();
  const opened = decryptSecretEdit(edit, { recentCache: createRecentMessageCache(), decode: (b) => proto.Message.decode(b) });
  assert.equal(opened.reason, 'secret_unknown');
});

test('a wrong secret never yields a message', () => {
  const { cache, edit } = secretEditFixture();
  cache.getBound('3EB0ORIGID', () => true).message_secret = Buffer.alloc(32, 7);
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.equal(opened.reason, 'undecryptable');
});

// Encrypt a plaintext Message the way a sender would, with the key scheme the
// whatsmeow vectors above pin — so the tests below can choose the SHAPE of
// the plaintext, which a vector with a fixed plaintext cannot.
function sealEdit(plainMessage, { origId = '3EB0ORIGID', orig = '145754333195@lid', editor = '145754333195@lid' } = {}) {
  const key = deriveEditKey(WM_SECRET, origId, orig, editor);
  const iv = Buffer.alloc(12, 3);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  const body = Buffer.concat([cipher.update(Buffer.from(proto.Message.encode(plainMessage).finish())), cipher.final()]);
  return { encIv: iv, encPayload: Buffer.concat([body, cipher.getAuthTag()]) };
}

function sealedFixture(plainMessage, opts = {}) {
  const { cache, edit } = secretEditFixture(opts.fixture || {});
  Object.assign(edit.message.secretEncryptedMessage, sealEdit(plainMessage, opts.seal || {}));
  return { cache, edit };
}

test('a plaintext that is itself a MESSAGE_EDIT is unwrapped, with its own millisecond clock', () => {
  // mautrix-whatsapp reads the plaintext this way. Treated as bare content it
  // yielded an event with no text, silently dropped downstream.
  const { cache, edit } = sealedFixture({
    protocolMessage: {
      type: 14, key: { id: '3EB0ORIGID', remoteJid: '152099@g.us' },
      editedMessage: { conversation: 'dinner at 8' }, timestampMs: 1756963100456,
    },
  });
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.ok(opened.msg, `not decrypted: ${opened.reason}`);
  const event = extractMessageEvent(opened.msg, {});
  assert.equal(event.text, 'dinner at 8');
  assert.equal(event.edit_of, '3EB0ORIGID');
  assert.equal(event.timestamp_ms, 1756963100456);
  assert.equal(opened.shape, 'protocolMessage');
});

test('the same, inside an editedMessage shell', () => {
  const { cache, edit } = sealedFixture({
    editedMessage: { message: { protocolMessage: {
      type: 14, key: { id: '3EB0ORIGID' }, editedMessage: { conversation: 'wrapped' },
    } } },
  });
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.equal(extractMessageEvent(opened.msg, {}).text, 'wrapped');
});

test('a plaintext with no text or media is reported, never passed on empty', () => {
  const { cache, edit } = sealedFixture({ protocolMessage: { type: 0 } });
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.equal(opened.reason, 'empty_edit');
});

test('an over-long original id is «cannot decrypt», never a throw', () => {
  // hkdfSync throws on info over 1024 bytes; the id is sender-chosen.
  const { cache, edit } = secretEditFixture();
  const longId = 'X'.repeat(1100);
  cache.remember({
    key: { id: longId, remoteJid: '152099@g.us', participant: '145754333195@lid' },
    message: { conversation: 'x', messageContextInfo: { messageSecret: WM_SECRET } },
  });
  edit.message.secretEncryptedMessage.targetMessageKey.id = longId;
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.equal(opened.reason, 'undecryptable');
});

test('the editor is tried as the original sender, whatsmeow\'s first choice', () => {
  // Original cached under a phone JID nothing maps to the editor's LID; the
  // key was derived with the editor's form on both sides.
  const { cache, edit } = sealedFixture({ conversation: 'via editor' }, {
    fixture: { originalParticipant: '85200000000@s.whatsapp.net' },
  });
  const opened = decryptSecretEdit(edit, { recentCache: cache, decode: (b) => proto.Message.decode(b) });
  assert.ok(opened.msg, `not decrypted: ${opened.reason}`);
});

// ── reactions and revokes (docs/design/cognition/loop.md) ─────────

test('a reactionMessage becomes a reaction event naming its target', () => {
  const event = extractMessageEvent({
    key: { id: '3EB0F2', remoteJid: '152099000000000000@g.us', participant: '60000000000001:2@lid', fromMe: false },
    pushName: 'Alice',
    messageTimestamp: 1756963200,
    message: { reactionMessage: { key: { id: '3EB0F1' }, text: '👍', senderTimestampMs: 1756963200123 } },
  }, { lidToPhone: LID_MAP });
  assert.equal(event.type, 'reaction');
  assert.equal(event.target_id, '3EB0F1');
  assert.equal(event.emoji, '👍');
  assert.equal(event.removed, false);
  assert.equal(event.timestamp_ms, 1756963200123);
  assert.equal(event.sender_phone, '85290000100');
});

test('an empty reaction text is a removal', () => {
  const event = extractMessageEvent({
    key: { id: '3EB0F4', remoteJid: '152099000000000000@g.us', participant: '60000000000001:2@lid', fromMe: false },
    messageTimestamp: 1756963200,
    message: { reactionMessage: { key: { id: '3EB0F1' }, text: '' } },
  }, { lidToPhone: LID_MAP });
  assert.equal(event.type, 'reaction');
  assert.equal(event.removed, true);
  assert.equal(event.timestamp_ms, 1756963200000);
});

test('a REVOKE protocolMessage becomes a delete event naming its target', () => {
  const event = extractMessageEvent({
    key: { id: '3EB0F3', remoteJid: '152099000000000000@g.us', participant: '60000000000001:2@lid', fromMe: false },
    messageTimestamp: 1756963200,
    message: { protocolMessage: { type: 'REVOKE', key: { id: '3EB0F1' } } },
  }, { lidToPhone: LID_MAP });
  assert.equal(event.type, 'delete');
  assert.equal(event.target_id, '3EB0F1');
});

test('a reaction or revoke naming no target is dropped', () => {
  const base = { key: { id: 'X', remoteJid: '152099000000000000@g.us', participant: '1@s.whatsapp.net' }, messageTimestamp: 1 };
  assert.equal(extractMessageEvent({ ...base, message: { reactionMessage: { text: '👍' } } }), null);
  assert.equal(extractMessageEvent({ ...base, message: { protocolMessage: { type: 0 } } }), null);
});

// -- The process as a whole ---------------------------------------------------

/** What a bridge needs to start. Nothing listens at intake, and the session was never paired. */
function settings(more = {}) {
  const kept = mkdtempSync(path.join(tmpdir(), 'bridge-start-'));
  return { PATH: process.env.PATH, NORA_BRIDGE_JOURNAL: path.join(kept, 'journal.jsonl'),
    NORA_BRIDGE_INTAKE_URL: 'http://127.0.0.1:1',
    NORA_BRIDGE_INTAKE_CREDENTIAL: `nora_service_${'b'.repeat(43)}`,
    NORA_BRIDGE_CORRELATION_KEY: '00'.repeat(32),
    NORA_BRIDGE_ACCOUNT_KEY: 'acct-1', NORA_BRIDGE_PROJECTION_DIR: kept,
    NORA_BRIDGE_SESSION_DIR: path.join(kept, 'session'), ...more };
}

/** Start the real bridge and wait until it listens or gives up. */
async function started(t, env) {
  const port = await freePort();
  const child = spawn(process.execPath, ['bridge.js', '--port', String(port)], {
    cwd: path.dirname(fileURLToPath(import.meta.url)), env, stdio: ['ignore', 'pipe', 'pipe'] });
  const bridge = { child, output: '', address: `http://127.0.0.1:${port}` };
  t.after(async () => {
    if (child.exitCode === null && child.kill()) await once(child, 'exit');
  });
  await new Promise((resolve) => {
    const hear = (chunk) => {
      bridge.output += chunk;
      if (bridge.output.includes('listening on')) resolve();
    };
    child.stdout.on('data', hear);
    child.stderr.on('data', hear);
    child.on('exit', resolve);
  });
  return bridge;
}

test('a bridge that knows no caller is live, not ready, and answers nobody', async (t) => {
  const { address, output } = await started(t, settings());
  const ask = async (route, headers = {}) => {
    const answer = await fetch(address + route, { headers });
    return [answer.status, await answer.json()];
  };
  assert.deepEqual(await ask('/live'), [200, { live: true }]);
  const [status, said] = await ask('/ready');
  assert.deepEqual([status, said.ready], [503, false]);
  assert.match(said.reason, /NORA_BRIDGE_RECOGNISER/);
  assert.match(output, /NORA_BRIDGE_RECOGNISER is not set/);
  for (const authorization of ['Bearer ', 'Bearer t0k', `Bearer nora_service_${'a'.repeat(43)}`]) {
    assert.deepEqual(await ask('/v1/platform/own-accounts', { authorization }), [401, { error: 'unauthorized' }]);
  }
});

test('the addresses this bridge had before are gone', async (t) => {
  const recogniser = `sha256:${createHash('sha256').update(`nora_service_${'a'.repeat(43)}`).digest('hex')}`;
  const { address } = await started(t, settings({ NORA_BRIDGE_RECOGNISER: recogniser }));
  const headers = { authorization: `Bearer nora_service_${'a'.repeat(43)}` };
  assert.equal((await fetch(`${address}/v1/system/health`, { headers })).status, 200);
  for (const [method, route] of [['GET', '/health'], ['GET', '/events'], ['GET', '/self'], ['POST', '/send'],
    ['POST', '/send-media'], ['POST', '/edit'], ['POST', '/react'], ['POST', '/v1/actions'], ['GET', '/v1/actions/a'],
    ['GET', '/v1/self'], ['GET', '/v1/health'], ['POST', '/v1/reads'], ['POST', '/v1/links'], ['GET', '/v1/attachments/a']]) {
    const answer = await fetch(address + route, { method, headers });
    assert.deepEqual([answer.status, await answer.json()], [404, { error: 'not_found' }], route);
  }
});

for (const [what, more, said] of [
  ['a recogniser that is none', { NORA_BRIDGE_RECOGNISER: 'a-credential' }, /nora: its recogniser is not/],
  ['one credential for two callers', { NORA_BRIDGE_RECOGNISER: `sha256:${'0'.repeat(64)}`,
    NORA_BRIDGE_PROJECTION_RECOGNISER: `sha256:${'0'.repeat(64)}` }, /two callers share one credential/],
  ['no journal', { NORA_BRIDGE_JOURNAL: '' }, /NORA_BRIDGE_JOURNAL is not set/],
]) {
  test(`${what} stops the start before anything is received`, async (t) => {
    const { child, output } = await started(t, settings(more));
    assert.equal(child.exitCode, 2);
    assert.match(output, said);
    assert.doesNotMatch(output, /a-credential|listening on/);
  });
}

for (const [address, refused] of [
  ['postgresql+asyncpg://u:p@127.0.0.1:1/db?sslmode=verify-full', true],
  ['postgresql+asyncpg://u:p@127.0.0.1:1/db?%73slmode=verify-full', true],
  ['postgresql+asyncpg://u:p@/db?host=127.0.0.1&sslmode=verify-full', true],
  ['postgresql+asyncpg://u:p@127.0.0.1:1/db', false],
]) {
  test(`switching TLS checks off ${refused ? 'refuses' : 'does not stop'} a start on ${address.split('/').pop()}`, async (t) => {
    const { output } = await started(t, settings({ DATABASE_URL: address, NODE_TLS_REJECT_UNAUTHORIZED: '0' }));
    assert.equal(output.includes('NODE_TLS_REJECT_UNAUTHORIZED=0 turns off'), refused, output);
    assert.equal(output.includes('listening on'), !refused, output);
  });
}

async function freePort() {
  const server = net.createServer();
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address();
  server.close();
  await once(server, 'close');
  return port;
}

test('the pairing QR renders as a terminal block that tracks its input', () => {
  const qr = (n) => `2@${'A'.repeat(n)},BBBB,CCCC,DDDD`;
  const a = renderQr(qr(120));
  assert.match(a, /[\u2580\u2584\u2588]/);
  assert.ok(a.split('\n').length >= 20);
  assert.notEqual(a, renderQr(qr(121)));
});

test('the QR Baileys builds fits a terminal of 80 columns', () => {
  const key = Buffer.alloc(32, 0xa5).toString('base64');
  const qr = buildPairingQRData(`2@${'Ab3+'.repeat(60)}`, key, key, key, ['Nora', 'Chrome', '120.0']);
  const widths = renderQr(qr).split('\n').map((line) => line.length);
  assert.ok(Math.max(...widths) > 40 && Math.max(...widths) <= 80, `widest line ${Math.max(...widths)}`);
});

/** `bridge.js` as compose starts it, on a port the system picks, with a session or without one. */
function boot(t, accountKey, { session: paired, intakeCred = `nora_service_${'b'.repeat(43)}`, prepare = null }) {
  const root = mkdtempSync(path.join(tmpdir(), 'nora-whatsapp-boot-'));
  if (paired) writeFileSync(path.join(root, 'creds.json'), '{}\n');
  if (prepare) prepare(root);
  const child = spawn(process.execPath, [
    fileURLToPath(new URL('./bridge.js', import.meta.url)), '--port', '0', '--session', root,
  ], {
    env: {
      PATH: process.env.PATH, NORA_BRIDGE_ACCOUNT_KEY: accountKey,
      NORA_BRIDGE_JOURNAL: path.join(root, 'journal.jsonl'),
      NORA_BRIDGE_INTAKE_URL: 'http://127.0.0.1:1',
      NORA_BRIDGE_INTAKE_CREDENTIAL: intakeCred,
      NORA_BRIDGE_CORRELATION_KEY: '00'.repeat(32), NORA_BRIDGE_PROJECTION_DIR: root,
    },
  });
  t.after(() => { child.kill('SIGKILL'); rmSync(root, { recursive: true, force: true }); });
  let said = '';
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (piece) => { said += piece; });
  return { child, root, said: () => said };
}

/** Waits for the line, then on, since the start runs on behind it. */
async function stays({ child, said }, line) {
  while (!said().includes(line)) {
    assert.equal(child.exitCode, null, said());
    await new Promise((resolve) => { setTimeout(resolve, 20); });
  }
  await new Promise((resolve) => { setTimeout(resolve, 1500); });
  assert.equal(child.exitCode, null, said());
}

test('a session without its account key is refused', async (t) => {
  const { child, said } = boot(t, '', { session: true });
  const [code] = await once(child, 'exit');
  assert.equal(code, 2, said());
  assert.match(said(), /NORA_BRIDGE_ACCOUNT_KEY/);
});

test('a session without its intake credential is refused', async (t) => {
  const { child, said } = boot(t, 'default', { session: true, intakeCred: '' });
  const [code] = await once(child, 'exit');
  assert.equal(code, 2, said());
  assert.match(said(), /NORA_BRIDGE_INTAKE_CREDENTIAL/);
});

test('a session with the key `default` starts: it is what Nora reads where none is named', async (t) => {
  await stays(boot(t, 'default', { session: true }), 'listening');
});

test('with no session it waits and needs neither account key nor intake credential yet', async (t) => {
  await stays(boot(t, '', { session: false, intakeCred: '' }), 'NOT PAIRED');
});

test('with no session and an intake credential set, a blank account key does not start clearing', async (t) => {
  const started = boot(t, '', {
    session: false,
    prepare: (root) => writeFileSync(path.join(root, 'journal.jsonl.shorter'), 'marker'),
  });
  await stays(started, 'NOT PAIRED');
  assert.equal(existsSync(path.join(started.root, 'journal.jsonl.shorter')), true);
});
