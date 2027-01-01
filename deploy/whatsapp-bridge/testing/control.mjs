// WhatsApp's servers as the stand-in knows them, and the hand that starts and ends the bridge: the
// control address `tests/README.md` «A server in another language» asks for. It prints one JSON line
// with its address and the bridge's. Settings stand beside the bridge's own in the environment.
import { execFile, spawn } from 'node:child_process';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

import { BufferJSON, initAuthCreds } from '@whiskeysockets/baileys';

import { ME, ROOM } from './world.mjs';

/** A folder for the session, the journal and the files. */
const KEPT = process.env.STAND_IN_KEPT;
/** A container that exists already, in place of a process here. */
const CONTAINER = process.env.STAND_IN_CONTAINER;
/** It starts as it is installed, before any phone was linked. */
const NEVER_LINKED = Boolean(process.env.STAND_IN_NEVER_LINKED);
const PORT = Number(process.env.NORA_BRIDGE_PORT);
const FOLDER = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const docker = (...args) => promisify(execFile)('docker', args);

const sent = [];           // every effect, in order
const waiting = [];        // what people wrote while nobody was connected
let holds = 0, late = 0, loses = false, breaks = false, signedOut = false, stopped = true;
let starts = 0;
let bridge = null, events = null, linking = null, opened = Promise.withResolvers();

const say = (to, event) => to.write(`${JSON.stringify(event)}\n`);
const deliver = () => { while (events && waiting.length) say(events, waiting.shift()); };

async function start() {
  starts += 1;
  stopped = false;
  opened = Promise.withResolvers();
  if (CONTAINER) return docker('start', CONTAINER);
  bridge = spawn(process.execPath, ['--import', './testing/stand_in.mjs', 'bridge.js', '--session', path.join(KEPT, 'session')], {
    cwd: FOLDER, stdio: ['ignore', 'inherit', 'inherit'],
    env: { ...process.env, STAND_IN_WHATSAPP: `http://127.0.0.1:${server.address().port}` } });
  // One that ends by itself is started again, as Compose does.
  bridge.on('exit', () => { if (!stopped) void start(); });
  return bridge;
}

async function stop() {
  stopped = true;
  events = null;
  if (CONTAINER) return docker('kill', CONTAINER).catch(() => {});
  if (!bridge || bridge.exitCode !== null || bridge.signalCode !== null) return undefined;
  const gone = new Promise((resolve) => { bridge.once('exit', resolve); });
  bridge.kill('SIGKILL');
  return gone;
}

/** As `docker stop` does it, or twice. Answers with its exit code and the seconds it took. */
async function ask({ twice = false }) {
  stopped = true;
  const began = performance.now();
  const gone = new Promise((resolve) => { bridge.once('exit', resolve); });
  bridge.kill('SIGTERM');
  if (twice) setTimeout(() => bridge.kill('SIGTERM'), 300);
  const code = await gone;
  events = null;
  return { code, seconds: (performance.now() - began) / 1000 };
}

const address = () => ({ address: `http://127.0.0.1:${PORT}` });

const ROUTES = {
  'GET /effects': () => ({ effects: sent.length }),
  'GET /sent': () => sent,
  'POST /lose': () => { loses = true; return {}; },
  'POST /break': () => { breaks = true; return {}; },
  /** The next effect happens, and WhatsApp says so only after so many seconds. */
  'POST /hold': ({ seconds }) => { holds = seconds; return {}; },
  /** The bridge that starts next is connected only after so many seconds. */
  'POST /late': ({ seconds }) => { late = seconds; return {}; },
  'POST /restart': async () => { await stop(); await start(); await opened.promise; return address(); },
  'POST /stop': async () => { await stop(); return {}; },
  'POST /ask-to-stop': ask,
  'POST /start': async () => { await start(); await opened.promise; return address(); },
  /** Somebody writes; it waits where the bridge is away. */
  'POST /write': ({ id, text, room = ROOM }) => {
    waiting.push({ type: 'message', message: { key: { remoteJid: room, id, fromMe: false, ...(room.endsWith('@g.us') ? { participant: '100000000000002@lid' } : {}) },
      message: { conversation: text }, messageTimestamp: Math.floor(Date.now() / 1000), pushName: 'Somebody' } });
    deliver();
    return {};
  },
  'POST /sign-out': () => { signedOut = true; say(events, { type: 'signedOut' }); return {}; },
  /** A phone scans the code there is, and WhatsApp closes the connection after so many seconds. */
  'POST /scan': ({ seconds = 0 }) => { signedOut = false; say(linking, { type: 'scanned', me: ME, seconds }); return {}; },
  /** How often the bridge was started. */
  'GET /starts': () => ({ starts }),
  'POST /whatsapp/open': () => { opened.resolve(); deliver(); return {}; },
};

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://control');
  if (url.pathname === '/whatsapp/events') {
    res.writeHead(200).flushHeaders();
    if (url.searchParams.has('link')) {
      linking = res;
      say(res, { type: 'code', qr: 'a made up code' });
    } else {
      res.on('close', () => { if (events === res) events = null; });
      events = res;
      setTimeout(() => say(res, { type: signedOut ? 'signedOut' : 'open' }), late * 1000);
      late = 0;
    }
    return;
  }
  const pieces = [];
  for await (const piece of req) pieces.push(piece);
  const told = pieces.length ? JSON.parse(Buffer.concat(pieces).toString() || '{}') : {};
  if (url.pathname === '/whatsapp/effect') {
    sent.push(told);
    if (loses) { loses = false; return; }           // it happened, and nobody ever hears so
    if (breaks) { breaks = false; res.destroy(); events?.destroy(); return; }
    const seconds = holds;
    holds = 0;
    setTimeout(() => res.end('{}'), seconds * 1000);
    return;
  }
  const route = ROUTES[`${req.method} ${url.pathname}`];
  if (!route) { res.writeHead(404).end('{}'); return; }
  res.end(JSON.stringify(await route(told)));
});

const session = path.join(KEPT, 'session');
if (NEVER_LINKED) mkdirSync(session, { recursive: true });
else if (!existsSync(path.join(session, 'creds.json'))) {
  mkdirSync(session, { recursive: true });
  writeFileSync(path.join(session, 'creds.json'), JSON.stringify({ ...initAuthCreds(), me: ME }, BufferJSON.replacer));
}
// A container reaches it by the host's address; a process of this machine by the loopback alone.
server.listen(Number(process.env.STAND_IN_PORT ?? 0), CONTAINER ? '0.0.0.0' : '127.0.0.1', async () => {
  await start();
  if (!NEVER_LINKED) await opened.promise;
  console.log(JSON.stringify({ control: `http://127.0.0.1:${server.address().port}`, ...address() }));
});
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, async () => { await stop(); process.exit(0); });
