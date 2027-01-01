// Turns the rows that were read into the graph that is drawn, and adds to it as more are read. It
// works in pieces, so the picture goes on moving meanwhile, and shows what it did all at once.
import type { ThreadItem } from "../api/client";
import type { Holding } from "../api/holdings";
import { nowMs } from "../now";
import { store } from "../shell/store";
import { airOf, sewing } from "./cloth";
import { DAY, endOf, goesOn, knotOf, lanesOf, speaks, type Graph, type Knot, type Link, type Who } from "./model";

/** A row as it was answered. An answer in part may lack some of its lines. */
export type Found = { row: Holding; unit: string; part?: boolean };
/** The longest a piece of work may hold up the page, in ms. */
const PIECE = 5;

async function each<T>(all: readonly T[], work: (one: T) => void) {
  let from = performance.now();
  for (let i = 0; i < all.length; i++) {
    work(all[i]!);
    if (i % 32 < 31 || performance.now() - from < PIECE) continue;
    await new Promise((go) => setTimeout(go));
    from = performance.now();
  }
}

/** What a row says beside its words. */
const saysOf = (r: Holding) => [r.form, r.by, r.state, r.reasoning, r.confidence, r.due_at, r.ended_at, r.ending, r.room?.id, ...r.people.map((p) => p.id), ...r.lines.map((l) => l.type + l.to).sort()].join();

/** What a row is given only together with its words. */
const wordsIn = ({ words, text, title, summary, attribute, value, of, emoji, replies, reactions, attached, before }: Holding) => ({ words, text, title, summary, attribute, value, of, emoji, replies, reactions, attached, before });

/** A graph that counts its days from `zero`, with nothing in it yet. The first rows that come settle whose strips there are. */
export function weaver(zero: number, me: string) {
  let lanes = lanesOf([], me);
  const people = new Map<string, Who>(), all = new Map<string, Knot>(), going = new Set<Knot>();
  /** Who waits for a row that was named and not read yet. */
  const waits = new Map<string, Set<Knot>>();
  /** What the first layer holds: what is open, what was when it was first read, and what came since. */
  const lively = new Set<Knot>();
  /** The matters as Threads lists them, once it did. */
  let listed: readonly ThreadItem[] | null = null;
  /** What alone is looked at, if anything is. */
  let only: ((row: Holding) => boolean) | null = null;
  /** Rows that changed since their words were read, and the layers that do not show what their rows say now. */
  const stale = new Set<Knot>(), torn = new Set<number>();
  const graph = store<Graph>({
    zero, present: 0, lanes, people, knots: [], layers: [], air: airOf(people, []), going: [], matters: null, first: 0, since: 0, last: 0, whole: true, of: (id) => all.get(id),
  });

  /** Ties a row to those it names that are there, and has it wait for the others. */
  function tie(k: Knot) {
    for (const { type, to } of k.row.lines) {
      const other = all.get(to), over = type === "closed_by";
      if (!other) { waits.set(to, (waits.get(to) ?? new Set()).add(k)); continue; }
      if ((over ? k.after : k.before).some((l) => l.as === type && (over ? l.to : l.from) === other)) continue;
      const link: Link = over ? { from: k, to: other, as: type } : { from: other, to: k, as: type };
      link.from.after.push(link);
      link.to.before.push(link);
    }
  }

  /** Where a row stands. */
  const placed = (row: Holding, unit: string) => { const k = knotOf(row, unit, zero, lanes); return k && { y: k.y, z: k.z }; };
  /** A row is drawn in its own layer, and its lines there or in those of the rows at their other ends. */
  const tear = (k: Knot) => { for (const o of [k, ...k.before.map((l) => l.from), ...k.after.map((l) => l.to)]) torn.add(o.layer ?? 0); };
  const across = (l: Link, k: Knot) => (l.from === k ? l.to : l.from);
  function cut(l: Link) {
    for (const o of [l.from, l.to]) [o.before, o.after] = [o.before.filter((b) => b !== l), o.after.filter((a) => a !== l)];
  }

  /** Takes in a row, or what became of one that is there: that keeps its place, and the words it had when they were not asked for. */
  function enter({ row, unit, part }: Found, read = false): Knot | null {
    let k = all.get(row.id) ?? null, changed = false;
    if (k) {
      const was = k.row;
      const has = (of: Holding, type: string, to: string) => of.lines.some((l) => l.type === type && l.to === to);
      if (part) row = { ...row, lines: [...row.lines, ...was.lines.filter((l) => !has(row, l.type, l.to))] };
      [k.row, k.end, k.unit] = [read || !k.read ? row : { ...row, ...wordsIn(was) }, endOf(row, zero), unit];
      if (read) stale.delete(k);
      if ((changed = saysOf(was) !== saysOf(row))) {
        if (k.read && !read) stale.add(k);
        tear(k);
        // Only its own: a line from another row is for that row to say.
        for (const l of [...k.before, ...k.after]) if ((l.as === "closed_by") === (l.from === k) && !has(row, l.as, across(l, k).row.id)) cut(l);
      }
    } else if ((k = knotOf(row, unit, zero, lanes))) all.set(row.id, k);
    else return null;
    k.read ||= read;
    k.faint = !!only && !only(row);
    for (const p of row.people) if (!people.has(p.id)) people.set(p.id, { ...p, place: people.size });
    if (goesOn(row)) going.add(k); else going.delete(k);
    tie(k);
    for (const w of waits.get(row.id) ?? []) {
      tie(w);
      // As the row names them, whichever came first, so what is told of it is the same each time.
      const place = (l: Link) => w.row.lines.findIndex((o) => o.to === l.from.row.id);
      w.before.sort((a, b) => place(a) - place(b));
    }
    waits.delete(row.id);
    if (changed) tear(k);
    return k;
  }

  /** Tells each row that is a matter so, and gives those in the picture in the order of the list. */
  function mattersIn(): Knot[] | null {
    if (!listed) return null;
    const now = new Set<Knot>();
    for (const m of listed) { const k = all.get(m.anchor); if (k) (k.matter = m, k.thread = m.id, now.add(k)); }
    for (const k of named) if (!now.has(k)) delete k.matter;
    named = now;
    return [...now].filter((k) => k.layer !== undefined);
  }
  let named = new Set<Knot>();

  /** Puts down what is held now, and draws anew the stretches that changed. */
  async function show(knots: Knot[], more: Partial<Graph> = {}) {
    const layers = graph.get().layers.slice();
    // One that changes again meanwhile comes up again.
    for (const n of torn) {
      torn.delete(n);
      if (!n) continue;
      const sews = sewing(people, n);
      await each(knots, (k) => { if (k.layer === n && all.get(k.row.id) === k) sews.add(k); });
      layers[n] = sews.done();
    }
    // Small, so it is made again whenever anything changed.
    const sews = sewing(people, 0), goes = [...going].filter((k) => k.layer !== undefined).sort((a, b) => a.t - b.t);
    lively.forEach(sews.add);
    layers[0] = sews.done();
    const present = (nowMs() - zero) / DAY;
    graph.set({
      ...graph.get(), ...more, matters: mattersIn(), lanes, present, knots, layers, air: airOf(people, goes), going: goes,
      first: (knots.find((k) => k.layer) ?? knots[0])?.t ?? 0, last: goes.reduce((most, k) => Math.max(most, k.end ?? 0), present),
    });
  }
  /** One at a time, or one would bring back what another took away. */
  let turn = Promise.resolve();
  const inTurn = (work: () => Promise<void>) => (turn = turn.then(work, work));

  return {
    graph, enter, stale,
    /** Every row that was read, in the picture or beyond it. */
    every: () => [...all.values()],
    /** Has everything step back but what is meant, or nothing: then every stretch is drawn anew. */
    only: (is: typeof only) => inTurn(async () => {
      if (is === only) return;
      only = is;
      for (const k of all.values()) k.faint = !!is && !is(k.row);
      graph.get().layers.forEach((_, n) => torn.add(n));
      if (graph.get().knots.length) await show(graph.get().knots);
    }),
    /** Hears which matters go on, or null when nobody can say. */
    name(matters: readonly ThreadItem[] | null) {
      listed = matters;
      if (graph.get().knots.length) graph.set({ ...graph.get(), matters: mattersIn() });
    },
    /** Puts rows in the picture. What is part of an older stretch gets a layer of its own, or joins that of its stretch by its number; what is new goes with what changes. */
    weave: (found: readonly Found[], more: Partial<Graph> = {}, older: boolean | number = false) => inTurn(async () => {
      if (!graph.get().knots.length) {
        lanes = lanesOf(found.map((f) => f.row), me, listed ?? []);
        // One that was read before there was a picture finds its place in it now.
        for (const k of all.values()) if (k.layer === undefined) Object.assign(k, placed(k.row, k.unit));
      }
      const came: Knot[] = [], layer = typeof older === "number" ? older : older ? Math.max(1, graph.get().layers.length) : 0;
      await each(found, (f) => {
        const k = enter(f);
        if (!k || k.layer !== undefined || !speaks(k.row)) return;
        k.layer = k.row.state === "open" ? 0 : layer;
        if (!k.layer) lively.add(k);
        came.push(k);
      });
      torn.add(layer);
      const { knots } = graph.get(), byTime = (a: Knot, b: Knot) => a.t - b.t;
      await show(came.length ? came.sort(byTime).concat(knots).sort(byTime) : knots, more);
    }),
    /** Takes away rows that are not there any more, with every line to them, and shows whatever else changed. */
    async drop(ids: readonly string[] = []) {
      const lost = new Set<Knot>();
      for (const id of ids) {
        const k = all.get(id);
        if (!k) continue;
        tear(k);
        for (const l of [...k.before, ...k.after]) {
          const other = across(l, k);
          cut(l);
          other.row = { ...other.row, lines: other.row.lines.filter((o) => o.to !== id) };
        }
        lost.add(k);
        for (const some of [lively, going, stale]) some.delete(k);
        all.delete(id);
      }
      if (lost.size || torn.size) await inTurn(() => show(graph.get().knots.filter((k) => !lost.has(k))));
    },
  };
}
