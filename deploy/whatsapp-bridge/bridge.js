#!/usr/bin/env node
/**
 * Nora's WhatsApp bridge: it holds her account on WhatsApp, through Baileys. README.md beside this
 * file says what it serves, its settings and how it is run.
 */

// Adapted from Hermes' scripts/whatsapp-bridge/ (MIT).

import http from 'node:http';
import path from 'node:path';
import { existsSync } from 'node:fs';
import {
  DEFAULT_CONNECTION_CONFIG, DisconnectReason, decryptPollVote, downloadMediaMessage,
  fetchLatestWaWebVersion, makeWASocket, proto, useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import { createClient } from 'redis';
import pg from 'pg';

import { Journal, JournalError } from './journal.js';
import { StreamProducer, streamName } from './queue.js';
import { Projection } from './projection.js';
import { AttachmentStore } from './media.js';
import { ActionStore, receiptIntentIds } from './store.js';
import { runAction } from './actions.js';
import { Callers, registeredIn } from './callers.js';
import { Clearing } from './clearing.js';
import { Linking, confirmSession, dropSession, sessionAt } from './link.js';
import { initTracing, otlpEndpoint } from './tracing.js';
import { Operations } from './operations.js';
import { healthParts } from './health.js';
import { createPart } from './part.js';
import { createPipeline } from './pipeline.js';
import { whatsappReads } from './reads.js';
import { Metrics, jlog, log } from './obs.js';
import {
  groupsUpsertObservations,
  groupsUpdateObservations,
  joinRequestObservations,
  messagesUpdateObservations,
  participantsUpdateObservations,
  stanzaObservations,
} from './observations.js';
import { conversationIdFor, lidForm, phoneForm, senderForm } from './wa_jid.js';

import {
  buildLidMap,
  cacheEntryMatchesKey,
  createRecentMessageCache,
  createReconnectScheduler,
  createSendQueue,
  createSilentLogger,
  ensureDir,
  extractMessageEvent,
  getMessageContent,
  decryptSecretEdit,
  invertLidMap,
  isBesideConversation,
  isGroupJid,
  jidUserDigits,
  normalizeJid,
  qrRows,
  renderQr,
  resolveIdentity,
  withoutMessageSecrets,
} from './bridge_helpers.js';

// -- CLI args ---------------------------------------------------------------

const args = process.argv.slice(2);
function getArg(name, defaultVal) {
  const idx = args.indexOf(`--${name}`);
  return idx !== -1 && args[idx + 1] ? args[idx + 1] : defaultVal;
}

const PORT = parseInt(getArg('port', process.env.NORA_BRIDGE_PORT || '18081'), 10);
const SESSION_ROOT = path.resolve(getArg('session', process.env.NORA_BRIDGE_SESSION_DIR
  || path.join(process.env.HOME || '~', '.nora', 'whatsapp', 'session')));
const PAIR_MODE = args.includes('--pair');
// Linking again makes a session beside the one before it (link.js). `fresh`: this one was never open.
const { dir: SESSION_DIR, fresh: FRESH_SESSION } = PAIR_MODE
  ? { dir: SESSION_ROOT, fresh: false } : sessionAt(SESSION_ROOT);

// -- Settings of a bridge that serves (README.md) ---------------------------
const JOURNAL_PATH = process.env.NORA_BRIDGE_JOURNAL || '';
const REDIS_URL = process.env.NORA_REDIS_URL || '';
const CORRELATION_KEY_HEX = process.env.NORA_BRIDGE_CORRELATION_KEY || '';
const KEY_VERSION = parseInt(process.env.NORA_BRIDGE_CORRELATION_KEY_VERSION || '1', 10) || 1;
// Required once a session is here, opaque: the stream/account leg the app's account_key must
// match. Never derived from a platform id, never a silent 'default' — a bridge that guesses its
// account leg publishes to a stream nobody consumes.
const ACCOUNT_KEY = process.env.NORA_BRIDGE_ACCOUNT_KEY || '';
const PROJECTION_DIR = process.env.NORA_BRIDGE_PROJECTION_DIR || '/bridge-projection';
const ATTACH_DIR = process.env.NORA_BRIDGE_ATTACH_DIR
  || (JOURNAL_PATH ? path.join(path.dirname(JOURNAL_PATH), 'attachments') : '');
// DATABASE_URL is the canonical name (frozen env contract); NORA_DATABASE_URL
// is the deployed legacy fallback, dropped once root projections rename.
const DATABASE_URL = process.env.DATABASE_URL || process.env.NORA_DATABASE_URL || '';

// The driver takes an address without a server name, which `URL` refuses to read.
const NAMED_ADDRESS = DATABASE_URL.replace('@/', '@x/');
if (process.env.NODE_TLS_REJECT_UNAUTHORIZED === '0' && URL.canParse(NAMED_ADDRESS)
    && new URL(NAMED_ADDRESS).searchParams.has('sslmode')) {
  log('NODE_TLS_REJECT_UNAUTHORIZED=0 turns off the server check DATABASE_URL asks for; refusing to start', 'ERROR');
  process.exit(2);
}
let callers = null;
if (!PAIR_MODE) {
  // A half-configured bridge would take messages in that can never reach Nora: refuse to start,
  // while nothing was received yet.
  const refuse = (why) => { log(`${why}; refusing to start`, 'ERROR'); process.exit(2); };
  if (!JOURNAL_PATH) refuse('NORA_BRIDGE_JOURNAL is not set');
  if (!REDIS_URL) refuse('NORA_REDIS_URL is not set');
  if (!/^[0-9a-fA-F]+$/.test(CORRELATION_KEY_HEX) || CORRELATION_KEY_HEX.length < 32) {
    refuse('NORA_BRIDGE_CORRELATION_KEY must be a hex HMAC key (>=16 bytes)');
  }
  if (!DATABASE_URL) log('DATABASE_URL is not set: every operation is unavailable', 'WARNING');
  try {
    callers = new Callers(registeredIn(process.env));
  } catch (err) {
    refuse(`a recogniser is not one (${err.message})`);
  }
  // Without it she can't be told from anybody else. Capture does not depend on that.
  if (!callers.knowsNora) log('NORA_BRIDGE_RECOGNISER is not set: not ready, and nobody is answered', 'ERROR');
}

// -- State ------------------------------------------------------------------

ensureDir(SESSION_ROOT);
ensureDir(SESSION_DIR);

let sock = null;
let connected = false;
// paired = usable auth state exists. Seeded from the presence of creds.json;
// cleared if WhatsApp tells us loggedOut; set on connection open.
let paired = existsSync(path.join(SESSION_DIR, 'creds.json'));
// Without a session nothing is received, so the bridge may wait without the key.
if (!PAIR_MODE && paired && !ACCOUNT_KEY) {
  log('NORA_BRIDGE_ACCOUNT_KEY is not set and a session is here; refusing to start', 'ERROR');
  process.exit(2);
}
let loggedOut = false;
let journalBroken = false;
let stopping = false;
const JOURNAL_RETRY_MS = 10_000;
let openedOnce = false;

// LID <-> phone maps, rebuilt from session files on creds.update and
// on a periodic rescan (Baileys writes new lid-mapping-*.json files as it
// resolves identities; the maps must track them without a restart). BOTH
// directions: the adapter's mention contract tests membership against both
// id forms, whichever JID spelling Baileys happened to deliver.
let lidToPhone = buildLidMap(SESSION_DIR);
let phoneToLid = invertLidMap(lidToPhone);

const recentMessages = createRecentMessageCache(1000);

// -- Durable capture objects (null while pairing) -----------------------------

const metrics = new Metrics();
let journal = null;
let projection = null;
let attachments = null;
let actionStore = null;
let pipeline = null;
let redisClient = null;
let redisUp = false;
let pgPool = null;
// One serial chain for every journal/enqueue/compaction step — a capture's
// append and a replay drain can never interleave out of order.
let captureChain = Promise.resolve();
function onChain(fn) {
  const task = captureChain.then(fn, fn);
  captureChain = task.catch(() => {});
  return task;
}

function selfForms() {
  const me = sock?.user || {};
  const jid = normalizeJid(me.id);
  const lidJid = normalizeJid(me.lid);
  return {
    phone: jid ? jidUserDigits(jid) || null : null,
    lid: lidJid ? jidUserDigits(lidJid) || null : null,
  };
}

function selfAliases() {
  const s = selfForms();
  return new Set([s.phone && phoneForm(s.phone), s.lid && lidForm(s.lid)].filter(Boolean));
}

// OTel producer/attempt/custody spans; null when no exporter endpoint is
// configured — the callsites then no-op. A batch exporter means an OTLP
// outage drops spans, never events.
const tracer = initTracing();
if (!PAIR_MODE && tracer) {
  log(`otel spans → ${otlpEndpoint().replace(/\/v1\/traces.*$/, '/v1/traces')}`);
}

// The executor context shared by the operations and the queued-receipt step.
const actionCtx = {
  get sock() { return sock; },
  connected: () => Boolean(sock && connected),
  sendWithTimeout,
  attachments: null,          // filled by initDurable
  recentMessages,
  get lidToPhone() { return lidToPhone; },
  get phoneToLid() { return phoneToLid; },
  get selfAliases() { return selfAliases(); },
  // A capture failure never unsends her poll; a broken journal still stops the bridge.
  captureOwn: (msg) => (pipeline
    ? onChain(async () => {
      for (const ev of stanzaObservations(msg, obsCtx)) await pipeline.capture(ev, msg);
    }).catch(captureDied)
    : Promise.resolve()),
};

// The pure-observation extractor context: live LID maps (they rebuild on
// creds.update), the recent-message cache (poll/event message secrets under
// private bridge custody — they feed the pinned decrypt utils and never
// appear on an observation), and Baileys' own decryptPollVote.
const obsCtx = {
  accountKey: ACCOUNT_KEY,
  get lidToPhone() { return lidToPhone; },
  get phoneToLid() { return phoneToLid; },
  get self() { return selfForms(); },
  recentCache: recentMessages,
  decryptPollVote,
};

// Refresh the LID map periodically — mapping files can appear at any time.
const lidScanTimer = setInterval(() => {
  lidToPhone = buildLidMap(SESSION_DIR);
  phoneToLid = invertLidMap(lidToPhone);
}, 30000);
lidScanTimer.unref();

// -- Baileys socket ------------------------------------------------------------

const baileysLogger = createSilentLogger();
const scheduleReconnect = createReconnectScheduler(() => startSocket(), {
  baseDelayMs: 1000,
  maxDelayMs: 60000,
  log,
});

async function webVersion() {
  let version;
  let deadline;
  let source = 'sdk-default';
  let reason;
  try {
    // `fetchLatestBaileysVersion` answers the library's own constant and calls it the latest.
    const fetched = await Promise.race([
      fetchLatestWaWebVersion(),
      new Promise((resolve) => { deadline = setTimeout(() => resolve(null), 15000); }),
    ]);
    if (fetched === null) {
      reason = 'timeout';
    } else {
      version = fetched.version;
      source = fetched.isLatest ? 'latest' : 'sdk-fallback';
      reason = fetched.isLatest ? 'none' : 'sdk-fallback';
    }
  } catch {
    reason = 'fetch-error';
  } finally {
    clearTimeout(deadline);
  }

  const selectedVersion = version || DEFAULT_CONNECTION_CONFIG.version;
  const versionLabel = Array.isArray(selectedVersion) && selectedVersion.length === 3
    && selectedVersion.every((part) => Number.isSafeInteger(part) && part >= 0)
    ? selectedVersion.join('.') : 'unknown';
  log(`WhatsApp Web version=${versionLabel} source=${source} reason=${reason}`);
  return version;
}

async function startSocket() {
  const { state, saveCreds } = await useMultiFileAuthState(SESSION_DIR);
  const version = await webVersion();
  if (loggedOut || journalBroken || stopping) return;

  const socket = makeWASocket({
    ...(version ? { version } : {}),
    auth: { ...state, keys: withoutMessageSecrets(state.keys) },
    logger: baileysLogger,
    printQRInTerminal: false,
    browser: ['Nora', 'Chrome', '120.0'],
    syncFullHistory: false,
    markOnlineOnConnect: false,
    // Baileys 7.x needs this to complete the E2EE retry handshake for
    // messages that arrive before their session is established. It is also
    // the creation-message lookup upstream's live `decryptEventResponse`
    // path uses for `encEventResponseMessage` — the recent-message cache
    // answers with the full stanza (its messageContextInfo.messageSecret is
    // the event's enc key) when the creation is still in custody.
    getMessage: async (key) => {
      // The creation lookup feeds secret-keyed decrypts (event responses,
      // the E2EE retry handshake). The read is bound to the stanza's room
      // and creator — a same-id stanza from a foreign room must not answer
      // it; a key that cannot prove its context gets nothing, and the
      // decrypt above fails closed rather than on a borrowed secret.
      const entry = recentMessages.getBound(
        key?.id, (e) => cacheEntryMatchesKey(e, key, { lidToPhone, phoneToLid }),
      );
      return entry?.raw?.message || { conversation: '' };
    },
  });
  sock = socket;
  let closed = false;

  sock.ev.on('creds.update', () => {
    saveCreds();
    lidToPhone = buildLidMap(SESSION_DIR);
    phoneToLid = invertLidMap(lidToPhone);
  });

  socket.ev.on('connection.update', (update) => {
    if (socket !== sock || loggedOut) return;
    const { connection, lastDisconnect, qr } = update;

    if (qr && PAIR_MODE && !closed) {
      // WhatsApp rotates the QR about every 20 s. It carries a session secret, so the
      // runbook runs pairing with the container log driver off.
      log('scan on the phone: Linked Devices -> Link a device (a fresh QR replaces this one every ~20 s)');
      console.log(renderQr(qr));
    }

    if (connection === 'open' && !closed) {
      connected = true;
      openedOnce = true;
      paired = true;
      if (FRESH_SESSION) confirmSession(SESSION_ROOT);
      scheduleReconnect.reset();
      log('connected');
      if (PAIR_MODE) {
        log('pairing complete; credentials saved to session dir');
        // Give Baileys a moment to flush creds before exiting.
        setTimeout(() => process.exit(0), 2500);
      }
    } else if (connection === 'close') {
      const statusCode = lastDisconnect?.error?.output?.statusCode
        ?? lastDisconnect?.error?.output?.payload?.statusCode;
      if (closed && statusCode !== DisconnectReason.loggedOut) return;
      closed = true;
      connected = false;
      if (statusCode === DisconnectReason.loggedOut) {
        // Do NOT delete the session, do NOT reconnect-loop. Keep serving
        // HTTP, so its health can say `signed_out` and the operator can
        // re-pair with the foreground command.
        loggedOut = true;
        paired = false;
        scheduleReconnect.cancel();
        if (FRESH_SESSION && !openedOnce) {
          // The new session was never good, so the one before it is opened again.
          dropSession(SESSION_ROOT);
          process.exit(1);
        }
        log('LOGGED OUT by WhatsApp — session kept on disk; re-pair with: node bridge.js --pair', 'ERROR');
        if (PAIR_MODE) process.exit(1);
      } else if (!journalBroken && !stopping) {
        log(`connection closed (reason=${statusCode ?? 'unknown'}); reconnecting with backoff`, 'WARNING');
        scheduleReconnect.scheduleReconnect();
      }
    }
  });

  sock.ev.on('messages.upsert', ({ messages, type }) => {
    // notify only — never history ('append'/'history' upserts or
    // messaging-history.set), or first pairing would flood the audit trail
    // with replayed history.
    if (type !== 'notify') return;

    for (const msg of messages || []) {
      // Every stanza with an id joins the secret cache first — the
      // messageContextInfo.messageSecret of a poll/event CREATION is the
      // decrypt key a later vote/response needs, and a stub stanza with no
      // `message` must not be dropped before its service evidence runs.
      if (!msg?.key?.id || isBesideConversation(msg)) continue;
      recentMessages.remember(msg);
      let source = msg;
      if (getMessageContent(msg)?.secretEncryptedMessage) {
        // A phone's edit, encrypted with the original's message secret.
        let opened;
        try {
          opened = decryptSecretEdit(msg, {
            recentCache: recentMessages, decode: (b) => proto.Message.decode(b),
            lidToPhone, phoneToLid,
          });
        } catch (err) {
          // Untrusted input: whatever it does, it must not take the rest of
          // this batch down with it.
          opened = { reason: `error:${err?.code || err?.name || 'unknown'}` };
        }
        if (!opened.msg) {
          log(`secret edit not decrypted id=${msg.key.id} reason=${opened.reason}${opened.shape ? ` shape=[${opened.shape}]` : ''}`);
          if (pipeline) {
            onChain(() => pipeline.noteAmbiguous(ambiguousFor(msg, opened))).catch(captureDied);
          }
          continue;
        }
        log(`secret edit decrypted id=${msg.key.id} shape=[${opened.shape}]`);
        source = opened.msg;
      }
      const obsEvents = stanzaObservations(source, obsCtx);
      if (!msg.message) {
        // A service stanza carries no `message` — its evidence is the
        // observation set alone, never a fabricated utterance.
        for (const obsEvent of obsEvents) {
          if (pipeline) {
            onChain(() => pipeline.capture(obsEvent, msg)).catch(captureDied);
          }
        }
        if (obsEvents.length) {
          log(`service stanza id=${msg.key.id} observations=${obsEvents.length}`);
        }
        continue;
      }
      const event = extractMessageEvent(source, { lidToPhone, phoneToLid, recentCache: recentMessages, self: selfForms() });
      if (!event) {
        if (!obsEvents.length) {
          // WHAT WAS DROPPED, by SHAPE only — the message's own keys and the
          // unwrapped content's, never a value. A phone's edit produced no event
          // at all on 2026-09-24 and nothing here said what it had looked like,
          // so there was no way to tell a wrapper this function does not unwrap
          // from an encrypted payload it cannot read.
          const outer = Object.keys(msg.message || {}).join(',');
          const inner = Object.keys(getMessageContent(msg) || {}).join(',');
          log(`dropped id=${msg.key.id} outer=[${outer}] inner=[${inner}]`);
          continue;
        }
        // An object stanza (poll/vote/pin/shared artifact) with no ordinary
        // turn: its observations are the whole event — pure v2 envelopes,
        // not a synthetic empty message.
        for (const obsEvent of obsEvents) {
          log(`observation id=${msg.key.id} kind=${obsEvent.kind}`);
          if (pipeline) {
            onChain(() => pipeline.capture(obsEvent, msg)).catch(captureDied);
          }
        }
        continue;
      }
      // A stanza that is BOTH an ordinary turn and an object report rides
      // one envelope: the first observation is the sidecar; any extras are
      // their own pure observations (the contract carries one sidecar).
      if (obsEvents.length) {
        const [sidecar, ...rest] = obsEvents;
        event.observation = sidecar.observation;
        for (const obsEvent of rest) {
          if (pipeline) {
            onChain(() => pipeline.capture(obsEvent, msg)).catch(captureDied);
          }
        }
      }
      log(`message id=${event.id || '?'} group=${event.is_group} from_me=${event.from_me} edit=${!!event.edit_of} type=${event.type} media=${(event.media || []).length}`);
      if (pipeline) onChain(() => pipeline.capture(event, source)).catch(captureDied);
    }
  });

  // -- Observation callbacks --------------------------------------------------
  // Group deltas, metadata snapshots, join requests, update aggregates and the history sync, whose
  // stanzas carry poll and event secrets: each goes through the SAME pipeline as a message.
  const captureObservations = (events) => {
    for (const obsEvent of events) {
      if (pipeline) {
        onChain(() => pipeline.capture(obsEvent, null)).catch(captureDied);
      }
    }
  };

  sock.ev.on('messages.update', (updates) => {
    for (const upd of updates || []) {
      captureObservations(messagesUpdateObservations(upd, obsCtx));
    }
  });

  sock.ev.on('messaging-history.set', ({ messages: history } = {}) => {
    // Never emitted as events (first-pairing history must not flood the
    // record); remembered so a live vote/response can find its creation
    // secret while the stanzas are still in custody.
    for (const msg of history || []) recentMessages.remember(msg);
  });

  sock.ev.on('groups.upsert', (entries) => {
    for (const entry of entries || []) {
      captureObservations(groupsUpsertObservations(entry, obsCtx));
    }
  });

  sock.ev.on('groups.update', (entries) => {
    for (const entry of entries || []) {
      captureObservations(groupsUpdateObservations(entry, obsCtx));
    }
  });

  sock.ev.on('group-participants.update', (evt) => {
    captureObservations(participantsUpdateObservations(evt, obsCtx));
  });

  sock.ev.on('group.join-request', (evt) => {
    captureObservations(joinRequestObservations(evt, obsCtx));
  });
}

/**
 * Identity fields for an undecryptable secret edit, resolved from the OUTER
 * stanza (the only thing readable) into the same normalized forms a captured
 * event would carry — the admission check and the ambiguous record need them.
 */
function ambiguousFor(msg, opened) {
  const chatJid = normalizeJid(msg.key.remoteJid) || msg.key.remoteJid;
  const group = isGroupJid(chatJid);
  const senderJid = normalizeJid(group && msg.key.participant ? msg.key.participant : msg.key.remoteJid) || '';
  const id = resolveIdentity(senderJid, lidToPhone, phoneToLid);
  return {
    conversationId: conversationIdFor(chatJid, id.phone),
    conversationType: group ? 'group' : 'dm',
    senderId: senderForm(senderJid, id.phone, id.lid),
    stanzaId: msg.key.id || null,
    targetId: getMessageContent(msg)?.secretEncryptedMessage?.targetMessageKey?.id || null,
    reason: opened?.reason || 'undecryptable',
  };
}

/** Nothing can be kept: receive nothing more, and stay up so that the health can say why. Once the
 * journal can be written again the bridge ends, and Compose starts it anew. */
async function untilJournalMended() {
  journalBroken = true;
  scheduleReconnect.cancel();
  try { sock?.end(); } catch { try { sock?.ws?.close(); } catch { /* already gone */ } }
  for (;;) {
    await new Promise((resolve) => { setTimeout(resolve, JOURNAL_RETRY_MS); });
    await onChain(() => {}); // what WhatsApp gave before the end is in the journal or held by it
    try {
      journal.recover();
      journal.probe();
      process.exit(1);
    } catch { /* still broken */ }
  }
}

function captureDied(err) {
  if (err instanceof JournalError) {
    if (journalBroken) return;
    log(`CAPTURE JOURNAL BROKEN — stopping upstream: ${err.message}`, 'ERROR');
    jlog('capture.halt', { reason: 'journal_broken' });
    untilJournalMended();
    return;
  }
  log(`capture pipeline error: ${err?.name || 'error'}`, 'ERROR');
}

// -- Durable bootstrap ---------------------------------------------------------

async function initDurable() {
  // Journal preflight BEFORE upstream receive — the contract's first step,
  // on every restart, not once.
  journal = new Journal(JOURNAL_PATH);
  try {
    journal.probe();
  } catch (err) {
    log(`journal preflight failed (${err?.message || err}); refusing upstream`, 'ERROR');
    await untilJournalMended();
  }
  attachments = new AttachmentStore(ATTACH_DIR);
  actionCtx.attachments = attachments;
  projection = new Projection(PROJECTION_DIR, 'whatsapp', { log });
  projection.start();

  pgPool = DATABASE_URL ? new pg.Pool({ connectionString: DATABASE_URL, max: 4 }) : null;
  // A connection Postgres closes says so with an `error`, idle or in use, and one nobody hears ends
  // the process. The pool lets it go and opens another for the next query.
  pgPool?.on('connect', (client) => client.on('error', (err) => {
    log(`postgres connection lost: ${err?.code || err?.name || 'error'}`, 'WARNING');
  }));
  pgPool?.on('error', () => {}); // said by the connection itself
  actionStore = pgPool ? new ActionStore(pgPool, {
    platform: 'whatsapp', accountKey: ACCOUNT_KEY,
    // The producer evidence an `event_receipt` owner must name — recomputed
    // per call so intents captured after boot count (never a stale snapshot).
    receiptIntents: () => receiptIntentIds(journal, {
      correlationKey: Buffer.from(CORRELATION_KEY_HEX, 'hex'),
      keyVersion: KEY_VERSION,
    }),
  }) : null;

  redisClient = createClient({
    url: REDIS_URL,
    socket: { reconnectStrategy: (retries) => Math.min(1000 * 2 ** Math.min(retries, 5), 30000) },
    // Offline commands reject immediately — a queued XADD that flushes later
    // would sit ahead of newer captures on the chain; the journal + dedupe
    // make rejection the cheaper, idempotent path.
    disableOfflineQueue: true,
  });
  redisClient.on('ready', () => {
    redisUp = true;
    log('redis connected — draining journal');
    if (pipeline) pipeline.pump()?.catch(captureDied);
  });
  redisClient.on('end', () => { redisUp = false; });
  redisClient.on('error', (err) => { redisUp = false; log(`redis error: ${err?.code || err?.name || 'error'}`, 'WARNING'); });
  try {
    await redisClient.connect();
  } catch (err) {
    redisUp = false;
    log(`redis unavailable at boot (${err?.code || err?.name || 'error'}) — capture journals until it returns`, 'WARNING');
  }

  const producer = new StreamProducer(redisClient, streamName('whatsapp', ACCOUNT_KEY));
  new Clearing({ journal, producer, attachments, log }).start();
  pipeline = createPipeline({
    platform: 'whatsapp', accountKey: ACCOUNT_KEY,
    correlationKey: Buffer.from(CORRELATION_KEY_HEX, 'hex'), keyVersion: KEY_VERSION,
    journal, producer, projection, attachments,
    downloadMedia: async (rawMsg) => {
      if (!sock || !connected) throw new Error('not_connected');
      return downloadMediaMessage(rawMsg, 'buffer', {},
        { logger: baileysLogger, reuploadRequest: sock.updateMediaMessage });
    },
    runReceipt: async ({ event_id, request, parent }) => runAction({
      store: actionStore, ctx: actionCtx,
      actionId: `${event_id}:react:0`,
      owner: { kind: 'event_receipt', id: event_id, generation: null },
      op: 'react', request, metrics, tracer, parent,
    }),
    metrics, jlog, tracer, onBroken: captureDied,
  });

  if (redisUp) {
    await onChain(() => pipeline.replay());
  }
  // Periodic drain — a Redis flap or a mid-run outage leaves the journal
  // pending; the head-first drain publishes it back in order.
  const drainTimer = setInterval(() => {
    if (redisUp && pipeline) pipeline.pump()?.catch(captureDied);
  }, 60000);
  drainTimer.unref();
}

// -- HTTP surface -------------------------------------------------------------

// Serialise sendMessage calls across concurrent HTTP handlers: overlapping
// sends on one Baileys socket can misroute at the protocol level (Hermes
// #33360). One in flight at a time.
const SEND_TIMEOUT_MS = 60000;
const inTurn = createSendQueue(SEND_TIMEOUT_MS);
function sendWithTimeout(jid, payload, opts = {}) {
  return inTurn(() => sock.sendMessage(jid, payload, opts));
}

const links = PAIR_MODE ? null : new Linking({
  root: SESSION_ROOT, dir: SESSION_DIR, digits: jidUserDigits, draw: qrRows, log,
  signedOut: () => !paired,
  // Nothing listens to what this socket receives: it only links.
  open: async (dir) => {
    const { state, saveCreds } = await useMultiFileAuthState(dir);
    const version = await webVersion();
    let kept = Promise.resolve();
    let failed = null;
    const socket = makeWASocket({ ...(version ? { version } : {}), auth: state,
      logger: baileysLogger, printQRInTerminal: false, browser: ['Nora', 'Chrome', '120.0'],
      syncFullHistory: false, markOnlineOnConnect: false });
    socket.ev.on('creds.update', () => {
      kept = kept.then(saveCreds).catch((err) => { failed = err; });
    });
    return { socket, saved: async () => { await kept; if (failed) throw failed; } };
  },
  // Compose starts the container again, and the bridge opens the new session.
  restart: () => process.exit(0),
});

const operations = PAIR_MODE ? null
  : new Operations({ store: () => actionStore, ctx: actionCtx, links, metrics, tracer });
const server = PAIR_MODE ? null : http.createServer(createPart({
  callers,
  reads: whatsappReads({
    socket: () => (connected ? sock : null),
    maps: () => ({ lidToPhone, phoneToLid }),
    self: () => ({ accounts: [...selfAliases()], name: sock.user?.name || sock.user?.verifiedName }),
  }),
  operations,
  files: () => attachments,
  // An account that WhatsApp shut out keeps its session on disk, so it stays set up.
  health: () => healthParts({ setUp: paired || loggedOut, signedIn: paired && !loggedOut,
    connected: Boolean(sock && connected),
    broken: journalBroken, unknown: projection?.accessUnknown ?? null,
    stale: Boolean(projection?.stale), queue: redisUp }),
  metrics, tracer, log,
}));

// -- Stop ----------------------------------------------------------------------

const atMost = (ms, work) => Promise.race([work,
  new Promise((resolve) => { setTimeout(resolve, ms); })]).catch(() => {});

/** Asked to stop: take no call in any more, let the acts under way end, keep what WhatsApp gave, and
 * leave. An act that takes longer has its record begun, so it is in doubt and never repeated. Docker
 * kills the container after 10 s. A second signal ends it at once. */
async function stop() {
  if (stopping) process.exit(1);
  stopping = true;
  log('stopping');
  scheduleReconnect.cancel();
  // A connection whose last call ends only now would else stay open for its next one.
  setInterval(() => server.closeIdleConnections(), 50).unref();
  await atMost(5000, Promise.all([
    new Promise((resolve) => { server.close(resolve); }), operations.settled()]));
  await atMost(1000, Promise.resolve(pipeline?.pump())); // a receipt under way needs the socket
  try { sock?.end(); } catch { /* already gone */ }
  await new Promise((resolve) => { setTimeout(resolve, 100); }); // what it was still decrypting
  await atMost(1500, onChain(() => {}));
  await atMost(1000, tracer?.shutdown());
  process.exit(0);
}
// As process 1 of its container nothing else ends it.
if (!PAIR_MODE) for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => void stop());

// -- Boot ----------------------------------------------------------------------

// Pairing serves no HTTP, so it never contends for the live bridge's port.
if (!PAIR_MODE) {
  server.listen(PORT, '0.0.0.0', () => {
    log(`listening on 0.0.0.0:${PORT} (session: ${SESSION_DIR})`);
    if (!paired) {
      log('NOT PAIRED — no creds.json in session dir. HTTP surface is up; pair with: node bridge.js --pair');
    }
  });
}

// Durable bootstrap BEFORE upstream receive: journal probe → custody dir →
// projection → Redis → journal replay, all ahead of the first stanza.
if (!PAIR_MODE) {
  // A journal that can't be replayed is as broken as one that can't be written.
  await initDurable().catch((err) => {
    if (!(err instanceof JournalError)) throw err;
    captureDied(err);
  });
}

if (PAIR_MODE) {
  log('pairing mode: scan the QR');
  startSocket().catch((err) => {
    log(`pairing failed: ${err?.message || err}`, 'ERROR');
    process.exit(1);
  });
} else if (paired) {
  scheduleReconnect.scheduleReconnect();
}
// Unpaired normal boot: serve HTTP, say `not_set_up` and wait for the
// operator to run the pairing flow; do not open a socket that would only
// emit QRs nobody is watching.
