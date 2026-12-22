// The rows as they are drawn: each with its place in time, and the lines between them turned so
// that every one runs from what came first to what came of it.
import type { GraphLine, GraphRow, Person } from "../api/proposed";

export type Link = { from: Knot; to: Knot; as: GraphLine["as"] };
export type Knot = {
  row: GraphRow;
  /** When it happened and when it ended, in days from the moment of the read; the end of what is open is when it is due. */
  t: number; end: number;
  /** How high it stands, from what was said (0) to what she means to do (1), and how deep, one step to each lane. */
  y: number; z: number;
  before: Link[]; after: Link[]; about: Knot[];
};
/** A strip of the ground: what one person did, what Nora did, or what came from anywhere else. */
export type Lane = { by: Person | null; z: number };
export type Graph = {
  now: number; knots: Knot[]; links: Link[]; lanes: Lane[]; first: number; last: number;
  /** The matters that are open now, as Threads lists them, each by the row it hangs from; soonest due first. */
  open: Knot[];
  of: (id: string) => Knot | undefined;
};

export const DAY = 86_400_000;
export const NORA = "nora";
/** The part of a lane its stitches take; the rest keeps it apart from the next. */
export const STRIP = 0.78;

const HEIGHT: Partial<Record<GraphRow["form"], [number, number]>> = { exchange: [0.07, 0.05], outing: [0.12, 0.04], deed: [0.13, 0.03], count: [0.15, 0.06] };
const BELIEF: [number, number] = [0.27, 0.1];
const AIM: [number, number] = [0.46, 0.06];

/** A steady number from 0 to 1 for a row, so what is drawn apart by chance is so every time. */
export function chance(id: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 0x01000193);
  h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
  return ((h ^ (h >>> 13)) >>> 0) / 4294967296;
}

/** When the next thing about an open matter is due, in days from now; one with nothing due comes last. */
export const dueOf = (k: Knot): number => Math.min(...[k, ...k.after.map((l) => l.to)].filter((o) => o.row.state === "open" && o.end > 0).map((o) => o.end), Infinity);

/** `me` comes first, nearest to whoever looks. */
export function graphOf(rows: GraphRow[], now: number, me: string): Graph {
  const day = (iso: string) => (Date.parse(iso) - now) / DAY;
  const all = new Map<string, Knot>();
  for (const row of rows) {
    const t = row.at ? day(row.at) : NaN;
    all.set(row.id, { row, t, end: row.ended_at ? day(row.ended_at) : row.due_at ? day(row.due_at) : NaN, y: 0, z: 0, before: [], after: [], about: [] });
  }
  const knots = [...all.values()].filter((k) => !Number.isNaN(k.t)).sort((a, b) => a.t - b.t);

  const links: Link[] = [];
  const about = (k: Knot, other: Knot) => { if (!k.about.includes(other)) (k.about.push(other), other.after.push({ from: other, to: k, as: "about" })); };
  for (const k of all.values()) {
    // Whose words they are and where they were said lead to that person and that room.
    if (k.row.kind === "item") for (const id of [k.row.by?.id, k.row.room?.id]) if (id && all.has(id)) about(k, all.get(id)!);
    for (const { to, as } of k.row.lines) {
      const other = all.get(to);
      if (!other) continue;
      if (as === "about") { about(k, other); continue; }
      const link = as === "closed_by" ? { from: k, to: other, as } : { from: other, to: k, as };
      links.push(link);
      link.from.after.push(link);
      link.to.before.push(link);
    }
  }

  const people = new Map<string, Person>();
  let elsewhere = false;
  for (const { row } of knots) if (row.kind === "item") row.by ? people.set(row.by.id, row.by) : (elsewhere = true);
  const rank = (p: Person) => (p.id === me ? 0 : p.id === NORA ? 2 : 1);
  const lanes: Lane[] = [...people.values()].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)).map((by, z) => ({ by, z }));
  if (elsewhere) lanes.push({ by: null, z: lanes.length });
  const laneOf = new Map(lanes.map((l) => [l.by?.id ?? null, l.z]));

  // Across a lane is the hour of the day, so the ground shows when people are about; what rests on others stands over the middle of them.
  for (const k of knots) {
    const luck = chance(k.row.id);
    if (k.row.kind === "item") {
      const d = new Date(k.row.at!);
      k.z = laneOf.get(k.row.by?.id ?? null)! + ((d.getHours() * 60 + d.getMinutes()) / 1440) * STRIP;
      continue;
    }
    const under = k.before.filter((l) => l.as !== "serves").map((l) => l.from);
    k.z = under.length ? under.reduce((sum, o) => sum + o.z, 0) / under.length : (lanes.length - 1) / 2;
    const [low, room] = k.row.kind === "aggregate" ? HEIGHT[k.row.form] ?? [0.14, 0.04] : k.row.kind === "claim" ? BELIEF : AIM;
    k.y = low + room * luck;
    const goal = k.before.find((l) => l.as === "serves")?.from;
    if (goal) (k.z = goal.z + (luck - 0.5) * 0.5, k.y = goal.y - 0.04 - 0.04 * luck);
    // What she held for longer reaches higher.
    else if (k.row.kind === "intention") k.y += Math.min(0.1, Math.sqrt(Math.max(0, k.end - k.t)) * 0.02);
  }
  const ends = knots.map((k) => (k.row.state === "open" ? k.end : k.t)).filter((t) => !Number.isNaN(t));
  const open = knots.filter((k) => k.row.page?.kind === "thread" && k.row.page.id === k.row.id && k.row.state !== "settled").sort((a, b) => dueOf(a) - dueOf(b));
  return { now, knots, links, lanes, open, first: knots[0]?.t ?? 0, last: Math.max(0, ...ends), of: (id) => all.get(id) };
}
