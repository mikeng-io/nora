// Where someone is at a moment, worked out from a day's stays and trips. Pure, so the rules
// the map must keep (never past what was received, never past the next station) are tested.
import type { LngLat, MapPlace, Person, Stay, Trip } from "../api/proposed";

/** How often a position arrives, in the day's own time. */
export const FIX = 30_000;
/** The share of a hop a train stands at the station it reached. */
const STAND = 0.28;
/** How far from its point a place still goes, in metres, where it does not say so itself. */
export const REACH = 75;
/** How far from its track a ride still goes: a position may be a hundred metres out, and the track is only drawn. */
const BESIDE = 200;

export type Leg = {
  kind: "stay" | "trip";
  from: number;
  to: number;
  /** A stay's place by its id and by the name it had; both may be unknown. */
  place: string | null;
  name: string | null;
  at: LngLat | null;
  reach: number;
  /** Where a trip went from and to, by name. */
  ends: [string | null, string | null] | null;
  by: "driving" | "train" | null;
  line: LngLat[];
  /** Metres run at each point of the line. */
  run: number[];
  /** Metres at which each station stands. */
  stops: { name: string; run: number }[];
};
export type Track = { person: Person; legs: Leg[] };
/** What the places kept say of one, by its id. */
export type PlaceOf = (id: string) => Pick<MapPlace, "at" | "radius_m"> | undefined;

const LAT_M = 111_320;
export function metres(a: LngLat, b: LngLat): number {
  return Math.hypot((a[0] - b[0]) * LAT_M * Math.cos((a[1] * Math.PI) / 180), (a[1] - b[1]) * LAT_M);
}
const point = (c: { latitude: number; longitude: number }): LngLat => [c.longitude, c.latitude];

function stay(s: Stay, placeOf: PlaceOf): Leg {
  const place = s.place?.id ? placeOf(s.place.id) : undefined;
  return {
    kind: "stay", from: Date.parse(s.since), to: Date.parse(s.until), place: s.place?.id ?? null, name: s.place?.name ?? null,
    at: place?.at ?? (s.coordinate && point(s.coordinate)), reach: place?.radius_m ?? REACH, ends: null, by: null, line: [], run: [], stops: [],
  };
}

function trip(s: Trip): Leg {
  const line = s.line.map(point), run = [0];
  for (let i = 1; i < line.length; i++) run.push(run[i - 1]! + metres(line[i - 1]!, line[i]!));
  const stops = s.stations.map((st) => {
    let best = 0;
    line.forEach((p, i) => { if (metres(p, st.at) < metres(line[best]!, st.at)) best = i; });
    return { name: st.name, run: run[best]! };
  });
  return {
    kind: "trip", from: Date.parse(s.since), to: Date.parse(s.until), place: null, name: null, at: null, reach: s.kind === "train" ? BESIDE : Infinity,
    ends: [s.from_place?.name ?? null, s.to_place?.name ?? null], by: s.kind === "unknown" ? null : s.kind, line, run, stops,
  };
}

/** A day of each person in it, oldest first, from two lists that say nothing of their order. */
export function tracksOf(stays: Stay[], trips: Trip[], placeOf: PlaceOf): Track[] {
  const tracks = new Map<string, Track>();
  const put = (person: Person, leg: Leg) => (tracks.get(person.id) ?? tracks.set(person.id, { person, legs: [] }).get(person.id)!).legs.push(leg);
  for (const s of stays) put(s.person, stay(s, placeOf));
  for (const s of trips) put(s.person, trip(s));
  for (const { legs } of tracks.values()) {
    legs.sort((a, b) => a.from - b.from);
    // A stay with no point of its own is where the trip before it ended.
    legs.forEach((l, i) => { if (l.kind === "stay" && !l.at) l.at = legs[i - 1]?.line.at(-1) ?? legs[i + 1]?.line[0] ?? null; });
  }
  return [...tracks.values()];
}

/** The leg a moment falls in. None before the first, after the last or in a gap: that time was not observed. */
export const legAt = (track: Track, t: number): Leg | undefined => track.legs.find((l) => t >= l.from && t < l.to);

/** How far a point lies from the nearest stretch of a line, in metres. */
function aside(p: LngLat, line: LngLat[]): number {
  const flat = (o: LngLat) => [(o[0] - p[0]) * LAT_M * Math.cos((p[1] * Math.PI) / 180), (o[1] - p[1]) * LAT_M] as const;
  return Math.min(...line.map((end, i) => {
    const [ax, ay] = flat(line[i - 1] ?? end), [bx, by] = flat(end), [dx, dy] = [bx - ax, by - ay];
    const u = Math.min(1, Math.max(0, -(ax * dx + ay * dy) / (dx * dx + dy * dy || 1)));
    return Math.hypot(ax + dx * u, ay + dy * u);
  }));
}

/** Whether a position bears a leg out: at the point of a stay, or beside the track of a ride. A road is not known well enough to say. */
export const bears = (l: Leg, place: LngLat): boolean => (l.kind === "stay" ? !!l.at && metres(l.at, place) <= l.reach : l.by !== "train" || aside(place, l.line) <= l.reach);

/** The leg the record has for the moment of a position, unless the position says otherwise: it decides over the record. */
export function legOf(track: Track, { at, place }: Fix): Leg | undefined {
  const l = legAt(track, at);
  return l && bears(l, place) ? l : undefined;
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
  return (l.run.at(-1) ?? 0) * (l.by === "driving" ? f - 0.045 * Math.sin(4 * Math.PI * f) : f);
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
  if (!l || l.kind === "stay") return l?.at ?? null;
  // A trip whose line is not told is drawn nowhere.
  return l.line.length > 1 ? along(l, runAt(l, t)) : null;
}

type Fix = { at: number; place: LngLat };
/** A position as it was received, the one the picture sets out from, and when this page first had it. */
export type Heard = Fix & { from: Fix; since: number; stale: boolean; driving: boolean };
/** Where the picture of someone stands, the moment it shows, and how far along a ride it is worked out to be. */
export type Live = { at: LngLat; moment: number; run: number | null; ahead: LngLat | null; guess: boolean };

/**
 * Where to draw someone now. They travel from the position before to the newest and rest there; once
 * the signal has gone they only rest. A train alone is worked out further, to the next station.
 */
export function liveAt(track: Track, now: number, { at, place, from, since, stale }: Heard): Live {
  const l = legOf(track, { at, place });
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
