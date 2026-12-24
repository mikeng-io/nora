// How somebody on the move is drawn: a little behind, so that the next position is there before they come to the
// last. They go from one received position to the next and never past the newest. Pure, as movement.ts is.
import type { LngLat } from "../api/proposed";
import { metres, onWay, runAt, SILENCE, type Fix, type Live, type Way } from "./movement";

/** Nobody is drawn further behind than this, so a wait that was longer is played in this time. */
export const MOST = 90_000;
/** How much quicker or slower than they went it may be played, until it is as far behind as it should be. */
export const BEND = 0.2;
/** How gently they set off, stop and change their pace. */
const SOFT = 1_500;
/** From how many metres before a received position to how many after it the corner is cut. It lies no further off than a quarter of that. */
export const ROUND = 20;
/** Metres a second faster than anybody travels, and slower than anybody on the way. */
const FASTEST = 100, SLOWEST = 0.3;
/** Two no further apart than this, in metres, travel together: between two positions nobody knows the corners. */
const BESIDE = 300;
/** Who was not drawn for so long comes back to a page that was away. */
const AWAY = 5_000;

type Reach = [ms: number, run: number];
/** What is played of somebody: the positions received with how far each corner is cut, the moment it has come to, and what is drawn, which follows that gently. */
export type Play = { way: Way; cut: number[]; began: number; now: number; head: number; near: Reach; drawn: Reach };

/** Standing at a position. */
export const start = ({ at, place }: Fix, now: number): Play => ({ way: { line: [place], at: [at], run: [0] }, cut: [0], began: now, now, head: at, near: [at, 0], drawn: [at, 0] });

/** With the newest position in it. They are there at once where nobody can have gone, or nobody could see them go. */
export function take(play: Play, { at, place }: Fix, now: number): Play {
  const { way: { line, at: when, run }, cut } = play, last = when.length - 1, was = when[last]!, far = metres(line[last]!, place);
  // Nora may tell another place for the same moment; they are there.
  if (at === was) return far > ROUND * 2 ? start({ at, place }, now) : play;
  const unseen = now - play.now > AWAY || (now - play.began < AWAY && now - was > MOST);
  if (at - was > SILENCE || unseen || far * 1000 > FASTEST * (at - was)) return start({ at, place }, now);
  // Whoever has come to the last one stood there, so they may as well set off from it later.
  const off = Math.max(was, Math.min(now - MOST, at - MOST / 3));
  const corner = last && Math.min(ROUND, far / 2, (run[last]! - run[last - 1]!) / 2, run[last]! - play.drawn[1]);
  return { ...play, head: play.head < was ? play.head : off, way: { line: [...line, place], at: [...when.slice(0, last), off, at], run: [...run, run[last]! + far] }, cut: [...cut.slice(0, last), corner, 0] };
}

/** Played on until now, towards being `behind` by so much. */
export function step(play: Play, now: number, behind: number): Play {
  const dt = now - play.now, { way, cut } = play;
  if (dt <= 0) return play;
  if (dt > AWAY) return start({ at: way.at.at(-1)!, place: way.line.at(-1)! }, now);
  const bend = Math.max(-BEND, Math.min(BEND, (now - play.head - behind) / 10_000));
  const head = Math.min(way.at.at(-1)!, play.head + dt * (1 + bend)), u = 1 - Math.exp(-dt / SOFT);
  const nearer = (a: Reach, b: Reach): Reach => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
  const near = nearer(play.near, [head, runAt(way, head)]), drawn = nearer(play.drawn, near);
  const passed = Math.max(0, way.run.findLastIndex((run, i) => run + cut[i]! < drawn[1] + 1e-4 && way.at[i]! < drawn[0]));
  const left = <T,>(all: T[]) => (passed ? all.slice(passed) : all);
  return { ...play, way: { line: left(way.line), at: left(way.at), run: left(way.run) }, cut: left(cut), now, head, near, drawn };
}

const mix = (a: LngLat, b: LngLat, u: number): LngLat => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
/** Where they are once so many metres are run, a corner cut round. */
function along({ way: { line, run }, cut }: Play, to: number): LngLat {
  const on = (m: number) => { const i = Math.max(0, run.findLastIndex((r) => r <= m)); return i + 1 < run.length ? mix(line[i]!, line[i + 1]!, Math.max(0, m - run[i]!) / (run[i + 1]! - run[i]! || 1)) : line[i]!; };
  const i = cut.findIndex((c, i) => Math.abs(to - run[i]!) < c);
  if (i < 0) return on(to);
  const [from, end] = [run[i]! - cut[i]!, run[i]! + cut[i]!], u = (to - from) / (end - from);
  return mix(mix(on(from), line[i]!, u), mix(line[i]!, on(end), u), u);
}

/** Where they are drawn, the moment that is, and which way they are going, unless it is only their position that wavers. */
export function playing(play: Play): Live {
  const { way: { at, run }, drawn: [moment, to] } = play, i = run.findIndex((r) => r > to), end = run.at(-1)!;
  const goes = i > 0 && end - to > 3 && (run[i]! - run[i - 1]!) * 1000 > SLOWEST * (at[i]! - at[i - 1]!);
  return { at: along(play, to), moment, ahead: goes ? along(play, Math.min(end, to + ROUND)) : null };
}

/** How far behind everyone is played: until the next position is usually there, by how old the one before had become each of the last times. */
export const usually = (waits: number[]): number => Math.min(MOST, ([...waits].sort((a, b) => a - b)[waits.length >> 1] ?? 45_000) + 4 * SOFT);

/** Whether two are on their way together: near each other at the last moment for which both were heard of. */
function company({ way: a }: Play, { way: b }: Play): boolean {
  const t = Math.min(a.at.at(-1)!, b.at.at(-1)!);
  return t >= Math.max(a.at[0]!, b.at[0]!) && metres(onWay(a, t), onWay(b, t)) < BESIDE;
}
/** How far behind somebody is played among the others: as far as whoever of their company is furthest, so that they stay together, and then a little less each. */
export const amid = (play: Play, others: Iterable<Play>, usual: number): number =>
  [...others].reduce((most, o) => (o !== play && company(play, o) ? Math.max(most, Math.min(MOST, o.now - o.head) - 3_000) : most), usual);
