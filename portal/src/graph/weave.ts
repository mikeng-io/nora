// Turns the rows that were read into the graph that is drawn, and adds to it as more are read. It
// works in pieces, so the picture goes on moving meanwhile, and shows what it did all at once.
import type { Holding } from "../api/proposed";
import { nowMs } from "../now";
import { store } from "../shell/store";
import { airOf, sewing } from "./cloth";
import type { Cloth } from "./loom";
import { DAY, endOf, goesOn, knotOf, lanesOf, type Graph, type Knot, type Link, type Who } from "./model";

export type Found = { row: Holding; unit: string };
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

/** A graph that counts its days from `zero`, with nothing in it yet. The first rows that come settle whose strips there are. */
export function weaver(zero: number, me: string) {
  let lanes = lanesOf([], me);
  const people = new Map<string, Who>(), all = new Map<string, Knot>(), going = new Set<Knot>();
  /** Who waits for a row that was named and not read yet. */
  const waits = new Map<string, Set<Knot>>();
  /** What the first layer holds: what is open, what was when it was first read, and what came since. */
  const lively = new Set<Knot>();
  const graph = store<Graph>({
    zero, present: 0, lanes, people, knots: [], layers: [], air: airOf(people, []), going: [], first: 0, since: 0, last: 0, whole: true, of: (id) => all.get(id),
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

  /** Takes in a row, or what became of one that is there: that keeps its place, and the words it had when they were not asked for. */
  function enter({ row, unit }: Found, read = false): Knot | null {
    let k = all.get(row.id) ?? null;
    if (k) [k.row, k.end, k.unit] = [read || !k.read ? row : { ...row, text: k.row.text }, endOf(row, zero), unit];
    else if ((k = knotOf(row, unit, zero, lanes))) all.set(row.id, k);
    else return null;
    k.read ||= read;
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
    return k;
  }

  function show(knots: Knot[], layers: Cloth[], more: Partial<Graph> = {}) {
    // Small, so it is made again whenever anything changed.
    const sews = sewing(people, 0), goes = [...going].filter((k) => k.layer !== undefined).sort((a, b) => a.t - b.t);
    lively.forEach(sews.add);
    const present = (nowMs() - zero) / DAY;
    graph.set({
      ...graph.get(), ...more, lanes, present, knots, layers: [sews.done(), ...layers], air: airOf(people, goes), going: goes,
      first: (knots.find((k) => k.layer) ?? knots[0])?.t ?? 0, last: goes.reduce((most, k) => Math.max(most, k.end ?? 0), present),
    });
  }

  return {
    graph, enter,
    /** Puts rows in the picture. What is part of an older stretch gets a layer of its own; what is new goes with what changes. */
    async weave(found: readonly Found[], more: Partial<Graph> = {}, older = false) {
      if (!graph.get().knots.length) lanes = lanesOf(found.map((f) => f.row), me);
      const came: Knot[] = [], layer = older ? Math.max(1, graph.get().layers.length) : 0;
      await each(found, (f) => {
        const k = enter(f);
        if (!k || k.layer !== undefined) return;
        k.layer = k.row.state === "open" ? 0 : layer;
        if (!k.layer) lively.add(k);
        came.push(k);
      });
      const sews = sewing(people, layer);
      if (layer) await each(came, (k) => { if (k.layer) sews.add(k); });
      const { knots, layers } = graph.get(), byTime = (a: Knot, b: Knot) => a.t - b.t;
      show(came.length ? came.sort(byTime).concat(knots).sort(byTime) : knots, [...layers.slice(1), ...(layer ? [sews.done()] : [])], more);
    },
    /** Takes away rows that may not be seen any more, with every line to them. */
    async drop(ids: readonly string[]) {
      const lost = new Set<Knot>(), torn = new Set<number>(), again = new Map<number, Cloth>();
      for (const id of ids) {
        const k = all.get(id);
        if (!k) continue;
        for (const l of [...k.before, ...k.after]) {
          const other = l.from === k ? l.to : l.from;
          other.before = other.before.filter((o) => o !== l);
          other.after = other.after.filter((o) => o !== l);
          other.row = { ...other.row, lines: other.row.lines.filter((o) => o.to !== id) };
          torn.add(other.layer ?? 0);
        }
        torn.add(k.layer ?? 0);
        lost.add(k);
        lively.delete(k);
        going.delete(k);
        all.delete(id);
      }
      if (!lost.size) return;
      torn.delete(0);
      const kept = graph.get().knots.filter((k) => !lost.has(k));
      for (const n of torn) {
        const sews = sewing(people, n);
        await each(kept, (k) => { if (k.layer === n) sews.add(k); });
        again.set(n, sews.done());
      }
      const { knots, layers } = graph.get();
      show(knots.filter((k) => !lost.has(k)), layers.slice(1).map((c, i) => again.get(i + 1) ?? c));
    },
  };
}
