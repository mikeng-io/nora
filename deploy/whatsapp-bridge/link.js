// Linking the account while the bridge runs, again or for the first time
// (docs/design/platform/whatsapp.md «Linking again»).
// Nothing here writes to the old session. `link.json` says which directory the bridge opens.
import {
  copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync,
} from 'node:fs';
import path from 'node:path';

const FILE = 'link.json';
const MADE = /^linked-[0-9]+$/;
/** An attempt ends once nobody asked about it for so long, in ms. */
export const UNWATCHED_MS = 20_000;
/** WhatsApp closes the connection soon after a phone took the code. When it has not after so long,
 * the bridge does, in ms. */
export const JOINING_MS = 60_000;
/** So long after its answer was ready the bridge starts again, so that it can still be read. */
const RESTART_MS = 1_000;
/** So many connections one attempt makes, each good for some codes. */
const TRIES = 6;

function record(root) {
  try {
    const { current = null, next = null, id = null, state = null, at = null } = JSON.parse(
      readFileSync(path.join(root, FILE), 'utf8'));
    return { current, next, id, state, at };
  } catch {
    return { current: null, next: null, id: null, state: null, at: null };
  }
}

function keep(root, value) {
  const file = path.join(root, FILE);
  writeFileSync(`${file}.new`, JSON.stringify(value), { mode: 0o600 });
  renameSync(`${file}.new`, file);
}

const usable = (root, dir) => typeof dir === 'string' && MADE.test(dir)
  && existsSync(path.join(root, dir, 'creds.json'));

/** The session to open: `fresh` until it was open once. */
export function sessionAt(root) {
  const { current, next } = record(root);
  if (usable(root, next)) return { dir: path.join(root, next), fresh: true };
  return { dir: usable(root, current) ? path.join(root, current) : root, fresh: false };
}

/** The new session came up, so it is the one from now on. */
export function confirmSession(root) {
  const was = record(root);
  if (was.next) keep(root, { ...was, current: was.next, next: null, state: 'linked' });
}

/** The new session never came up, so the old one is opened again. */
export function dropSession(root) {
  const was = record(root);
  if (was.next) keep(root, { ...was, next: null, state: 'failed' });
}

/** Whom a session belongs to, by the digits of the phone; null where that is not known. */
export function numberOf(dir, digits) {
  try {
    return digits(JSON.parse(readFileSync(path.join(dir, 'creds.json'), 'utf8')).me?.id) || null;
  } catch {
    return null;
  }
}

/** How an attempt stands that this process did not begin. One that no phone had taken ended with its
 * process; of one that was taken and never kept, nobody can say. */
function toldLater(root, { next, state }) {
  if (usable(root, next)) return 'joining';
  return { begun: 'closed', taken: 'uncertain', joining: 'uncertain' }[state] ?? state;
}

/**
 * One attempt at a time. `open(dir)` makes a socket over a directory, as Baileys has it; `draw(qr)`
 * the rows of its picture. The code is in memory alone and in the answer to whoever asks.
 */
export class Linking {
  #root; #dir; #signedOut; #unused; #open; #draw; #digits; #log; #restart; #now; #try = null;

  /** `signedOut()`: no account works here now. `unused()`: none was here since the start either. */
  constructor({ root, dir, signedOut, unused, open, draw, digits, log, restart, now = Date.now }) {
    this.#root = root; this.#dir = dir; this.#signedOut = signedOut; this.#unused = unused; this.#open = open;
    this.#draw = draw; this.#digits = digits; this.#log = log; this.#restart = restart;
    this.#now = now;
    setInterval(() => this.sweep(), 5_000).unref();
  }

  /** What became of the attempt `id`, which begins with the first question about it. `first`: Nora
   * says that she never had an account, so where none is here either any phone may be linked. */
  async ask(id, { first = false } = {}) {
    const known = this.peek(id);
    if (known) {
      if (this.#try?.id === id) this.#try.asked = this.#now();
      return known;
    }
    const at = this.#now();
    // A phone took the code of the one before: that session is made and opened now, and stays.
    if (!this.#signedOut() || this.#try?.state === 'joining') return { state: 'working', code: null, at };
    const number = numberOf(this.#dir, this.#digits);
    // Without it nobody could tell whether another account was linked, unless there never was one.
    if (!number && !(first && this.#neverLinked())) return { state: 'no_number', code: null, at };
    this.stop();
    // Written down before anything begins, so that no restart makes a second one of it.
    keep(this.#root, { ...record(this.#root), id, at, state: 'begun' });
    const attempt = { id, number, name: `linked-${at}`, state: 'starting', code: null, at,
      asked: at, socket: null, taken: false, tries: 0 };
    this.#try = attempt;
    this.#clear();
    mkdirSync(path.join(this.#root, attempt.name), { mode: 0o700 });
    this.#log('linking again: begun');
    await this.#connect(attempt);
    return this.peek(id);
  }

  /** How the attempt `id` stands, without keeping it going; null where there was none. */
  peek(id) {
    if (this.#try?.id === id) {
      const { state, code, at } = this.#try;
      return { state, code, at };
    }
    const was = record(this.#root);
    return was.id === id ? { state: toldLater(this.#root, was), code: null, at: was.at } : null;
  }

  /** Ends an attempt that nobody asks about any more. One a phone has taken goes on by itself; only
   * where WhatsApp never closes it is it hung up on, and its session opened as after any other. */
  sweep() {
    const { state, asked, socket, joined, saved } = this.#try ?? {};
    if (state === 'joining' && socket && this.#now() - joined > JOINING_MS) {
      const attempt = this.#try;
      attempt.socket = null;
      this.#hang(socket);
      void this.#install(attempt, saved);
    }
    if (['starting', 'showing'].includes(state) && this.#now() - asked > UNWATCHED_MS) {
      this.#end(this.#try, 'closed');
    }
  }

  stop() {
    if (this.#try) this.#end(this.#try, 'closed');
  }

  /** Whether no session was ever here, by this process, the disk and what is written down. */
  #neverLinked() {
    return this.#unused() && !existsSync(path.join(this.#dir, 'creds.json')) && !record(this.#root).current;
  }

  async #connect(attempt) {
    let made;
    try {
      made = await this.#open(path.join(this.#root, attempt.name));
    } catch {
      return this.#end(attempt, 'failed');
    }
    const { socket, saved } = made;
    if (this.#try !== attempt || attempt.state === 'closed') return this.#hang(socket);
    Object.assign(attempt, { socket, saved });
    socket.ev.on('creds.update', (creds) => {
      if (attempt.socket !== socket || !creds?.me?.id || attempt.taken) return;
      // The library says whose phone it was before it answers it, and only that answer completes
      // the link. Hung up now, the account of another number is never linked. A first one has no
      // number to match, unless one was linked at the host meanwhile.
      const whose = this.#digits(creds.me.id) || null;
      attempt.number ??= numberOf(this.#dir, this.#digits) ?? whose;
      if (!whose || whose !== attempt.number) {
        this.#log('linking again: another account, refused');
        return this.#end(attempt, 'other_number');
      }
      Object.assign(attempt, { taken: true, state: 'joining', code: null, joined: this.#now() });
      this.#note(attempt, 'taken');
    });
    socket.ev.on('connection.update', ({ connection, qr }) => {
      if (attempt.socket !== socket) return;
      if (qr && !attempt.taken) Object.assign(attempt, { state: 'showing', code: this.#draw(qr) });
      if (connection === 'close') void this.#closed(attempt, saved);
    });
  }

  async #closed(attempt, saved) {
    attempt.socket = null;
    // The phone took the code: WhatsApp closes once, and the session is opened anew. The bridge
    // itself does that, so that nothing said meanwhile is taken without being kept.
    if (attempt.taken) return this.#install(attempt, saved);
    // The codes ran out while somebody still looks at them, or the network went.
    attempt.code = null;
    attempt.tries += 1;
    if (attempt.tries >= TRIES) return this.#end(attempt, 'failed');
    this.#clear(attempt.name);
    await this.#connect(attempt);
  }

  async #install(attempt, saved) {
    const to = path.join(this.#root, attempt.name);
    try {
      await saved();
      for (const name of readdirSync(this.#dir)) {
        if (name.startsWith('lid-mapping-') && !existsSync(path.join(to, name))) {
          copyFileSync(path.join(this.#dir, name), path.join(to, name));
        }
      }
      if (numberOf(to, this.#digits) !== attempt.number) throw new Error('not whole');
      keep(this.#root, { ...record(this.#root), next: attempt.name, id: attempt.id, state: 'joining' });
    } catch {
      return this.#end(attempt, 'failed');
    }
    this.#log('linking again: linked, starting anew with the new session');
    setTimeout(this.#restart, RESTART_MS);
  }

  #end(attempt, state) {
    const socket = attempt.socket;
    Object.assign(attempt, { state, code: null, socket: null });
    if (socket) this.#hang(socket);
    rmSync(path.join(this.#root, attempt.name), { recursive: true, force: true });
    this.#note(attempt, state);
  }

  #note({ id }, state) {
    try {
      const was = record(this.#root);
      if (was.id === id) keep(this.#root, { ...was, state });
    } catch {
      this.#log('linking again: how it stands could not be written down', 'WARNING');
    }
  }

  #hang(socket) {
    try { socket.end(undefined); } catch { /* closed already */ }
  }

  /** Removes what earlier attempts left; `again` is emptied and made anew. */
  #clear(again = null) {
    const { current, next } = record(this.#root);
    for (const name of readdirSync(this.#root)) {
      if (MADE.test(name) && ![current, next].includes(name) && name !== this.#try?.name) {
        rmSync(path.join(this.#root, name), { recursive: true, force: true });
      }
    }
    if (again) {
      rmSync(path.join(this.#root, again), { recursive: true, force: true });
      mkdirSync(path.join(this.#root, again), { mode: 0o700 });
    }
  }
}
