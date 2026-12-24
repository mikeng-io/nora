// Reads what Nora holds a part at a time, and keeps it for as long as the person stays: a row that
// was asked for by its address at once, the shape of the last months from the newest days back with
// whatever is still open, words where one looks, and older months once a hand goes there.
import { queryOptions, skipToken, type QueryClient } from "@tanstack/react-query";
import { SignedOut, Refused, Unavailable } from "../api/client";
import { holding, holdings, holdingWords, LINES, type Holding, type Holdings, type HoldingsAsked, type HoldingWhole } from "../api/holdings";
import { q } from "../api/queries";
import { nowMs } from "../now";
import { store, type Store } from "../shell/store";
import { unitsOf } from "../threads/data";
import { DAY, type Graph, type Knot } from "./model";
import { weaver, type Found } from "./weave";

/** How many days are read at once, in how many slices side by side, and how far back it goes at most. */
export const WINDOW = 90, SLICES = 6, FARTHEST = 4 * WINDOW;
/** How near to the end of what was read a hand may come before the next part is asked for, in days. */
const AHEAD = 30;
/** Rows of a page, few enough that no page runs out of room for their lines or out of time; and rows whose words are asked for together. */
const PAGE = 125, BATCH = 50;
/** How many pages are out at once, as many as one unit is read in, and how many questions for words while somebody waits for them. */
const SIDE = SLICES + 1, AT_ONCE = 2;
/** How long words wait for others to be asked with them, and how long it rests after a read that failed, at first and at most, in ms. */
const GATHER = 20, REST = 5_000, LONGEST = 60_000;
/** How long after one reading of all that is loaded the next may begin, in ms: so many times as long as that one took, but at least and at most this. */
const SHARE = 20, APART = 60_000, FAR_APART = 600_000;
/** How long it rests before a page of the first read is asked for again, each time, in ms: after the last of them it is left out. */
const AGAIN = [500, 1_500];
/** What another try may answer. That nobody is signed in, or that it may not be read, it will say again. */
const passing = (error: unknown) => !(error instanceof SignedOut) && !(error instanceof Refused);

export type Held = {
  graph: Store<Graph>;
  /** Goes up whenever words came; and how many reads cannot be made just now. */
  came: Store<number>; trouble: Store<number>;
  /** Whether it is going further back just now. */
  back: Store<boolean>;
  /** Asks for the words of some rows: at once when somebody waits for them, else when there is time. */
  say: (knots: Iterable<Knot>, now?: boolean) => void;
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
/** A row as it was answered, and whether it may lack some of its lines. */
const foundIn = (got: Holdings, row: Holding, unit: string): Found => ({ row, unit, part: !all(got) && (!cuts(got) || cutOf(row)) });
/** Waits until the page is not hidden. */
const seen = () => new Promise<void>((go) => {
  const look = () => { if (!document.hidden) (document.removeEventListener("visibilitychange", look), go()); };
  document.addEventListener("visibilitychange", look);
  look();
});

async function begin(client: QueryClient, me: string): Promise<Held> {
  coming.set(0);
  const zero = nowMs(), iso = (day: number) => new Date(zero + day * DAY).toISOString();
  const { graph, every, stale, enter, weave, drop: take } = weaver(zero, me);
  let units: string[] = [];

  const came = store(0), trouble = store(0);
  /** Whether there is a picture, which may still grow. */
  let stands = false;
  /** Nobody is asked for what nobody looks at, nor for what was let go of. */
  const looked = () => (client.getQueryData<Held>(["graph"]) ?? client.getQueryData(openingQuery.queryKey)?.()) === held && !!client.getQueryCache().find({ queryKey: ["graph"] })?.isActive();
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
  /** One question. One of the first read that fails is asked again a few times; any other after a while, for as long as somebody looks. */
  async function ask<T>(what: unknown, call: () => Promise<{ payload: T | null }>, first = false): Promise<T | null> {
    let better: (() => void) | undefined;
    try {
      for (let rest = REST, tried = 0; ; rest = Math.min(LONGEST, rest * 2)) {
        try {
          // The tries of the first read are counted here, not by the cache too.
          return (await client.fetchQuery({ queryKey: ["graph", what], queryFn: call, staleTime: 0, gcTime: 0, ...(first && { retry: false }) })).payload;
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
  const page = (asked: HoldingsAsked, first = false) => ask(asked, () => holdings(asked), first);
  /** Reads every row of some stretches, oldest first in each. A few pages are read side by side, whichever unit they are of. */
  function reading(stretches: Stretch[], first = false) {
    // The units in turn, so the first pages out are of each of them.
    const parts = stretches.map((stretch) => units.map((unit) => ({ unit, stretch, found: [] as Found[], over: false }))), left = parts.flat();
    const at = {
      whole: true, moved: () => {},
      /** How many of the stretches, from the first on, are read. */
      get done() { const n = parts.findIndex((p) => p.some((o) => !o.over)); return n < 0 ? parts.length : n; },
      found: (from: number, to: number) => parts.slice(from, to).flatMap((p) => p.flatMap((o) => o.found)),
    };
    let answered = false, why: unknown;
    const lost: string[] = [];
    async function some() {
      for (let one; (one = left.shift());) {
        try {
          for (let cursor: string | null = null; ;) {
            const got: Holdings | null = await page({ unit: one.unit, ...one.stretch, cursor, limit: PAGE }, first);
            answered = true;
            for (const row of got?.items ?? []) one.found.push(foundIn(got!, row, one.unit));
            if (!all(got) && !cuts(got!)) at.whole = false;
            if (!stands) coming.set(coming.get() + (got?.items.length ?? 0));
            if (!(cursor = got?.next_cursor ?? null)) break;
          }
        } catch (error) {
          // The first picture is drawn of what did come, and says that something is missing. Where nothing comes at all there is none.
          if (!first || !passing(error) || (!answered && lost.push(one.unit) >= SIDE && new Set(lost).size === units.length)) throw error;
          at.whole = false;
          why = error;
        }
        one.found.reverse();
        one.over = true;
        at.moved();
      }
    }
    // Once one cannot be read, nobody waits for the rest.
    const end = Promise.all(Array.from({ length: SIDE }, () => some().catch((error: unknown) => { left.length = 0; throw error; })))
      .then(() => { if (!answered && why) throw why; });
    return { at, end };
  }
  async function rows(stretches: Stretch[]): Promise<{ found: Found[]; whole: boolean }> {
    const { at, end } = reading(stretches);
    await end;
    return { found: at.found(0, stretches.length), whole: at.whole };
  }
  /** The days from one to another in slices that follow each other without a gap. The newest has no end. */
  const slices = (from: number, to: number): Stretch[] => Array.from({ length: SLICES }, (_, i) => {
    const day = (n: number) => iso(from + ((to - from) * n) / SLICES);
    return { since: day(i), ...((i < SLICES - 1 || to < 0) && { until: day(i + 1) }) };
  });
  const drop = async (ids?: string[]) => { await take(ids); onward(); };

  /** The first read. The picture stands with the newest days that have anything and what is open, and grows back from there: every row keeps its place. `stood` is called then. */
  async function fill(stood: () => void) {
    const { at, end } = reading([{ open: true }, ...slices(-WINDOW, 0).reverse()], true), last = SLICES + 1;
    let over = false, why: unknown;
    end.catch((error: unknown) => { why = error; }).then(() => { over = true; at.moved(); });
    // Whether there is anything to go back to. Where that cannot be asked there may be.
    const older = await Promise.all(units.map((unit) => page({ unit, since: iso(-FARTHEST), until: iso(-WINDOW), cursor: null, limit: 1 }, true).then(
      (got) => !!got?.items.length || !all(got),
      (error: unknown) => { if (!passing(error)) throw error; return true; },
    )));
    for (let put = 0; put < last;) {
      // What came at the same time is drawn at once.
      await new Promise((go) => setTimeout(go));
      if (why) {
        if (!stands) throw why;
        at.whole = false;
        break;
      }
      const done = at.done, found = at.found(put, done);
      if (!over && (done < 2 || done === put || (!stands && !found.length))) {
        await new Promise<void>((go) => { at.moved = go; });
        continue;
      }
      put = done;
      whole = at.whole;
      const since = put < last ? (-WINDOW * (put - 1)) / SLICES : older.some(Boolean) ? -WINDOW : -FARTHEST;
      await weave(found, { since, whole: whole && !lacks }, true);
      quietly();
      if (!stands) { stands = true; stood(); }
    }
    whole = at.whole;
    tell();
  }

  /** Those that a whole answer did not have, so they are not there, or not any more. */
  const gone = new Set<string>();
  /** The last round of reading that found something changed or taken back in each room. What was asked for before that may come with words that are not so any more. */
  const turned = new Map<string | undefined, number>();
  let round = 0;
  const late = (row: Holding, asked: number) => row.kind === "item" && (turned.get(row.room?.id) ?? 0) > asked;
  /** Reads rows by name, with their words. What an answer in part does not have is asked for again. */
  async function words(unit: string, ids: string[]) {
    for (let left = ids; left.length;) {
      const names = left, began = round;
      const got = await ask([unit, names, began], async () => {
        const read = await holdingWords(unit, names);
        if (!all(read.payload) && !read.payload!.items.length) throw new Part(read.when);
        return read;
      });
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
      const batch: Knot[] = [];
      for (const k of [...wanted, ...later]) if (batch.length < BATCH && k.unit === (batch[0] ?? k).unit) batch.push(k);
      if (!batch.length) return;
      for (const k of batch) (wanted.delete(k), later.delete(k), asked.add(k));
      out++;
      void words(batch[0]!.unit, batch.map((k) => k.row.id)).catch(() => {
        // Given up because nobody looks, so whoever comes back still wants them: those that had words before are not asked for again by themselves.
        if (!looked()) batch.forEach((k) => wanted.add(k));
      }).finally(() => { batch.forEach((k) => asked.delete(k)); out--; say(batch.filter((k) => twice.delete(k)), true, true); send(); });
    }
  }
  /** What she believes and means to do is little and matters most, so all of it is read once the picture stands. */
  const quietly = () => say(graph.get().knots.filter((k) => k.row.kind === "claim" || k.row.kind === "intention").reverse(), false);

  let reach = 0, rests = 0;
  /** The first months are read back to their end before any that are older. */
  const goesBack = store(true);
  async function back() {
    const { since, knots } = graph.get();
    // While there is nothing yet to look at it goes on by itself.
    if (goesBack.get() || performance.now() < rests || since <= -FARTHEST || (knots.length && reach > since + AHEAD)) return;
    goesBack.set(true);
    try {
      const more = await rows(slices(since - WINDOW, since));
      whole &&= more.whole;
      await weave(more.found, { since: since - WINDOW }, true);
      tell();
      if (!whole && !next) soon(pause);
      quietly();
    } catch (error) {
      // What is refused now is refused in a moment too, however many notices come.
      if (error instanceof Refused) rests = performance.now() + APART;
      throw error;
    } finally {
      goesBack.set(false);
    }
    await back();
  }
  /** With nothing to look at there is no hand that could go further back. */
  function onward() { if (stands && !graph.get().knots.length) back().catch(() => {}); }

  /** Reads the shape again as far as it is loaded. What that does not have any more, and what changed, is read by name. */
  async function shape() {
    const { since } = graph.get(), were = every(), now = await rows([...slices(since, 0), { open: true }]);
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
    if (going) { also = true; return going; }
    const wait = last + apart - performance.now();
    if (wait > 0) { soon(wait); return Promise.resolve(); }
    last = performance.now();
    going = shape().then(() => {
      // What takes long is read less often, and a part that never comes less and less.
      apart = Math.min(FAR_APART, Math.max(APART, (performance.now() - last) * SHARE));
      pause = whole ? apart : Math.max(apart, pause * 2);
      if (also || !whole) soon(Math.max(0, last + (also ? apart : pause) - performance.now()));
    }, (error: unknown) => { last = -Infinity; throw error; }).finally(() => { going = undefined; also = false; });
    return going;
  }

  const held: Held = {
    graph, came, trouble, back: goesBack, say,
    earlier(day) { reach = Math.min(reach, day); back().catch(() => {}); },
    async one(id) {
      let began: number, got: HoldingWhole | null;
      do { began = round; got = await ask([id, began], () => holding(id)); } while (got && late(got, began));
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
  units = unitsOf((await client.fetchQuery(q.rooms)).payload?.items ?? []).map((u) => u.id);
  await new Promise<void>((stood, failed) => {
    // Whoever asks for a reading while the first goes on shares the one after it.
    going = fill(stood).catch((error: unknown) => { if (stands) { whole = false; tell(); } failed(error); }).finally(() => {
      going = undefined;
      goesBack.set(false);
      if (!stands) return;
      if (also || !whole) soon(also ? 0 : pause);
      also = false;
      back().catch(() => {});
    });
  });
  return held;
}

/** What was read stays in the memory of the page and nowhere else, and goes when somebody else signs in. Reading again makes it true again, unless it was let go because less may be seen now. */
export const graphQuery = (me: string) => queryOptions({
  queryKey: ["graph"],
  queryFn: async ({ client }): Promise<Held> => {
    const held = client.getQueryData<Held>(["graph"]);
    await held?.renew();
    return held ?? begin(client, me);
  },
  staleTime: 0, gcTime: Infinity, structuralSharing: false, retry: false,
  // No notice tells of what was only said or counted.
  refetchInterval: FAR_APART,
});
