// The graph as the numbers its drawing takes: a line for every edge, a mark for every row.
import { personRgb, type Rgb } from "../map/gl";
import { hue } from "../shell/people";
import { INK, lineSize, MOST_PEOPLE, SHAPE, WAY, type Cloth, type Strip } from "./loom";
import { NORA, STRIP, sureOf, type Graph, type Knot, type Link } from "./model";

const WIDE: Record<Link["as"], number> = { cites: 0.7, draws_on: 0.9, rests_on: 1.2, serves: 1.2, closed_by: 1.6 };
const SHOWN: Record<Link["as"], number> = { cites: 0.38, draws_on: 0.26, rests_on: 0.42, serves: 0.4, closed_by: 0.55 };
const SURE = { low: 0.2, medium: 0.6, high: 1 } as const;
const sureness = (k: Knot) => SURE[sureOf(k.row)];
const open = (k: Knot) => k.row.state === "open";
/** How much of a row, and of a line whose two ends step back, is left while something else is looked at. */
const FAINT = 0.13, THIN = 0.12;
const clear = (k: Knot) => (k.faint ? FAINT : 1);
type People = Graph["people"];

/** The colour of a row: people keep their own, Nora has hers, what she holds is indigo and what will happen is copper. */
function inkOf(people: People, { row: { kind, state, by } }: Knot): number {
  if (state === "open") return INK.copper;
  if (kind !== "item") return kind === "aggregate" ? INK.thread : INK.indigo;
  const place = by === null ? MOST_PEOPLE : people.get(by)?.place ?? MOST_PEOPLE;
  return by === NORA ? INK.petal : place < MOST_PEOPLE ? INK.person + place : INK.thread;
}

/** One that is lit: where its ends are led to on the page and how far, how strong, how much of it is drawn, and how it still swings. */
export type Lit = { ends: [number, number, number, number]; led: number; strength: number; drawn: number; pluck: number; wide: number };

export function lineOf(people: People, { from, to, as }: Link, lit?: Lit): number[] {
  const over = as === "closed_by";
  const wide = lit?.wide ?? WIDE[as], shown = lit?.strength ?? (as === "cites" && to.row.form === "count" ? 0.16 : SHOWN[as]) * (from.faint && to.faint ? THIN : 1);
  return [
    from.t, from.y, from.z, over ? from.t : to.t, to.t, to.y, to.z, wide,
    inkOf(people, from), over ? INK.indigo : inkOf(people, to), over ? WAY.arch : WAY.rise, to.row.kind === "claim" ? 1 - sureness(to) : 0,
    ...(lit?.ends ?? [0, 0, 0, 0]), lit?.led ?? 0, shown, lit?.drawn ?? 1, lit?.pluck ?? 0,
  ];
}

/** What she means to do reaches to when it is due, or as far as it came before it was let go; what ended it draws its own line. */
export function reachOf(people: People, k: Knot, strength = 0.5, wide = 1.6): number[] | null {
  if (k.row.kind !== "intention" || k.end === null || k.after.some((l) => l.as === "closed_by")) return null;
  // One that was done comes down, though what ended it is not there to be shown.
  const landed = k.row.ending === "achieved", ink = inkOf(people, k);
  return [k.t, k.y, k.z, k.t, k.end, open(k) || landed ? 0.03 : k.y - 0.1, k.z, wide, ink, ink, open(k) || landed ? WAY.arch : WAY.loose, 0, 0, 0, 0, 0, 0, strength, 1, 0];
}

const SIZE = { item: 2.3, aggregate: 2, claim: 3.1, intention: 3.5 } as const;
export function markOf(people: People, k: Knot, grow = 1, [x, y, led, strength]: [number, number, number, number] = [0, 0, 0, 1]): number[] {
  const { kind, form, lines } = k.row;
  const shape = kind === "item" ? SHAPE.stitch : kind === "aggregate" ? SHAPE.bead : kind === "claim" ? SHAPE.knot : SHAPE.button;
  const small = form === "reaction" ? 0.6 : form === "exchange" ? 0.8 : lines.some((l) => l.type === "serves") ? 0.72 : 1;
  return [k.t, k.y, k.z, k.t, shape, open(k) ? INK.indigo : inkOf(people, k), SIZE[kind] * small * grow, sureness(k), open(k) ? 1e6 : k.end ?? -1e6, x, y, led, strength];
}

/** Numbers that are put down one row after another, in as much room as they turn out to need. */
function sheet() {
  let room = new Float32Array(1 << 12), size = 0;
  return {
    get size() { return size; },
    put(row: number[] | null) {
      if (!row) return;
      if (size + row.length > room.length) { const more = new Float32Array(room.length * 2); more.set(room); room = more; }
      room.set(row, size);
      size += row.length;
    },
    all: () => room.subarray(0, size),
  };
}

/** A line is drawn with whichever of its ends came last, or with the first layer when either is in that; not at all while one of them is not in the picture. */
const layerOf = ({ from: { layer: a }, to: { layer: b } }: Link) => (a === undefined || b === undefined ? -1 : a && b && Math.max(a, b));

/** Makes a layer from its rows, one at a time. */
export function sewing(people: People, layer: number) {
  const high = sheet(), low = sheet(), marks = sheet();
  const line = (l: Link) => { if (layerOf(l) === layer) (l.as === "cites" ? low : high).put(lineOf(people, l)); };
  return {
    add(k: Knot) {
      k.before.forEach(line);
      for (const l of k.after) if (l.to.layer !== layer) line(l);
      if (!open(k)) (high.put(reachOf(people, k, 0.5 * clear(k))), marks.put(markOf(people, k, 1, [0, 0, 0, clear(k)])));
    },
    done(): Cloth {
      const lines = new Float32Array(high.size + low.size);
      lines.set(high.all());
      lines.set(low.all(), high.size);
      return { lines, high: high.size / lineSize, marks: marks.all().slice() };
    },
  };
}
/** What is still in the air, which moves by itself: how far each reaches, and where it comes down on the day it is due. */
export function airOf(people: People, going: Knot[]): Cloth {
  const lines = sheet(), marks = sheet();
  for (const k of going) {
    if (!open(k)) continue;
    lines.put(reachOf(people, k, 0.62 * clear(k), 3.4));
    marks.put(markOf(people, k, 1, [0, 0, 0, clear(k)]));
    if (k.end !== null) marks.put([k.end, 0.03, k.z, k.t, SHAPE.bead, INK.copper, 2.6, 1, -1e6, 0, 0, 0, clear(k)]);
  }
  return { lines: lines.all().slice(), high: lines.size / lineSize, marks: marks.all().slice() };
}

/** The page's own colours as the drawing needs them. */
export function palette(el: HTMLElement, g: Graph | null, dark: boolean) {
  // A colour on its way to another would be read as the one it comes from.
  el.style.transitionProperty = "none";
  const of = (name: string): Rgb => {
    el.style.color = `var(${name})`;
    const [r, green, b] = getComputedStyle(el).color.match(/[\d.]+/g)!.map(Number);
    el.style.color = "";
    return [r! / 255, green! / 255, b! / 255];
  };
  const inks = [of("--p8"), of("--indigo"), of("--copper"), of("--petal"), of("--canvas"), of(dark ? "--canvas" : "--ink")];
  for (const id of g?.people.keys() ?? []) inks.push(personRgb(hue(id), dark));
  return { inks, cloth: of("--p1"), rule: of("--p7"), night: dark };
}
export type Paint = ReturnType<typeof palette>;

/** The strips the stitches are on: each from the first day that is woven to the moment shown, and bare after it. */
export function strips(g: Graph, { cloth, rule }: Paint, far: number, moment: number): Strip[] {
  return g.lanes.flatMap(({ z }) => [
    { from: far, to: Math.max(far, moment), near: z - 0.05, far: z + STRIP + 0.05, ink: cloth, strength: 0.9 },
    { from: moment, to: g.last + 2, near: z + STRIP / 2 - 0.012, far: z + STRIP / 2 + 0.012, ink: rule, strength: 0.7 },
  ]);
}
