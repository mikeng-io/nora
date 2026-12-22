// Where someone is at a moment, worked out from a day's stays and trips. Pure, so the rules
// the map must keep (never past what was received, never past the next station) are tested.
import type { LngLat, MapDay, Person, Stay, Trip } from "../api/proposed";

/** How often a position arrives, in the day's own time. */
export const FIX = 30_000;
/** The share of a hop a train stands at the station it reached. */
const STAND = 0.28;

export type Leg = {
  kind: "stay" | "trip";
  from: number;
  to: number;
  place: string | null;
  at: LngLat | null;
  ends: [string, string] | null;
  by: Trip["by"] | null;
  line: LngLat[];
  /** Metres run at each point of the line. */
  run: number[];
  /** Metres at which each station stands. */
  stops: { name: string; run: number }[];
};
export type Track = { person: Person; legs: Leg[] };

const LAT_M = 111_320;
export function metres(a: LngLat, b: LngLat): number {
  return Math.hypot((a[0] - b[0]) * LAT_M * Math.cos((a[1] * Math.PI) / 180), (a[1] - b[1]) * LAT_M);
}

function leg(s: Stay | Trip, where: (place: string) => LngLat | null): Leg {
  const span = { from: Date.parse(s.from), to: Date.parse(s.to) };
  if (s.kind === "stay") return { kind: "stay", ...span, place: s.place, at: where(s.place), ends: null, by: null, line: [], run: [], stops: [] };
  const run = [0];
  for (let i = 1; i < s.line.length; i++) run.push(run[i - 1]! + metres(s.line[i - 1]!, s.line[i]!));
  const stops = s.stations.map((st) => {
    let best = 0;
    s.line.forEach((p, i) => { if (metres(p, st.at) < metres(s.line[best]!, st.at)) best = i; });
    return { name: st.name, run: run[best]! };
  });
  return { kind: "trip", ...span, place: null, at: null, ends: [s.from_place, s.to_place], by: s.by, line: s.line, run, stops };
}

export function tracksOf(day: MapDay | undefined, where: (place: string) => LngLat | null): Track[] {
  return (day?.people ?? []).map((p) => {
    const legs = p.segments.map((s) => leg(s, where));
    // A stay with no place of its own is where the trip before it ended.
    legs.forEach((l, i) => { if (l.kind === "stay" && !l.at) l.at = legs[i - 1]?.line.at(-1) ?? legs[i + 1]?.line[0] ?? null; });
    return { person: p.person, legs };
  });
}

/** The leg a moment falls in; before the first or after the last, the nearest one. */
export function legAt(track: Track, t: number): Leg | undefined {
  return track.legs.find((l) => t >= l.from && t < l.to) ?? (t < (track.legs[0]?.from ?? 0) ? track.legs[0] : track.legs.at(-1));
}

/** The point some metres along a line. */
function along(l: Leg, m: number): LngLat {
  const { line, run } = l;
  let lo = 0, hi = run.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (run[mid]! <= m) lo = mid;
    else hi = mid;
  }
  const u = Math.min(1, Math.max(0, (m - run[lo]!) / (run[hi]! - run[lo]! || 1)));
  const [a, b] = [line[lo]!, line[hi]!];
  return [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
}

/** The hop a train is on: which stations it runs between, and how far through the running it is. */
function hop(l: Leg, t: number): { i: number; u: number } {
  const n = l.stops.length - 1;
  const x = Math.min(0.99999, Math.max(0, (t - l.from) / (l.to - l.from))) * n;
  const i = Math.floor(x);
  return { i, u: Math.min(1, (x - i) / (1 - STAND)) };
}

const ease = (u: number) => u * u * (3 - 2 * u);

/** Metres along a trip at a moment: a train runs and stands, a car pulls away, slows and pulls up. */
export function runAt(l: Leg, t: number): number {
  if (l.by === "train" && l.stops.length > 1) {
    const { i, u } = hop(l, t);
    const [a, b] = [l.stops[i]!.run, l.stops[i + 1]!.run];
    return a + (b - a) * ease(u);
  }
  const f = Math.min(1, Math.max(0, (t - l.from) / (l.to - l.from)));
  return (l.run.at(-1) ?? 0) * (l.by === "road" ? f - 0.045 * Math.sin(4 * Math.PI * f) : f);
}

/** The last station a rider's phone was seen at, and when. */
export function seenAt(l: Leg, t: number): { name: string; at: number } {
  const n = l.stops.length - 1;
  const { i, u } = hop(l, t);
  const k = u < 1 ? i : i + 1;
  return { name: l.stops[k]!.name, at: k ? l.from + ((l.to - l.from) * (k - STAND)) / n : l.from };
}

export function placeAt(track: Track, t: number): LngLat | null {
  const l = legAt(track, t);
  if (!l) return null;
  return l.kind === "stay" ? l.at : along(l, runAt(l, t));
}

type Fix = { at: number; place: LngLat };
/** A position as it was received, the one the picture sets out from, and when this page first had it. */
export type Heard = Fix & { from: Fix; since: number; stale: boolean };
/** Where the picture of someone stands, the moment it shows, and how far along a ride it is worked out to be. */
export type Live = { at: LngLat; moment: number; run: number | null; ahead: LngLat | null; guess: boolean };

/**
 * Where to draw someone now. They travel from the position before to the newest and rest there; once
 * the signal has gone they only rest. A train alone is worked out further, to the next station.
 */
export function liveAt(track: Track, now: number, { at, place, from, since, stale }: Heard): Live {
  const l = legAt(track, at);
  if (!stale && l?.by === "train" && l.stops.length > 1) {
    const next = l.stops[hop(l, at).i + 1]!.run;
    const run = (t: number) => Math.min(next, runAt(l, t));
    const m = run(now);
    return { at: along(l, m), moment: at, run: m, ahead: m - run(now - 3_000) > 0.5 ? along(l, m + 40) : null, guess: true };
  }
  const u = stale ? 1 : Math.min(1, Math.max(0, (now - since) / FIX));
  return {
    at: [from.place[0] + (place[0] - from.place[0]) * u, from.place[1] + (place[1] - from.place[1]) * u],
    moment: from.at + (at - from.at) * u, run: null, ahead: u < 1 && metres(from.place, place) > 3 ? place : null, guess: false,
  };
}
