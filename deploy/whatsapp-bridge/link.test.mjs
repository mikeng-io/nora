import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { jidUserDigits, qrRows } from './bridge_helpers.js';
import { JOINING_MS, Linking, UNWATCHED_MS, confirmSession, dropSession, sessionAt } from './link.js';

const OURS = '85290000001:7@s.whatsapp.net';
const ID = '00000000-0000-4000-8000-000000000001';
const OTHER = '00000000-0000-4000-8000-000000000002';
const settled = () => new Promise(setImmediate);

/** The library's order: whose phone it was is told first, and only then is the link completed. */
function phone(dir) {
  const socket = { ev: new EventEmitter(), open: true, linked: false, end: () => { socket.open = false; } };
  socket.shows = (qr) => socket.ev.emit('connection.update', { qr });
  socket.scans = (jid) => {
    writeFileSync(path.join(dir, 'creds.json'), JSON.stringify({ me: { id: jid } }));
    socket.ev.emit('creds.update', { me: { id: jid } });
    if (socket.open) socket.linked = true;
  };
  socket.closes = () => socket.ev.emit('connection.update', { connection: 'close' });
  return socket;
}

const how = async (linking, id = ID) => { const { state, code } = await linking.ask(id); return { state, code }; };

function bridge({ me = OURS, signedOut = true, unused = false } = {}) {
  const root = mkdtempSync(path.join(tmpdir(), 'link-'));
  if (!unused) writeFileSync(path.join(root, 'creds.json'), JSON.stringify(me ? { me: { id: me } } : {}));
  writeFileSync(path.join(root, 'lid-mapping-1.json'), '"2"');
  const sockets = [], logs = [], state = { now: 1_000, restarts: 0 };
  const linking = new Linking({
    root, dir: root, digits: jidUserDigits, draw: (qr) => [qr], log: (line) => logs.push(line),
    signedOut: () => signedOut, unused: () => unused, now: () => state.now, restart: () => { state.restarts += 1; },
    open: async (dir) => { const socket = phone(dir); sockets.push(socket); return { socket, saved: async () => {} }; },
  });
  return { root, linking, sockets, logs, state, made: () => readdirSync(root).filter((n) => n.startsWith('linked-')) };
}

test('the same number is linked: the new session is opened next, and the old one is still whole', async () => {
  const { root, linking, sockets, logs, made } = bridge();
  assert.deepEqual(await how(linking), { state: 'starting', code: null });
  sockets[0].shows('first');
  assert.deepEqual(await how(linking), { state: 'showing', code: ['first'] });
  sockets[0].shows('second');
  assert.deepEqual((await linking.ask(ID)).code, ['second'], 'a newer code takes its place');
  sockets[0].scans(OURS.replace(':7', ':9'));
  assert.deepEqual(await how(linking), { state: 'joining', code: null });
  assert.deepEqual(sessionAt(root), { dir: root, fresh: false }, 'not before it is whole');
  sockets[0].closes();
  await settled();
  const [name] = made();
  assert.deepEqual(sessionAt(root), { dir: path.join(root, name), fresh: true });
  assert.ok(existsSync(path.join(root, name, 'lid-mapping-1.json')));
  assert.equal(JSON.parse(readFileSync(path.join(root, 'creds.json'), 'utf8')).me.id, OURS);
  assert.doesNotMatch(logs.join(' '), /first|second|8529/);

  // The bridge that starts next knows of it still.
  const next = new Linking({ root, dir: root, digits: jidUserDigits, draw: String, log: () => {}, signedOut: () => true, open: () => assert.fail('no second attempt'), restart: () => {} });
  assert.equal((await next.ask(ID)).state, 'joining');
  confirmSession(root);
  assert.equal((await next.ask(ID)).state, 'linked');
  assert.deepEqual(sessionAt(root), { dir: path.join(root, name), fresh: false });
});

test('another number is hung up on before the link is completed, and nothing of it stays', async () => {
  const { root, linking, sockets, made, state } = bridge();
  await linking.ask(ID);
  sockets[0].shows('code');
  sockets[0].scans('85290000002:3@s.whatsapp.net');
  assert.deepEqual(await how(linking), { state: 'other_number', code: null });
  sockets[0].closes();
  await settled();
  assert.deepEqual([sockets[0].linked, made(), sessionAt(root).dir, sockets.length, state.restarts], [false, [], root, 1, 0]);
});

test('a session that never came up gives way to the one before it', async () => {
  const { root, linking, sockets } = bridge();
  await linking.ask(ID);
  sockets[0].scans(OURS);
  sockets[0].closes();
  await settled();
  dropSession(root);
  assert.deepEqual(sessionAt(root), { dir: root, fresh: false });
  const next = new Linking({ root, dir: root, digits: jidUserDigits, draw: String, log: () => {}, signedOut: () => true, open: () => assert.fail('no second attempt'), restart: () => {} });
  assert.equal((await next.ask(ID)).state, 'failed');
});

test('an attempt this process did not begin is never begun again under the same identity', async () => {
  const later = (root) => new Linking({ root, dir: root, digits: jidUserDigits, draw: String, log: () => {}, signedOut: () => true, open: () => assert.fail('no second attempt'), restart: () => {} });
  const shown = bridge();
  await shown.linking.ask(ID);
  shown.sockets[0].shows('code');
  assert.equal((await how(later(shown.root))).state, 'closed', 'no phone had taken it');
  const taken = bridge();
  await taken.linking.ask(ID);
  taken.sockets[0].scans(OURS);
  assert.equal((await how(later(taken.root))).state, 'uncertain');
  assert.equal(later(taken.root).peek(OTHER), null);
});

test('a link the phone has made stays whole when another attempt is asked for', async () => {
  for (const installed of [false, true]) {
    const { root, linking, sockets, made, state } = bridge();
    await linking.ask(ID);
    sockets[0].scans(OURS);
    if (installed) { sockets[0].closes(); await settled(); }
    assert.equal((await linking.ask(OTHER)).state, 'working');
    assert.equal(linking.peek(OTHER), null);
    if (!installed) { sockets[0].closes(); await settled(); }
    assert.deepEqual([sockets.length, state.restarts], [1, 0]);
    assert.deepEqual(sessionAt(root), { dir: path.join(root, made()[0]), fresh: true });
    assert.equal(linking.peek(ID).state, 'joining');
  }
});

test('a link that is being made is left alone, and one WhatsApp never closes is opened all the same', async () => {
  const { root, linking, sockets, state, made } = bridge();
  await linking.ask(ID);
  sockets[0].scans(OURS);
  state.now += JOINING_MS; // long past the time anybody asked
  linking.sweep();
  await settled();
  assert.deepEqual([sockets[0].open, linking.peek(ID).state, sessionAt(root).dir], [true, 'joining', root]);
  state.now += 1;
  linking.sweep();
  linking.sweep();
  await settled();
  assert.deepEqual([sockets[0].open, linking.peek(ID).state], [false, 'joining']);
  assert.deepEqual(sessionAt(root), { dir: path.join(root, made()[0]), fresh: true });
});

test('a new session that is named and not there is not joining for good', async () => {
  const { root, linking, sockets, made } = bridge();
  await linking.ask(ID);
  sockets[0].scans(OURS);
  sockets[0].closes();
  await settled();
  rmSync(path.join(root, made()[0]), { recursive: true });
  const next = new Linking({ root, dir: root, digits: jidUserDigits, draw: String, log: () => {}, signedOut: () => true, open: () => assert.fail('no second attempt'), restart: () => {} });
  assert.equal((await next.ask(ID)).state, 'uncertain');
});

test('looking at how an attempt stands does not keep it going', async () => {
  const { linking, state } = bridge();
  await linking.ask(ID);
  state.now += UNWATCHED_MS + 1;
  assert.equal(linking.peek(ID).state, 'starting');
  linking.sweep();
  assert.equal(linking.peek(ID).state, 'closed');
});

test('nothing begins while the link works, or where nobody knows which number it was', async () => {
  for (const [given, state] of [[{ signedOut: false }, 'working'], [{ me: null }, 'no_number']]) {
    const { linking, sockets, made } = bridge(given);
    assert.deepEqual([await how(linking), sockets.length, made()], [{ state, code: null }, 0, []]);
  }
});

/** What a bridge that never had an account is asked for the first. */
const begins = async (linking, id = ID) => (await linking.ask(id, { first: true })).state;

test('where no account ever was, the first phone is linked and its session is opened next', async () => {
  const { root, linking, sockets, made, state } = bridge({ unused: true });
  assert.equal(await begins(linking), 'starting');
  sockets[0].shows('first');
  assert.deepEqual(await linking.ask(ID, { first: true }), { state: 'showing', code: ['first'], at: 1_000 });
  sockets[0].scans(OURS);
  assert.deepEqual([sockets[0].linked, await begins(linking)], [true, 'joining']);
  sockets[0].closes();
  await settled();
  assert.deepEqual(sessionAt(root), { dir: path.join(root, made()[0]), fresh: true });
  assert.equal(existsSync(path.join(root, 'creds.json')), false, 'nothing is written beside it');
  assert.equal(state.restarts, 0, 'not before its answer can be read');
  confirmSession(root);
  assert.deepEqual([linking.peek(ID).state, sessionAt(root).fresh], ['joining', false]);
});

test('without the word that it is the first, nothing begins where no account ever was', async () => {
  const { linking, sockets, made } = bridge({ unused: true });
  assert.deepEqual([await how(linking), sockets.length, made()], [{ state: 'no_number', code: null }, 0, []]);
});

test('the word that it is the first takes the place of no account that is or was there', async () => {
  const works = bridge({ signedOut: false });
  assert.equal(await begins(works.linking), 'working');
  const unknown = bridge({ me: null });
  assert.equal(await begins(unknown.linking), 'no_number');
  assert.deepEqual([...works.sockets, ...unknown.sockets, ...works.made(), ...unknown.made()], []);
  const lost = bridge({ unused: true });
  writeFileSync(path.join(lost.root, 'link.json'), JSON.stringify({ current: 'linked-1' }));
  assert.equal(await begins(lost.linking), 'no_number', 'one was linked, and its session is gone');
  const signedOut = bridge();
  assert.equal(await begins(signedOut.linking), 'starting');
  signedOut.sockets[0].scans('85290000002:3@s.whatsapp.net');
  assert.deepEqual([signedOut.linking.peek(ID).state, signedOut.sockets[0].linked, signedOut.made()], ['other_number', false, []]);
});

test('a session on the disk that names no number is no place for a first account', async () => {
  const { root, linking, sockets, made } = bridge({ unused: true });
  writeFileSync(path.join(root, 'creds.json'), '{}');
  assert.deepEqual([await begins(linking), sockets.length, made()], ['no_number', 0, []]);
});

test('an account this process had is no place for a first one, though its session is gone', async () => {
  const { root, linking, sockets, made } = bridge({ unused: false });
  rmSync(path.join(root, 'creds.json'));
  assert.deepEqual([await begins(linking), sockets.length, made()], ['no_number', 0, []]);
});

test('a first phone is refused where another was linked at the host meanwhile', async () => {
  const { root, linking, sockets, made } = bridge({ unused: true });
  await begins(linking);
  writeFileSync(path.join(root, 'creds.json'), JSON.stringify({ me: { id: OURS } }));
  sockets[0].scans('85290000002:3@s.whatsapp.net');
  assert.deepEqual([linking.peek(ID).state, sockets[0].linked, made()], ['other_number', false, []]);
});

test('new codes come while somebody looks, and end with whoever stopped looking or was followed', async () => {
  const { linking, sockets, state, made } = bridge();
  await linking.ask(ID);
  sockets[0].shows('one');
  sockets[0].closes();
  await settled();
  sockets[1].shows('two');
  assert.deepEqual(await how(linking), { state: 'showing', code: ['two'] });
  state.now += UNWATCHED_MS + 1;
  linking.sweep();
  assert.deepEqual([await how(linking), sockets[1].open, made()], [{ state: 'closed', code: null }, false, []]);
  await linking.ask(OTHER);
  assert.equal(sockets.length, 3);
});

test('a code is drawn as square rows of dark and light', () => {
  const rows = qrRows('a made up code');
  assert.ok(rows.length >= 21 && rows.every((row) => row.length === rows.length && /^[01]+$/.test(row)));
  assert.ok(rows[0].startsWith('1111111'));
});
