/** What the bridge lets go of, from the cases all three languages share. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fs, { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import promises from 'node:fs/promises';
import { syncBuiltinESMExports } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';

import { ALLOWED, Clearing } from './clearing.js';
import { canonicalDigest } from './envelope.js';
import { Journal } from './journal.js';
import { AttachmentStore } from './media.js';

const CASES = JSON.parse(readFileSync(new URL('../../tests/fixtures/bridge_clearing.json', import.meta.url), 'utf8'));
const NOW = 1_800_000_000_000;
const ago = (days) => Math.round(NOW - days * 24 * 3600 * 1000);

/** A journal and a folder of files, with a store that answers `unfinishedSources`. */
async function world(during) {
  const dir = mkdtempSync(path.join(tmpdir(), 'clearing-'));
  try {
    const journal = new Journal(path.join(dir, 'capture'));
    const attachments = new AttachmentStore(path.join(dir, 'files'));
    const said = [];
    const storeState = { unfinished: new Set(), away: false };
    let setAsideList = [];
    const w = {
      dir, journal, attachments, said, storeState,
      setAside: (list) => { setAsideList = list; },
      clearing: () => new Clearing({
        journal, attachments, now: () => NOW, log: (line) => said.push(line),
        setAside: () => setAsideList,
        store: {
          unfinishedSources: async () => {
            if (storeState.away) throw new Error('away');
            return storeState.unfinished;
          },
        },
      }),
      allow: () => writeFileSync(path.join(dir, ALLOWED), ''),
      file(key, days) {
        writeFileSync(path.join(attachments.dir, key), 'generated');
        utimesSync(path.join(attachments.dir, key), ago(days) / 1000, ago(days) / 1000);
      },
      message(id, days, handed, files = [], more = {}) {
        journal.append({
          envelope: {
            event_id: id, source_key: `source ${id}`, received_ms: ago(days),
            attachments: files.map((key) => ({ key })), message: {},
          },
          ...more,
        });
        if (handed) journal.append({ enqueued: { event_id: id, stream_id: 'intake', orig_event_id: id } });
      },
      ids: () => journal.recover().filter((r) => r.envelope).map((r) => r.envelope.event_id),
      files: () => readdirSync(attachments.dir),
    };
    journal.probe();
    await during(w);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

test('only what is old and finished goes, with the files nothing else names', () => world(async (w) => {
  const { unfinished, lines, other_files: others, unfinished_count: unfinishedCount } = CASES.clearing;
  w.storeState.unfinished = new Set(unfinished.map((id) => canonicalDigest(`source ${id}`)));
  const files = [];
  for (const line of lines) {
    if (line.unclear) { w.journal.append({ ambiguous: { received_ms: ago(line.days) } }); continue; }
    files.push({ name: `file-of-${line.id}`, ...line });
    w.file(`file-of-${line.id}`, line.days);
    // Changes of state are cleared like any other line.
    w.message(line.id, line.days, line.handed, [`file-of-${line.id}`], { transitions: [{ key: 'k', state: line.id }] });
  }
  for (const other of others) { files.push(other); w.file(other.name, other.days); }
  w.allow();
  assert.equal(await w.clearing().once(), true);
  assert.deepEqual(w.ids(), lines.filter((l) => l.id && !l.goes).map((l) => l.id));
  assert.equal(w.journal.recover().filter((r) => r.ambiguous).length, 1);
  assert.deepEqual(w.journal.recover().filter((r) => r.enqueued).map((r) => r.enqueued.event_id),
    lines.filter((l) => l.handed && !l.goes).map((l) => l.id), 'a mark goes with its message');
  assert.deepEqual(w.files().sort(), files.filter((f) => !f.goes).map((f) => f.name).sort());
  assert.ok(w.said.some((line) => line.startsWith(`${unfinishedCount} arrivals older than seven days stay`)));
}));

test('a set-aside event leaves the journal once old, while its files stay as long as the spool holds it', () => world(async (w) => {
  const env = {
    event_id: 'refused-old', source_key: 'source refused-old', received_ms: ago(9),
    attachments: [{ key: 'kept-file' }], message: {},
  };
  w.journal.append({ envelope: env });
  w.journal.append({ set_aside: { event_id: 'refused-old', reason: 'bad_shape' } });
  w.file('kept-file', 9);
  w.setAside([env]);
  w.allow();
  assert.equal(await w.clearing().once(), true);
  assert.deepEqual(w.ids(), []);
  assert.deepEqual(w.files(), ['kept-file']);
}));

test('nothing goes before the first clearing is allowed, or once that is taken back', () => world(async (w) => {
  w.message('old', 9, true, ['gone']);
  w.file('gone', 9);
  w.file('too new to go', 1);
  const clearing = w.clearing();
  assert.equal(await clearing.once(), false);
  assert.equal(await clearing.once(), false);
  assert.deepEqual([w.ids(), w.files()], [['old'], ['gone', 'too new to go']]);
  assert.equal(w.said.filter((line) => line.includes('it would take 3 journal lines and 1 files (9 bytes)')).length, 1);
  w.allow();
  assert.equal(await clearing.once(), true);
  assert.deepEqual([w.ids(), w.files()], [[], ['too new to go']]);
  rmSync(path.join(w.dir, ALLOWED));
  w.message('old too', 9, true, ['gone too']);
  w.file('gone too', 9);
  assert.equal(await clearing.once(), false);
  assert.deepEqual([w.ids(), w.files()], [['old too'], ['gone too', 'too new to go']]);
}));

const full = () => { throw Object.assign(new Error('made up'), { code: 'ENOSPC' }); };
for (const [fault, breaks] of Object.entries({
  'no room': (t) => t.mock.method(fs, 'statfsSync', () => ({ bavail: 16 * 1024 * 1024 - 1, bsize: 1 })),
  'in the copy': (t) => {
    const { open } = promises;
    t.mock.method(promises, 'open', async (...args) => {
      const file = await open(...args);
      return { writeFile: (data) => file.writeFile(data), sync: full, close: () => file.close() };
    });
  },
  'in its last part': (t) => t.mock.method(fs, 'fsyncSync', full),
})) {
  test(`a copy that does not become the journal leaves nothing: ${fault}`, (t) => world(async (w) => {
    w.message('old', 9, true, ['gone']);
    w.file('gone', 9);
    w.allow();
    const before = readFileSync(w.journal.path);
    breaks(t);
    syncBuiltinESMExports();
    try {
      await assert.rejects(w.clearing().once());
    } finally { t.mock.restoreAll(); syncBuiltinESMExports(); }
    assert.deepEqual(readFileSync(w.journal.path), before);
    assert.equal(existsSync(`${w.journal.path}.shorter`), false);
    assert.deepEqual(w.files(), [], 'on a full disk the files make the room');
    w.message('new', 0, true);
    assert.equal(await w.clearing().once(), true);
    assert.deepEqual(w.ids(), ['new']);
  }));
}

test('a copy that a stop left goes at the start', () => world(async (w) => {
  writeFileSync(`${w.journal.path}.shorter`, 'half');
  w.clearing();
  assert.equal(existsSync(`${w.journal.path}.shorter`), false);
}));

test('a leave taken back is not given again by a start', () => world(async (w) => {
  assert.equal(await w.clearing().once(), true);
  rmSync(path.join(w.dir, ALLOWED));
  assert.equal(await w.clearing().once(), false);
  assert.equal(existsSync(path.join(w.dir, ALLOWED)), false);
}));

test('a new installation clears by itself', () => world(async (w) => {
  const clearing = w.clearing();
  w.message('old', 9, true, ['gone']);
  w.file('gone', 9);
  assert.equal(await clearing.once(), true);
  assert.ok(existsSync(path.join(w.dir, ALLOWED)));
  assert.deepEqual([w.ids(), w.files()], [[], []]);
}));

test('while the store is away nothing goes', () => world(async (w) => {
  w.message('old', 9, true, ['gone']);
  w.file('gone', 9);
  w.allow();
  w.storeState.away = true;
  await assert.rejects(w.clearing().once());
  assert.deepEqual([w.ids(), w.files()], [['old'], ['gone']]);
}));

test('a legacy Redis stream_id mark never counts as handed over, and journal is read before unfinishedSources', () => world(async (w) => {
  w.journal.append({
    envelope: {
      event_id: 'legacy-1', source_key: 'source legacy-1', received_ms: ago(9),
      attachments: [{ key: 'legacy-file' }], message: {},
    },
  });
  w.journal.append({ enqueued: { event_id: 'legacy-1', stream_id: '1700000000000-0', orig_event_id: 'legacy-1' } });
  w.file('legacy-file', 9);
  // Handed over during unfinishedSources(): reading journal first must keep this un-handed arrival.
  w.journal.append({
    envelope: {
      event_id: 'raced-1', source_key: 'source raced-1', received_ms: ago(9),
      attachments: [{ key: 'raced-file' }], message: {},
    },
  });
  w.file('raced-file', 9);
  w.allow();
  const clearing = new Clearing({
    journal: w.journal, attachments: w.attachments, now: () => NOW,
    log: (line) => w.said.push(line),
    store: {
      unfinishedSources: async () => {
        w.journal.append({ enqueued: { event_id: 'raced-1', stream_id: 'intake', orig_event_id: 'raced-1' } });
        return new Set();
      },
    },
  });
  assert.equal(await clearing.once(), true);
  assert.deepEqual(w.ids().sort(), ['legacy-1', 'raced-1']);
  assert.deepEqual(w.files().sort(), ['legacy-file', 'raced-file']);
}));

test('a file that comes again is as new as one that comes first', () => world(async (w) => {
  const { key } = w.attachments.putInbound(Buffer.from('generated'));
  for (const again of [
    () => w.attachments.putInbound(Buffer.from('generated')),
    () => w.attachments.take(key, createHash('sha256').update('generated').digest('hex'), [Buffer.from('generated')]),
  ]) {
    w.file(key, 9);
    utimesSync(path.join(w.attachments.dir, key), 1, 1);
    await again();
    w.attachments.release(key, Date.now() - 60_000);
    assert.deepEqual(w.files(), [key]);
  }
}));

test('once started it clears by itself, and the bridge starts it', () => world(async (w) => {
  w.message('old', 9, true, ['gone']);
  w.file('gone', 9);
  w.allow();
  w.clearing().start({ firstLookMs: 1 });
  for (let i = 0; i < 500 && (w.files().length || w.ids().length); i++) await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.deepEqual([w.ids(), w.files()], [[], []]);
  assert.match(readFileSync(new URL('./bridge.js', import.meta.url), 'utf8'),
    /new Clearing\(\{\s*journal, store: actionStore, attachments,/);
}));
