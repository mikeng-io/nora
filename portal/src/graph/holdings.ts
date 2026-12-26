// Reads what Nora holds a part at a time, and keeps it for as long as the person stays: a row whose address was opened
// before anything else, then the newest rows, which are drawn as they come, and the matters that Threads lists, then the
// rest of the last months, words where one looks, and older months once a hand goes there.
import { CancelledError, queryOptions, skipToken, type QueryClient } from "@tanstack/react-query";
import { SignedOut, Refused, Unavailable, type ThreadItem } from "../api/client";
import { holding, holdings, holdingWords, LINES, LINES_IN_ALL, type Holding, type Holdings, type HoldingsAsked, type HoldingWhole } from "../api/holdings";
import { q } from "../api/queries";
import { nowMs } from "../now";
import { store, type Store } from "../shell/store";
import { unitsOf } from "../threads/data";
import { group } from "../threads/group";
import { DAY, type Graph, type Knot } from "./model";
import { weaver, type Found } from "./weave";

/** How many days are read at once, in how many slices side by side, and how far back it goes at most. Two months are nearly nine tenths of the picture's length, and Nora
    has to look at every row of a day, whatever is drawn of it: so the third is read only for whoever goes there. */
export const WINDOW = 60, SLICES = 4, FARTHEST = 6 * WINDOW;
/** How near to the end of what was read a hand may come before the next part is asked for, in days. */
const AHEAD = 30;
/** Rows of a small page, few enough that it never runs out of room for their lines: the first of the newest days, since somebody waits for it. Rows of any other, many since each
    question costs Nora the same time again whatever it asks for: one that ran out of room is asked for again as a small one. And rows whose words are asked for together. */
const SOON = 125, PAGE = 1_000, BATCH = 50;
/** How many questions are out at once, whatever they are for, since each takes Nora longer the more of them there are; and how many of them for words while somebody waits for those. */
export const OUT = 4;
const AT_ONCE = 2;
/** How long words wait for others to be asked with them, and how long it rests after a read that failed, at first and at most, in ms. */
const GATHER = 20, REST = 5_000, LONGEST = 60_000;
/** How long after one reading of all that is loaded the next may begin, in ms: so many times as long as that one took, but at least and at most this. */
const SHARE = 20, APART = 60_000, FAR_APART = 600_000;
/** How long it rests before a page of the first read is asked for again, each time, in ms: after the last of them it is left out. */
const AGAIN = [500, 1_500];
/** How long the picture waits at most for a row whose address was opened and what that rests on, in ms. */
const FIRST = 1_500;
/** How long the first rows wait at most for the list of matters, which says who has a strip, in ms. */
const GRACE = 300;
/** What another try may answer. That nobody is signed in, or that it may not be read, it will say again; and what was broken off was not wanted any more. */
const passing = (error: unknown) => !(error instanceof SignedOut) && !(error instanceof Refused) && !(error instanceof CancelledError);

export type Held = {
  graph: Store<Graph>;
  /** Goes up whenever words came; and how many reads cannot be made just now. */
  came: Store<number>; trouble: Store<number>;
  /** Whether it is going further back just now. */
  back: Store<boolean>;
  /** Asks for the words of some rows: at once when somebody waits for them, else when there is time. */
  say: (knots: Iterable<Knot>, now?: boolean) => void;
  /** Hears which matters go on, as Threads lists them: `null` when that cannot be read, and nothing while it is still asked for. */
  name: (matters?: readonly ThreadItem[] | null) => void;
  /** Has everything step back but the rows that are meant, or nothing. While none of them is there it goes further back by itself. */
  only: (is: ((row: Holding) => boolean) | null) => void;
  /** Reads all of Nora's own sentences, for whoever is about to search in them. */
  hers: () => void;
  /** A hand is on its way to a day, and what is around it is read before it gets there. */
  earlier: (day: number) => void;
  /** One row as it is now, with its thread, in the picture or beyond it; null when it is not there. */
  one: (id: string) => Promise<Knot | null>;
  /** Reads what a row leads down to beyond the picture, so many steps deep. */
  follow: (k: Knot, deep: number) => Promise<void>;
  /** Reads all that is loaded again, so that it is true again: at once, or a while after the last time. */
  renew: () => Promise<void>;
};
/** How many rows came of a picture that is not there yet. */
export const coming = store(0);
/** What can be asked before the picture stands, for a row whose address was opened. It is given as a function, which the cache neither compares nor copies. */
export const openingQuery = queryOptions<() => Held>({ queryKey: ["graph", "opening"], queryFn: skipToken });
type Stretch = { since: string; until?: string } | { open: true };
/** An answer that lacks something and says so. */
class Part extends Unavailable {}
const all = (got: Holdings | null) => !got || got.complete;
/** Whether a row was sent with as many lines as one may have, so that it may have more. */
export const cutOf = (row: Holding) => row.lines.length >= LINES;
/** What an answer says it lacks is either some lines of such rows, or it cannot be told what. */
const cuts = (got: Holdings) => got.items.some(cutOf);
/** Whether an answer ran out of lines, so that fewer rows at a time get them all. What it lacks for any other reason no smaller page has. */
const ranOut = (got: Holdings | null) => !!got && !got.complete && got.items.reduce((n, row) => n + row.lines.length, 0) >= LINES_IN_ALL;
/** A row as it was answered, and whether it may lack some of its lines. */
const foundIn = (got: Holdings, row: Holding, unit: string): Found => ({ row, unit, part: !all(got) && (!cuts(got) || cutOf(row)) });
/** Waits until the page is not hidden. */
const seen = () => new Promise<void>((go) => {
  const look = () => { if (!document.hidden) (document.removeEventListener("visibilitychange", look), go()); };
  document.addEventListener("visibilitychange", look);
  look();
});

/** Lets so many be out at once. The others wait in the order they came, but for those that somebody waits for. */
function gate(most: number) {
  const waits: (() => void)[] = [];
  let out = 0;
  const next = () => { if (out < most && waits.length) (out++, waits.shift()!()); };
  return async <T>(call: () => Promise<T>, soon: boolean): Promise<T> => {
    await new Promise<void>((go) => { if (soon) waits.unshift(go); else waits.push(go); next(); });
    try { return await call(); } finally { out--; next(); }
  };
}

/** Whether somebody looks at the place. */
const open = (client: QueryClient) => !!client.getQueryCache().find({ queryKey: ["graph"], exact: true })?.isActive();
/** Breaks off what is still asked for a place that was left. Whoever comes back has it asked from there on. */
export const breakOff = (client: QueryClient) => void client.cancelQueries({ queryKey: ["graph"] });

async function begin(client: QueryClient, me: string, row?: string): Promise<Held> {
  coming.set(0);
  const zero = nowMs(), iso = (day: number) => new Date(zero + day * DAY).toISOString();
  let units: string[] = [];

  const came = store(0), trouble = store(0);
  /** Nobody is asked for what nobody looks at, nor for what was let go of. */
  const looked = () => (client.getQueryData<Held>(["graph"]) ?? client.getQueryData(openingQuery.queryKey)?.()) === held && open(client);
  const through = gate(OUT);
  /** Whether the shape was read whole the last time, and how many answers lack something just now. */
  let whole = true, lacks = 0;
  function tell() {
    const now = whole && !lacks;
    if (graph.get().whole !== now) graph.set({ ...graph.get(), whole: now });
  }
  /** Says that something cannot be read, or only in part, until that is taken back. */
  function says(part: boolean) {
    const by = (n: number) => { if (part) (lacks += n, tell()); else trouble.set(trouble.get() + n); };
    by(1);
    return () => by(-1);
  }
  /** One question. One of the `first` months that fails is asked again a few times; any other after a while, for as long as somebody looks. What is `soon` waited for goes before the rest. */
  async function ask<T>(what: unknown, call: (signal: AbortSignal, again: boolean) => Promise<{ payload: T | null }>, { first = false, soon = false } = {}): Promise<T | null> {
    let better: (() => void) | undefined;
    try {
      for (let rest = REST, tried = 0, again = false; ; rest = Math.min(LONGEST, rest * 2), again = true) {
        // Nobody is asked for a place that was left meanwhile.
        if (first && !open(client)) throw new CancelledError();
        try {
          // The tries for the first months are counted here, not by the cache too.
          return (await client.fetchQuery({ queryKey: ["graph", what], queryFn: ({ signal }) => through(async () => { signal.throwIfAborted(); return call(signal, again); }, soon), staleTime: 0, gcTime: 0, ...(first && { retry: false }) })).payload;
        } catch (error) {
          if (first && passing(error) && tried < AGAIN.length) {
            await new Promise((go) => setTimeout(go, AGAIN[tried++]));
            continue;
          }
          if (first || !passing(error) || !looked()) throw error;
          better?.();
          better = says(error instanceof Part);
          await new Promise((go) => setTimeout(go, rest));
          await seen();
          if (!looked()) throw error;
        }
      }
    } finally {
      better?.();
    }
  }
  /** One that failed is asked again as a small page: a large one may have taken Nora too long. */
  const page = (asked: HoldingsAsked, first: boolean) => ask(asked, (signal, again) => holdings(again ? { ...asked, limit: Math.min(asked.limit, SOON) } : asked, signal), { first });
  /** Every row of some stretches, and whether that is all. A few pages are read side by side, whichever unit they are of. The stretches come in groups: once
      all of those before it are there, what comes of one is handed on page by page, and then that it is `done`. */
  async function rows(groups: Stretch[][], first = false, come?: (found: Found[], n: number, whole: boolean, done: boolean) => Promise<void>): Promise<{ found: Found[]; whole: boolean }> {
    // The units in turn, so the first pages out are of each of them.
    const parts = groups.flatMap((stretches, n) => stretches.flatMap((stretch) => units.map((unit) => ({ unit, stretch, n, found: [] as Found[], given: 0, done: false })))), left = [...parts];
    let whole = true, answered = false, why: unknown, next = 0, handed = Promise.resolve();
    const lost: string[] = [];
    const of = (n: number) => parts.filter((p) => p.n === n);
    /** Before anything answered it is not known whether there is a picture at all. */
    const hand = () => {
      for (; come && answered && next < groups.length; next++) {
        const n = next, done = of(n).every((p) => p.done), fresh = of(n).flatMap((p) => p.found.slice(p.given, (p.given = p.found.length)));
        if (fresh.length || done) handed = handed.then(() => come(fresh, n, whole, done));
        if (!done) return;
      }
    };
    async function some() {
      for (let one; (one = left.shift());) {
        try {
          for (let cursor: string | null = null; ;) {
            const read = (limit: number) => page({ unit: one.unit, ...one.stretch, cursor, limit }, first), soon = come && !one.n && !cursor;
            let got: Holdings | null = await read(soon ? SOON : PAGE);
            if (!soon && ranOut(got)) got = await read(SOON);
            answered = true;
            for (const row of got?.items ?? []) one.found.push(foundIn(got!, row, one.unit));
            if (!all(got) && !cuts(got!)) whole = false;
            if (first) coming.set(coming.get() + (got?.items.length ?? 0));
            if (!(cursor = got?.next_cursor ?? null)) break;
            hand();
          }
        } catch (error) {
          // The first picture is drawn of what did come, and says that something is missing. Where nothing comes at all there is none.
          if (!first || !passing(error) || (!answered && lost.push(one.unit) >= OUT && new Set(lost).size === units.length)) throw error;
          whole = false;
          why = error;
        }
        one.done = true;
        hand();
      }
    }
    // Once one cannot be read, nobody waits for the rest.
    await Promise.all(Array.from({ length: OUT }, () => some().catch((error: unknown) => { left.length = 0; throw error; })));
    if (!answered && why) throw why;
    await handed;
    return { found: parts.flatMap((p) => p.found), whole };
  }
  /** The days from one to another in slices that follow each other without a gap. The newest has no end. */
  const slices = (from: number, to: number): Stretch[] => Array.from({ length: SLICES }, (_, i) => {
    const day = (n: number) => iso(from + ((to - from) * n) / SLICES);
    return { since: day(i), ...((i < SLICES - 1 || to < 0) && { until: day(i + 1) }) };
  });

  const { graph, every, stale, enter, weave, name: named, only, drop: take } = weaver(zero, me);
  const drop = async (ids?: string[]) => { await take(ids); onward(); };

  /** Those that a whole answer did not have, so they are not there, or not any more. */
  const gone = new Set<string>();
  /** The last round of reading that found something changed or taken back in each room. What was asked for before that may come with words that are not so any more. */
  const turned = new Map<string | undefined, number>();
  let round = 0;
  const late = (row: Holding, asked: number) => row.kind === "item" && (turned.get(row.room?.id) ?? 0) > asked;
  /** Reads rows by name, with their words. What an answer in part does not have is asked for again. */
  async function words(unit: string, ids: string[], soon = true) {
    for (let left = ids; left.length;) {
      const names = left, began = round;
      const got = await ask([unit, names, began], async (signal) => {
        const read = await holdingWords(unit, names, signal);
        if (!all(read.payload) && !read.payload!.items.length) throw new Part(read.when);
        return read;
      }, { soon });
      const part = !all(got), there = new Set<string>();
      left = [];
      for (const row of got?.items ?? []) {
        there.add(row.id);
        if (late(row, began)) left.push(row.id); else enter(foundIn(got!, row, unit), true);
      }
      const lost = names.filter((id) => !there.has(id));
      came.set(came.get() + 1);
      if (part) { left.push(...lost); await drop(); continue; }
      lost.forEach((id) => gone.add(id));
      await drop(lost);
    }
  }
  /* Words that somebody waits for go before those that are only good to have. */
  const wanted = new Set<Knot>(), later = new Set<Knot>(), asked = new Set<Knot>();
  /** Those that are to be read again though they are being read: they may have been answered before that, and wait for others that were not. */
  const twice = new Set<Knot>();
  let out = 0, gathers = false;
  function say(knots: Iterable<Knot>, now = true, again = false) {
    for (const k of knots) {
      if (again && asked.has(k)) twice.add(k);
      if ((k.read && !again) || asked.has(k) || wanted.has(k)) continue;
      if (now) later.delete(k);
      (now ? wanted : later).add(k);
    }
    if (gathers || !wanted.size && !later.size) return;
    gathers = true;
    setTimeout(() => { gathers = false; send(); }, GATHER);
  }
  function send() {
    while (looked() && out < (wanted.size ? AT_ONCE : 1)) {
      const soon = wanted.size > 0;
      const batch: Knot[] = [];
      for (const k of [...wanted, ...later]) if (batch.length < BATCH && k.unit === (batch[0] ?? k).unit) batch.push(k);
      if (!batch.length) return;
      for (const k of batch) (wanted.delete(k), later.delete(k), asked.add(k));
      out++;
      void words(batch[0]!.unit, batch.map((k) => k.row.id), soon).catch(() => {
        // Given up because nobody looks, so whoever comes back still wants them: those that had words before are not asked for again by themselves.
        if (!looked()) batch.forEach((k) => wanted.add(k));
      }).finally(() => { batch.forEach((k) => asked.delete(k)); out--; say(batch.filter((k) => twice.delete(k)), true, true); send(); });
    }
  }
  /** Whether somebody searches in her own sentences: then those of every month that comes are read too. */
  let searched = false;
  const quietly = () => { if (searched) say(graph.get().knots.filter((k) => k.row.kind === "claim" || k.row.kind === "intention").reverse(), false); };

  /** Goes on once it is known which matters go on, or that nobody can say. */
  let known = Promise.resolve(), knows = () => {}, asks = false;
  let matters: readonly ThreadItem[] | null = null;
  let anchors = Promise.resolve();
  /** The matters and their next steps are in the picture however old they are. They are few, and read by name. */
  async function anchor() {
    if (!matters || !units.length) return;
    const there = (id: string) => graph.get().of(id)?.layer !== undefined, away = new Map<string, string[]>();
    for (const m of matters) for (const id of [m.anchor, ...m.next.map((s) => s.id)]) if (!there(id) && !gone.has(id)) away.set(m.unit, [...(away.get(m.unit) ?? []), id]);
    for (const [unit, ids] of away) {
      const lack = ids.filter((id) => !graph.get().of(id));
      while (lack.length) await words(unit, lack.splice(0, BATCH));
      const found = ids.flatMap((id): Found[] => { const k = graph.get().of(id); return k ? [{ row: k.row, unit, part: true }] : []; });
      if (found.length) await weave(found);
    }
  }

  let reach = 0, rests = 0;
  const reading = store(false);
  /** The last months in their slices, the newest first, and how many of them are in the picture. */
  const months = slices(-WINDOW, 0).reverse().map((slice): Stretch[] => [slice]);
  let woven = 0;
  const filled = () => woven > SLICES;
  /** Whatever is still open, however old. Threads says which matters are, so all of it is only read where that is not to be had. */
  const alive = (): Stretch[][] => (matters ? [] : [[{ open: true }]]);
  /** Reads what is not in the picture yet of the last months, and shows each part once it and all that is newer came. A place that was left is read on from there. */
  async function fill() {
    const began = performance.now(), done = woven;
    reading.set(true);
    try {
      const more = await rows(months.slice(done), true, async (found, n, all, ends) => {
        whole &&= all;
        if (!graph.get().knots.length) await Promise.race([known, new Promise((go) => setTimeout(go, GRACE))]);
        await weave(found, { ...(ends && { since: (-WINDOW * (done + n + 1)) / SLICES }) }, done + n + 1);
        tell();
        if (ends) woven = done + n + 1;
      });
      whole &&= more.whole;
      // By now it is known whether the matters can be told.
      await known;
      const [open, ...older] = await Promise.all([
        rows(alive(), true).catch((error: unknown) => { if (!passing(error)) throw error; return { found: [], whole: false }; }),
        // Whether there is anything to go back to. Where that cannot be asked there may be.
        ...units.map((unit) => page({ unit, since: iso(-FARTHEST), until: iso(-WINDOW), cursor: null, limit: 1 }, true).then(
          (got) => !!got?.items.length || !all(got),
          (error: unknown) => { if (!passing(error)) throw error; return true; },
        )),
      ] as const);
      whole &&= open.whole;
      if (open.found.length) await weave(open.found);
      woven = SLICES + 1;
      graph.set({ ...graph.get(), since: older.some(Boolean) ? -WINDOW : -FARTHEST, whole: whole && !lacks });
      // What took long is not read all over again by the first notice after it.
      [last, apart] = [began, Math.min(FAR_APART, (performance.now() - began) * SHARE)];
    } catch (error) {
      // What came stays. The rest is missing, and what is refused now is refused in a moment too.
      if (woven && passing(error) || error instanceof Refused) { whole = false; tell(); [last, apart] = [performance.now(), APART]; }
      throw error;
    } finally {
      reading.set(false);
    }
    quietly();
    // A hand may have gone further back meanwhile, or there is nothing yet to look at.
    back().catch(() => {});
  }
  /** Whether there is anything to look at, beside what steps back. */
  const shows = () => graph.get().knots.some((k) => !k.faint);
  async function back() {
    const { since } = graph.get();
    // While there is nothing yet to look at it goes on by itself.
    if (!filled() || reading.get() || performance.now() < rests || since <= -FARTHEST || (reach > since + AHEAD && shows())) return;
    reading.set(true);
    try {
      const more = await rows([slices(since - WINDOW, since)]);
      whole &&= more.whole;
      await weave(more.found, { since: since - WINDOW }, true);
      tell();
      if (!whole && !next) soon(pause);
      quietly();
    } catch (error) {
      // What is refused now is refused in a moment too, however many notices come.
      if (error instanceof Refused || error instanceof SignedOut) rests = performance.now() + APART;
      throw error;
    } finally {
      reading.set(false);
    }
    await back();
  }
  /** With nothing to look at there is no hand that could go further back. */
  function onward() { if (!shows()) back().catch(() => {}); }

  /** Reads the shape again as far as it is loaded. What that does not have any more, and what changed, is read by name. */
  async function shape() {
    const { since } = graph.get(), were = every(), now = await rows([[...slices(since, 0), ...alive().flat()]]);
    // More may have been loaded meanwhile, which this says nothing about.
    whole = now.whole && (whole || graph.get().since === since);
    const there = new Set(now.found.map((f) => f.row.id));
    // What was changed or taken back says only in which room, so all that was said there may read otherwise now.
    const before = round;
    for (const { row } of now.found) if ((row.form === "edit" || row.form === "removal") && !graph.get().of(row.id)) turned.set(row.room?.id, before + 1);
    round++;
    gone.clear();
    await weave(now.found);
    tell();
    say([...were.filter((k) => !there.has(k.row.id)), ...every().filter(({ row }) => row.text && late(row, before)), ...stale], true, true);
    quietly();
  }
  let last = -Infinity, going: Promise<void> | undefined, also = false, next = 0, apart = APART, pause = APART;
  /** Reads again after a while, if somebody looks then. Whoever comes back later has it read anyway. */
  function soon(wait: number) {
    clearTimeout(next);
    next = window.setTimeout(() => { next = 0; if (looked() && !document.hidden) renew().catch(() => {}); }, wait);
  }
  /** One reading at a time. Whoever asks while one goes on, or soon after it, shares the next. */
  function renew(): Promise<void> {
    onward();
    // What was broken off as the place was left is begun again for whoever is back.
    if (going) { also = true; return going.catch((error: unknown) => { if (error instanceof CancelledError && looked()) return renew(); throw error; }); }
    const wait = last + apart - performance.now();
    if (wait > 0) { soon(wait); return Promise.resolve(); }
    last = performance.now();
    going = (filled() ? Promise.resolve() : fill()).then(shape).then(() => {
      // What takes long is read less often, and a part that never comes less and less.
      apart = Math.min(FAR_APART, Math.max(APART, (performance.now() - last) * SHARE));
      pause = whole ? apart : Math.max(apart, pause * 2);
      if (also || !whole) soon(Math.max(0, last + (also ? apart : pause) - performance.now()));
    }, (error: unknown) => { if (!(error instanceof Refused)) last = -Infinity; throw error; }).finally(() => { going = undefined; also = false; });
    return going;
  }

  const held: Held = {
    graph, came, trouble, back: reading, say,
    name(now) {
      if (now === undefined) { if (!asks && !matters) (asks = true, known = new Promise((go) => { knows = go; })); return; }
      [matters, asks] = [now, false];
      named(now);
      knows();
      anchors = anchors.then(anchor).catch(() => {});
    },
    only(is) { void only(is).then(onward); },
    hers() { searched = true; quietly(); },
    earlier(day) { reach = Math.min(reach, day); back().catch(() => {}); },
    async one(id) {
      let began: number, got: HoldingWhole | null;
      do { began = round; got = await ask([id, began], (signal) => holding(id, signal), { soon: true }); } while (got && late(got, began));
      if (!got) { gone.add(id); await drop([id]); return null; }
      const { thread, unit, ...row } = got, k = enter({ row, unit, part: cutOf(row) }, true);
      if (k) k.thread = thread;
      came.set(came.get() + 1);
      await drop();
      return k;
    },
    async follow(k, deep) {
      for (let at = [k]; deep > 0 && at.length; deep--) {
        const away = [...new Set(at.flatMap((o) => o.row.lines.map((l) => l.to)).filter((id) => !graph.get().of(id) && !gone.has(id)))];
        while (away.length) await words(k.unit, away.splice(0, BATCH));
        at = at.flatMap((o) => o.before.map((l) => l.from));
      }
    },
    renew,
  };
  client.setQueryData(openingQuery.queryKey, () => () => held);
  /** A row whose address was opened goes before all else, since questions about the months would keep it waiting. */
  const early = row && Promise.race([
    held.one(row).then((k) => k && held.follow(k, 1)).catch(() => {}),
    new Promise((go) => setTimeout(go, FIRST)),
  ]);
  units = unitsOf((await client.fetchQuery(q.rooms)).payload?.items ?? []).map((u) => u.id);
  // The group that is shown everywhere else is asked for first.
  const shown = group.get();
  if (shown && units.includes(shown)) units = [shown, ...units.filter((u) => u !== shown)];
  anchors = anchors.then(anchor).catch(() => {});
  await early;
  // The first rows that come open the place, and the rest of the months join them there. Whoever asks for a reading meanwhile has it after that.
  const opens = new Promise<void>((go) => { const off = graph.subscribe(() => { if (graph.get().knots.length) (off(), go()); }); });
  going = fill().then(() => {
    if (also || !whole) soon(Math.max(0, also ? last + apart - performance.now() : pause));
  }).finally(() => { going = undefined; also = false; });
  await Promise.race([going, opens]);
  going?.catch(() => {});
  return held;
}

/** What was read stays in the memory of the page and nowhere else, and goes when somebody else signs in. Reading again makes it true again, unless it was let go because less may be seen now. */
export const graphQuery = (me: string, row?: string) => queryOptions({
  queryKey: ["graph"],
  queryFn: async ({ client }): Promise<Held> => {
    const held = client.getQueryData<Held>(["graph"]);
    await held?.renew();
    return held ?? begin(client, me, row);
  },
  staleTime: 0, gcTime: Infinity, structuralSharing: false, retry: false,
  // No notice tells of what was only said or counted.
  refetchInterval: FAR_APART,
});
