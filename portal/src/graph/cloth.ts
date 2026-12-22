// The graph as the numbers its drawing takes: a line for every edge, a mark for every row.
import { personRgb, type Rgb } from "../map/gl";
import { hue } from "../shell/people";
import { INK, lineSize, MOST_PEOPLE, SHAPE, WAY, type Cloth, type Strip } from "./loom";
import { NORA, STRIP, sureOf, type Dated, type Graph, type Knot, type Link } from "./model";

const WIDE: Record<Link["as"], number> = { cites: 0.7, answers: 0.7, draws_on: 0.9, rests_on: 1.2, serves: 1.2, closed_by: 1.6, about: 0.6 };
const SHOWN: Record<Link["as"], number> = { cites: 0.38, answers: 0.45, draws_on: 0.26, rests_on: 0.42, serves: 0.4, closed_by: 0.55, about: 0.3 };
const SURE = { low: 0.2, medium: 0.6, high: 1 } as const;
const sureness = (k: Knot) => SURE[sureOf(k.row)];
const lands = (k: Knot): k is Knot & { end: number } => k.row.state === "open" && k.end !== null;

/** The colour of a row: people keep their own, Nora has hers, what she holds is indigo and what will happen is copper. */
export function inkOf(g: Graph, k: Knot): number {
  if (k.row.state === "open") return INK.copper;
  if (k.row.kind === "item") {
    const id = k.row.by?.id, lane = g.lanes.findIndex((l) => l.by && l.by.id === id);
    return id === NORA ? INK.petal : lane >= 0 && lane < MOST_PEOPLE ? INK.person + lane : INK.thread;
  }
  return k.row.kind === "aggregate" ? INK.thread : INK.indigo;
}

/** One that is lit: where its ends are led to on the page and how far, how strong, how much of it is drawn, and how it still swings. */
export type Lit = { ends: [number, number, number, number]; led: number; strength: number; drawn: number; pluck: number; wide: number };

export function lineOf(g: Graph, { from, to, as }: Link, lit?: Lit): number[] {
  const over = as === "closed_by";
  const wide = lit?.wide ?? WIDE[as], shown = lit?.strength ?? (as === "cites" && to.row.form === "count" ? 0.16 : SHOWN[as]);
  // Somebody without a time is only ever read, and their end of a line is wherever that is.
  const t = to.t ?? 0, began = from.t ?? t;
  return [
    began, from.y, from.z, over ? began : t, t, to.y, to.z, wide,
    inkOf(g, from), over ? INK.indigo : inkOf(g, to), over ? WAY.arch : as === "answers" ? WAY.reply : WAY.rise, to.row.kind === "claim" ? 1 - sureness(to) : 0,
    ...(lit?.ends ?? [0, 0, 0, 0]), lit?.led ?? 0, shown, lit?.drawn ?? 1, lit?.pluck ?? 0,
  ];
}

/** What she means to do reaches to when it is due, or as far as it came before it was let go; what ended it draws its own line. */
export function reachOf(g: Graph, k: Knot, strength = 0.5, wide = 1.6): number[] | null {
  if (k.row.kind !== "intention" || k.t === null || k.end === null || k.after.some((l) => l.as === "closed_by")) return null;
  const open = lands(k);
  return [k.t, k.y, k.z, k.t, k.end, open ? 0.03 : k.y - 0.1, k.z, wide, inkOf(g, k), inkOf(g, k), open ? WAY.arch : WAY.loose, 0, 0, 0, 0, 0, 0, strength, 1, 0];
}

const SIZE = { entity: 4, item: 2.3, aggregate: 2, claim: 3.1, intention: 3.5 } as const;
export function markOf(g: Graph, k: Knot, grow = 1, [x, y, led, strength]: [number, number, number, number] = [0, 0, 0, 1]): number[] {
  const { kind, form } = k.row;
  const shape = kind === "item" ? SHAPE.stitch : kind === "aggregate" ? SHAPE.bead : kind === "claim" ? SHAPE.knot : SHAPE.button;
  const small = form === "reaction" ? 0.6 : form === "exchange" ? 0.8 : k.before.some((l) => l.as === "serves") ? 0.72 : 1;
  return [k.t ?? 0, k.y, k.z, k.t ?? -1e6, shape, k.row.state === "open" ? INK.indigo : inkOf(g, k), SIZE[kind] * small * grow, sureness(k), k.row.state === "open" ? 1e6 : k.end ?? -1e6, x, y, led, strength];
}
/** Where an open matter comes down, on the day it is due. */
const dropOf = (k: Dated & { end: number }): number[] => [k.end, 0.03, k.z, k.t, SHAPE.bead, INK.copper, 2.6, 1, -1e6, 0, 0, 0, 1];

export function clothOf(g: Graph): Cloth {
  const high: number[] = [], low: number[] = [], marks: number[] = [], openLines: number[] = [], openMarks: number[] = [];
  for (const l of g.links) (l.as === "cites" || l.as === "answers" ? low : high).push(...lineOf(g, l));
  for (const k of g.knots) {
    (lands(k) ? openLines : high).push(...(reachOf(g, k, undefined, lands(k) ? 2.3 : undefined) ?? []));
    (k.row.state === "open" ? openMarks : marks).push(...markOf(g, k));
    if (lands(k)) openMarks.push(...dropOf(k));
  }
  const lines = new Float32Array(high.length + low.length);
  lines.set(high);
  lines.set(low, high.length);
  return {
    lines, high: high.length / lineSize, marks: new Float32Array(marks),
    openLines: new Float32Array(openLines), openMarks: new Float32Array(openMarks),
  };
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
  for (const l of g?.lanes ?? []) inks.push(l.by && l.by.id !== NORA ? personRgb(hue(l.by.id), dark) : of("--p8"));
  return { inks, cloth: of("--p1"), rule: of("--p7"), night: dark };
}
export type Paint = ReturnType<typeof palette>;

/** The strips the stitches are on: each as far as the moment shown, and bare after it. */
export function strips(g: Graph, { cloth, rule }: Paint, moment: number): Strip[] {
  const edge = Math.min(0, moment);
  return g.lanes.flatMap(({ z }) => [
    { from: g.first - 1, to: edge, near: z - 0.05, far: z + STRIP + 0.05, ink: cloth, strength: 0.9 },
    { from: edge, to: Math.max(g.last, 0) + 2, near: z + STRIP / 2 - 0.012, far: z + STRIP / 2 + 0.012, ink: rule, strength: 0.7 },
  ]);
}
