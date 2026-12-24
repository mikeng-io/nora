// The rows as they are drawn: each with its place in time, and the lines between them turned so
// that every one runs from what came first to what came of it. Where a row stands follows from the
// row alone, so nothing moves when more of them come.
import type { ThreadItem } from "../api/client";
import type { Holding, HoldingLine } from "../api/holdings";
import { minuteOf } from "../time";
import type { Cloth } from "./loom";

export type Link = { from: Knot; to: Knot; as: HoldingLine["type"] };
export type Knot = {
  /** The row, and whether its words were read: until then that it has none only means that they were not sent. */
  row: Holding; read: boolean; unit: string;
  /** The moment its days count from, in ms. */
  zero: number;
  /** When it happened and when it ended, in days from the moment the graph counts from; the end of what is open is when it is due. */
  t: number; end: number | null;
  /** How high it stands, from what was said (0) to what she means to do (1), and how deep, one step to each lane. */
  y: number; z: number;
  before: Link[]; after: Link[];
  /** The address of its thread, once it was read alone, and the matter it is as Threads lists it: that names it before its own words are read. */
  thread?: string | null; matter?: ThreadItem;
  /** Whether it steps back because only what is about somebody, or was said in one room, is looked at. */
  faint?: boolean;
  /** The layer it is drawn in: the first is made again whenever anything changes. None while it is only read and not in the picture. */
  layer?: number;
};
/** A strip of the ground: what one person did, what Nora did, or, without anyone, everything else. */
export type Lane = { by: string | null; z: number };
/** Somebody a row names, and the place of their colour. */
export type Who = { id: string; name: string | null; place: number };
export type Graph = {
  /** The moment its days count from, in ms, and the day it was last read. */
  zero: number; present: number;
  lanes: Lane[];
  people: ReadonlyMap<string, Who>;
  /** Every row in the picture, by time; what it takes to draw those that came together; and what is still in the air. */
  knots: Knot[]; layers: Cloth[]; air: Cloth;
  /** What goes on, however old: what she means to do and the situations that are not over. */
  going: Knot[];
  /** The matters that Threads lists, in its order, as far as they are in the picture. Null while that list cannot be read. */
  matters: Knot[] | null;
  /** The first day that is woven, how far back was read, and the last day anything is due. */
  first: number; since: number; last: number;
  /** Whether everything that was asked for could be read. */
  whole: boolean;
  /** Any row that was read, in the picture or, where one led to it, beyond its far end. */
  of: (id: string) => Knot | undefined;
};

export const DAY = 86_400_000;
export const NORA = "nora";
/** Whether a row says anything to whoever reads it: a removal is only there so that what it took away goes. */
export const speaks = ({ form }: Holding) => form !== "removal";
/** Whose an item is: a person, or Nora. Nobody's when it came from outside, or when whoever it was can no longer be named. */
export const whose = ({ by }: Holding) => (by === "unnamed" ? null : by);
/** How many people at most have a strip of their own beside whoever looks. */
const STRIPS = 11;
/** The part of a lane its stitches take; the rest keeps it apart from the next. */
export const STRIP = 0.78;

const HEIGHT: Record<string, [number, number]> = { exchange: [0.07, 0.05], count: [0.15, 0.06] };
const BELIEF: [number, number] = [0.27, 0.1];
const AIM: [number, number] = [0.46, 0.06];

/** A steady number from 0 to 1 for a row, so what is drawn apart by chance is so every time. */
function chance(id: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 0x01000193);
  h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
  return ((h ^ (h >>> 13)) >>> 0) / 4294967296;
}

export const goesOn = ({ state, form }: Holding) => state === "open" || (form === "situation" && (state === "current" || state === "disputed"));
/** How sure she is of a belief. One that somebody questions is not counted on until she has weighed it. */
export const sureOf = ({ state, confidence }: Holding) => (state === "disputed" ? "low" : confidence ?? "high");

/** What has no end comes after everything that has one. */
const last = (end: number | null) => end ?? Number.MAX_VALUE;
export const sooner = (a: number | null, b: number | null) => last(a) - last(b);
/** When the next thing about a matter that goes on is due, if anything still is. */
export function dueOf(k: Knot, present: number): number | null {
  // What Threads says of it is there before its steps are.
  const said = k.matter ? [k.matter.next_delivery_at, ...k.matter.next.map((s) => s.next_delivery_at)].map((at) => dayOf(at, k.zero)).filter((at) => at !== null && at > present) as number[] : [];
  let next: number | null = said.length ? Math.min(...said) : null;
  for (const { row, end } of [k, ...k.after.map((l) => l.to)]) if (row.state === "open" && end !== null && end > present && sooner(end, next) < 0) next = end;
  return next;
}
/** The matters that go on, as Threads lists them. While that list is missing, soonest due first: what is no step of another, and no situation she already means to do something about. */
export const mattersOf = (g: Graph): Knot[] => g.matters ?? g.going
  .filter((k) => !k.before.some((l) => l.as === "serves" && goesOn(l.from.row)) && !k.after.some((l) => l.as === "rests_on" && k.row.kind === "claim" && l.to.row.state === "open"))
  .sort((a, b) => sooner(dueOf(a, g.present), dueOf(b, g.present)));

/**
 * Whose strips there are: whoever looks has the nearest and Nora the farthest, and between them are those who said most.
 * It is settled by the first rows that are read. Whoever comes up later shares the strip of everything else, before
 * Nora's, so no strip ever moves.
 */
export function lanesOf(rows: Holding[], me: string, matters: readonly ThreadItem[] = []): Lane[] {
  const often = new Map<string, number>();
  const count = (id: string, by = 1) => often.set(id, (often.get(id) ?? 0) + by);
  for (const r of rows) if (r.kind === "item" && whose(r)) count(whose(r)!);
  // With nothing that was said, those the rest is about.
  if (!often.size) for (const r of rows) for (const p of r.people) count(p.id);
  // Whoever is in a matter that goes on has a strip too, after those who spoke lately: they are not strangers for having been quiet today.
  for (const m of matters) for (const p of m.people) count(p.id, 1e-3);
  const others = [...often.keys()].filter((id) => id !== me && id !== NORA).sort((a, b) => often.get(b)! - often.get(a)! || (a < b ? -1 : 1)).slice(0, STRIPS);
  return [me, ...others, null, NORA].map((by, z) => ({ by, z }));
}

/** A time in the days of a graph; none when it is missing or cannot be read. */
const dayOf = (iso: string | null, zero: number): number | null => {
  const at = iso ? (Date.parse(iso) - zero) / DAY : NaN;
  return Number.isFinite(at) ? at : null;
};
export const endOf = (row: Holding, zero: number) => dayOf(row.ended_at ?? row.due_at, zero);
/** Gives a row its place: across a lane is the hour of the day, and what concerns several people stands over the middle of them. None without a time that can be read. */
export function knotOf(row: Holding, unit: string, zero: number, lanes: Lane[]): Knot | null {
  const t = dayOf(row.at, zero);
  if (t === null) return null;
  const end = endOf(row, zero), k: Knot = { row, read: false, unit, zero, t, end, y: 0, z: 0, before: [], after: [] };
  const lane = (id: string | null) => lanes.find((l) => l.by === id)?.z;
  if (row.kind === "item") {
    k.z = (lane(whose(row)) ?? lane(null)!) + (minuteOf(zero + t * DAY) / 1440) * STRIP;
    return k;
  }
  // A step hangs just under what it serves, which may not have been read yet: its name is enough.
  const goal = row.lines.find((l) => l.type === "serves")?.to, luck = chance(row.id), near = chance(goal ?? row.id);
  const over = row.people.map((p) => lane(p.id)).filter((z) => z !== undefined);
  const middle = over.length ? over.reduce((a, b) => a + b, 0) / over.length : (lanes.length - 1) / 2;
  k.z = middle + STRIP / 2 + (near - 0.5) * (over.length ? 0.7 : lanes.length * 0.5) + (goal ? (luck - 0.5) * 0.4 : 0);
  const [low, room] = row.kind === "aggregate" ? HEIGHT[row.form ?? ""] ?? [0.14, 0.04] : row.kind === "claim" ? BELIEF : AIM;
  // What she held for longer reaches higher.
  k.y = goal ? low - 0.05 + room * near - 0.04 * luck : low + room * luck + (row.kind === "intention" ? Math.min(0.1, Math.sqrt(Math.max(0, (end ?? t) - t)) * 0.02) : 0);
  return k;
}
