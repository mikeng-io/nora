// Reads what Nora holds a part at a time, and keeps it for as long as the person stays: first the
// shape of the last months and whatever is still open, then words where one looks, and older
// months once a hand goes there.
import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { proposed, type Holdings, type HoldingsAsked, type Read } from "../api/proposed";
import { proposal, q } from "../api/queries";
import { SignedOut } from "../api/client";
import { nowMs } from "../now";
import { store, type Store } from "../shell/store";
import { unitsOf } from "../threads/data";
import { DAY, type Graph, type Knot } from "./model";
import { weaver, type Found } from "./weave";

/** How many days are read at once, in how many slices side by side, and how far back it goes at most. */
export const WINDOW = 90, SLICES = 6, FARTHEST = 4 * WINDOW;
/** How near to the end of what was read a hand may come before the next part is asked for, and how far behind its own time a row may be written down, in days. */
const AHEAD = 30, LATE = 1 / 24;
/** Rows of a page, and rows whose words are asked for together. */
const PAGE = 1_000, BATCH = 50;
/** How many questions for words are out at once while somebody waits for them. */
const AT_ONCE = 2;
/** How long words wait for others to be asked with them, and how long it rests after a read that failed, at first and at most, in ms. */
const GATHER = 20, REST = 5_000, LONGEST = 60_000;

export type Held = {
  graph: Store<Graph>;
  /** Goes up whenever words came; and how many reads cannot be made just now. */
  came: Store<number>; trouble: Store<number>;
  /** Asks for the words of some rows: at once when somebody waits for them, else when there is time. */
  say: (knots: Iterable<Knot>, now?: boolean) => void;
  /** A hand is on its way to a day, and what is around it is read before it gets there. */
  earlier: (day: number) => void;
  /** One row with its thread, in the picture or beyond it; null when it is not there. */
  one: (id: string) => Promise<Knot | null>;
  /** Reads what a row leads down to beyond the picture, so many steps deep. */
  follow: (k: Knot, deep: number) => Promise<void>;
  /** Reads what is new since the last time, and what became of all that was open. */
  renew: () => Promise<void>;
};
type Stretch = { since: string; until?: string } | { open: true };

async function begin(client: QueryClient, me: string): Promise<Held> {
  const zero = nowMs(), iso = (day: number) => new Date(zero + day * DAY).toISOString();
  const units = unitsOf((await client.fetchQuery(q.rooms)).payload?.items ?? []).map((u) => u.id);
  let whole = true;

  const came = store(0), trouble = store(0);
  let held: Held | undefined;
  /** Nobody is asked for what nobody looks at, nor for what was let go of. */
  const looked = () => !!held && client.getQueryData(["graph"]) === held && !!client.getQueryCache().find({ queryKey: ["graph"] })?.isActive();
  /** One question. Once the picture stands, one that fails is asked again after a while, for as long as somebody looks. */
  async function ask<T>(what: unknown, call: () => Promise<Read<T>>): Promise<T | null> {
    let late = 0;
    try {
      for (let rest = REST; ; rest = Math.min(LONGEST, rest * 2)) {
        try {
          return (await client.fetchQuery({ queryKey: ["graph", what], queryFn: () => proposal(call()), staleTime: 0, gcTime: 0 })).payload;
        } catch (error) {
          if (error instanceof SignedOut || !looked()) throw error;
        }
        if (!late) trouble.set(trouble.get() + ++late);
        await new Promise((go) => setTimeout(go, rest));
      }
    } finally {
      if (late) trouble.set(trouble.get() - late);
    }
  }
  const page = (asked: HoldingsAsked) => ask(asked, () => proposed.holdings(asked));
  /** Every row of some stretches, oldest first in each. They are read side by side in every unit, each for as many pages as it takes. */
  async function rows(stretches: Stretch[]): Promise<Found[]> {
    const each = units.flatMap((unit) => stretches.map(async (stretch) => {
      const found: Found[] = [];
      for (let cursor: string | null = null; ;) {
        const got: Holdings | null = await page({ unit, ...stretch, cursor, limit: PAGE });
        for (const row of got?.items ?? []) found.push({ row, unit });
        whole &&= got?.complete !== false;
        if (!(cursor = got?.next_cursor ?? null)) return found.reverse();
      }
    }));
    return (await Promise.all(each)).flat();
  }
  /** The days from one to another in slices that follow each other without a gap. The newest has no end. */
  const slices = (from: number, to: number): Stretch[] => Array.from({ length: SLICES }, (_, i) => {
    const day = (n: number) => iso(from + ((to - from) * n) / SLICES);
    return { since: day(i), ...((i < SLICES - 1 || to < 0) && { until: day(i + 1) }) };
  });

  const [found, open, older] = await Promise.all([
    rows(slices(-WINDOW, 0)), rows([{ open: true }]),
    // Whether there is anything to go back to.
    Promise.all(units.map((unit) => page({ unit, since: iso(-FARTHEST), until: iso(-WINDOW), cursor: null, limit: 1 }))),
  ]);
  const { graph, enter, weave, drop } = weaver(zero, me);
  await weave([...found, ...open], { since: older.some((o) => o?.items.length) ? -WINDOW : -FARTHEST, whole }, true);

  /** Those that were in no answer are not there, or not any more. */
  const gone = new Set<string>();
  async function words(unit: string, ids: string[]) {
    const got = await ask([unit, ids], () => proposed.holdingWords(unit, ids));
    const there = new Set(got?.items.map((row) => enter({ row, unit }, true)?.row.id));
    const lost = ids.filter((id) => !there.has(id));
    lost.forEach((id) => gone.add(id));
    came.set(came.get() + 1);
    await drop(lost);
  }
  /* Words that somebody waits for go before those that are only good to have. */
  const wanted = new Set<Knot>(), later = new Set<Knot>(), asked = new Set<Knot>();
  let out = 0, gathers = false;
  function say(knots: Iterable<Knot>, now = true) {
    for (const k of knots) {
      if (k.read || asked.has(k) || wanted.has(k)) continue;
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
      void words(batch[0]!.unit, batch.map((k) => k.row.id)).catch(() => batch.forEach((k) => asked.delete(k))).finally(() => { out--; send(); });
    }
  }
  /** What she believes and means to do is little and matters most, so all of it is read once the picture stands. */
  const quietly = () => say(graph.get().knots.filter((k) => k.row.kind === "claim" || k.row.kind === "intention").reverse(), false);

  let reach = 0, reading = false;
  async function back() {
    const { since } = graph.get();
    if (reading || since <= -FARTHEST || reach > since + AHEAD) return;
    reading = true;
    try {
      await weave(await rows(slices(since - WINDOW, since)), { since: since - WINDOW, whole }, true);
    } finally {
      reading = false;
    }
    quietly();
    await back();
  }

  let until = zero;
  held = {
    graph, came, trouble, say,
    earlier(day) { reach = Math.min(reach, day); back().catch(() => {}); },
    async one(id) {
      const was = graph.get().of(id);
      if (was?.thread !== undefined) return was;
      const got = gone.has(id) ? null : await ask(id, () => proposed.holding(id));
      if (!got) { gone.add(id); await drop([id]); return null; }
      const { thread, ...row } = got, k = enter({ row, unit: was?.unit ?? units[0]! }, true);
      if (k) k.thread = thread;
      came.set(came.get() + 1);
      return k;
    },
    async follow(k, deep) {
      for (let at = [k]; deep > 0 && at.length; deep--) {
        const away = new Set(at.flatMap((o) => o.row.lines.map((l) => l.to)).filter((id) => !graph.get().of(id) && !gone.has(id)));
        if (away.size) await words(k.unit, [...away].slice(0, BATCH));
        at = at.flatMap((o) => o.before.map((l) => l.from));
      }
    },
    async renew() {
      const now = nowMs(), was = graph.get().going;
      const [fresh, goes] = await Promise.all([rows([{ since: iso((until - zero) / DAY - LATE) }]), rows([{ open: true }])]);
      const still = new Set(goes.map((f) => f.row.id));
      for (const unit of units) {
        const over = was.filter((k) => k.unit === unit && !still.has(k.row.id)).map((k) => k.row.id);
        while (over.length) await words(unit, over.splice(0, BATCH));
      }
      await weave([...fresh, ...goes], { whole });
      until = now;
      quietly();
    },
  };
  quietly();
  return held;
}

/** What was read stays in the memory of the page and nowhere else, and goes when somebody else signs in. Reading again adds to it, unless it was let go because less may be seen now. */
export const graphQuery = (me: string) => queryOptions({
  queryKey: ["graph"],
  queryFn: async ({ client }): Promise<Held> => {
    const held = client.getQueryData<Held>(["graph"]);
    await held?.renew();
    return held ?? begin(client, me);
  },
  staleTime: 0, gcTime: Infinity, structuralSharing: false, retry: false,
});
