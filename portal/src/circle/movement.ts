// Where someone is at a moment, worked out from a day's stays and trips. Pure, so the rules
// the map must keep (never past what was received, never where nobody saw them) are tested.
import type { Schemas } from "../api/client";
import type { LngLat, Person } from "../api/proposed";

/** How often a position arrives, in the day's own time. */
export const FIX = 30_000;
/** The longest quiet on the way that is usual, for somebody at rest is asked after no more often. Over a longer one nobody saw how they went. */
export const SILENCE = 5 * 60_000;

/** A part of a trip with no such silence in it: its points, when each was received and the metres run by then. */
export type Way = { line: LngLat[]; at: number[]; run: number[] };
export type Leg = {
  kind: "stay" | "trip";
  from: number;
  to: number;
  /** A stay's place by its id and by the name it had; both may be unknown. */
  place: string | null;
  name: string | null;
  at: LngLat | null;
  /** Whether they are there still; null where that cannot be told. Then `since` is when it began, be it days ago. */
  on: boolean | null;
  since?: number;
  /** Where a trip went from and to, by name. */
  ends: [string | null, string | null] | null;
  ways: Way[];
};
export type Track = { person: Person; legs: Leg[] };
/** What is known of the stay a newest position is in: none, or, undefined, that it cannot be told. */
export type Staying = { since: number; place: string | null; name: string | null } | null | undefined;

const LAT_M = 111_320;
export function metres(a: LngLat, b: LngLat): number {
  return Math.hypot((a[0] - b[0]) * LAT_M * Math.cos((a[1] * Math.PI) / 180), (a[1] - b[1]) * LAT_M);
}
export const point = (c: { latitude: number; longitude: number }): LngLat => [c.longitude, c.latitude];

const stay = (s: Schemas["Stay"]): Leg => ({
  kind: "stay", from: Date.parse(s.since), to: Date.parse(s.until), place: s.place?.id ?? null, name: s.place?.name ?? null, at: point(s.point), on: false, ends: null, ways: [],
});

function trip(s: Schemas["Trip"]): Leg {
  const ways: Way[] = [];
  for (const p of s.line ?? []) {
    const at = Date.parse(p.taken_at), here = point(p);
    let way = ways.at(-1);
    if (!way || at - way.at.at(-1)! > SILENCE) ways.push((way = { line: [], at: [], run: [] }));
    way.run.push(way.line.length ? way.run.at(-1)! + metres(way.line.at(-1)!, here) : 0);
    way.line.push(here);
    way.at.push(at);
  }
  return { kind: "trip", from: Date.parse(s.since), to: Date.parse(s.until), place: null, name: null, at: null, on: false, ends: [s.from_place?.name ?? null, s.to_place?.name ?? null], ways };
}

/** A day of each person in it, oldest first, from two lists that begin with the newest. `who` calls each of them what the page does. */
export function tracksOf(stays: Schemas["Stay"][], trips: Schemas["Trip"][], who: (person: Schemas["PersonRef"]) => Person): Track[] {
  const tracks = new Map<string, Track>();
  const put = ({ person }: { person: Schemas["PersonRef"] }, leg: Leg) => (tracks.get(person.id) ?? tracks.set(person.id, { person: who(person), legs: [] }).get(person.id)!).legs.push(leg);
  for (const s of stays) put(s, stay(s));
  for (const s of trips) put(s, trip(s));
  for (const { legs } of tracks.values()) legs.sort((a, b) => a.from - b.from);
  return [...tracks.values()];
}

/** The leg a moment falls in. None before the first, after the last or in a gap: that time was not observed. */
export const legAt = (track: Track, t: number): Leg | undefined => track.legs.find((l) => t >= l.from && t < l.to);

/** Which point of a way somebody had reached at a moment, and how far they were to the next. */
function reached({ at }: Way, t: number): [i: number, u: number] {
  let lo = 0, hi = at.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (at[mid]! <= t) lo = mid;
    else hi = mid;
  }
  return [lo, Math.min(1, Math.max(0, (t - at[lo]!) / (at[hi]! - at[lo]! || 1)))];
}
const between = (a: number, b: number, u: number) => a + (b - a) * u;

/** The metres run of a way at a moment. */
export function runAt(way: Way, t: number): number {
  const [i, u] = reached(way, t);
  return between(way.run[i]!, way.run[i + 1] ?? way.run[i]!, u);
}

/** On the way they go from one position to the next, and over a silence they stand where they were last seen. */
export function placeAt(track: Track, t: number): LngLat | null {
  const l = legAt(track, t);
  if (!l || l.kind === "stay") return l?.at ?? null;
  const way = l.ways.findLast((w) => w.at[0]! <= t) ?? l.ways[0];
  if (!way) return null;
  const [i, u] = reached(way, t), a = way.line[i]!, b = way.line[i + 1] ?? a;
  return [between(a[0], b[0], u), between(a[1], b[1], u)];
}

type Fix = { at: number; place: LngLat };
/** A position as it was received, with the stay it is in, the position the picture sets out from, and when this page first had it. */
export type Heard = Fix & { from: Fix; since: number; stale: boolean; driving: boolean; stay: Staying };
/** Where the picture of someone stands, the moment it shows, and where it is going. */
export type Live = { at: LngLat; moment: number; ahead: LngLat | null };

/** Where to draw someone now. They travel from the position before to the newest and rest there; once the signal has gone they only rest. */
export function liveAt(now: number, { at, place, from, since, stale }: Heard): Live {
  const u = stale ? 1 : Math.min(1, Math.max(0, (now - since) / FIX));
  return {
    at: [between(from.place[0], place[0], u), between(from.place[1], place[1], u)],
    moment: between(from.at, at, u), ahead: u < 1 && metres(from.place, place) > 3 ? place : null,
  };
}
