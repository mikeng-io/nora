import { expect, test } from "vitest";
import type { Schemas } from "../api/client";
import type { LngLat, Person } from "../api/proposed";
import { legAt, liveAt, metres, placeAt, runAt, SILENCE, tracksOf, type Heard } from "./movement";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const at = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(at(s)).toISOString();
const line: LngLat[] = [[114.15, 22.28], [114.16, 22.28], [114.18, 22.28]];
const person = { id: "p", name: "P" };
const who = (p: { id: string }): Person => ({ id: p.id, name: "P" });
const coordinate = ([longitude, latitude]: LngLat) => ({ latitude, longitude, accuracy_m: null });
const named = (name: string) => ({ id: name, name, kind: null });
const stay = (place: string, point: LngLat, from: number, to: number): Schemas["Stay"] => ({ id: `${place}${from}`, person, place: named(place), point: coordinate(point), since: iso(from), until: iso(to) });
const trip = (from: number, to: number, heard: [number, LngLat][] | null): Schemas["Trip"] => ({
  id: `trip${from}`, person, from_place: named("home"), to_place: null, since: iso(from), until: iso(to), kind: "unknown", line: heard && heard.map(([s, p]) => ({ ...coordinate(p), taken_at: iso(s) })),
});
const QUIET = SILENCE / 1000;
/** Home for ten minutes, away from then on, heard of `after` seconds on the way in between. They come newest first, as Nora lists them. */
const track = (after = 200) => tracksOf([stay("away", line[2]!, 600 + 2 * after, 3600), stay("home", line[0]!, 0, 600)], [trip(600, 600 + 2 * after, line.map((p, i) => [600 + i * after, p]))], who)[0]!;

test("a day is told oldest first, and nobody is anywhere before the first record, in a gap or after the last", () => {
  expect(track().legs.map((l) => l.kind)).toEqual(["stay", "trip", "stay"]);
  const [day] = tracksOf([stay("home", line[0]!, 2400, 3000), stay("home", line[0]!, 600, 1200)], [], who);
  expect([0, 599, 1200, 1800, 2399, 3000].map((s) => [legAt(day!, at(s)), placeAt(day!, at(s))])).toEqual(Array(6).fill([undefined, null]));
  expect([600, 1199, 2400].map((s) => placeAt(day!, at(s)))).toEqual(Array(3).fill(line[0]));
});

test("on the way they are at each position when it was received, and between two that follow each other on their way", () => {
  const day = track(), [way] = day.legs[1]!.ways;
  expect([600, 800, 999.999].map((s) => placeAt(day, at(s))![0])).toEqual([114.15, 114.16, expect.closeTo(114.18, 4)]);
  expect(placeAt(day, at(700))![0]).toBeCloseTo(114.155, 6);
  expect(runAt(way!, at(700))).toBeCloseTo(metres(line[0]!, line[1]!) / 2, 3);
});

test("over a long silence they stand where they were last seen, and the way they took is not known", () => {
  const usual = track(QUIET), long = track(QUIET + 1);
  expect([usual.legs[1]!.ways.length, long.legs[1]!.ways.map((w) => w.line)]).toEqual([1, line.map((p) => [p])]);
  expect([601, 600 + QUIET, 601 + QUIET, 602 + QUIET].map((s) => placeAt(long, at(s)))).toEqual([line[0], line[0], line[1], line[1]]);
});

test("a trip whose line is not told is drawn nowhere", () => {
  for (const none of [null, []]) {
    const [day] = tracksOf([], [trip(0, 600, none)], who);
    expect([legAt(day!, at(300))?.kind, placeAt(day!, at(300))]).toEqual(["trip", null]);
  }
});

/** A position taken at `s`, half a minute after the one before, and had by the page `late` seconds later. */
const heard = (s: number, late = 0, stale = false): Heard => {
  const fix = (when: number) => ({ at: at(when), place: placeAt(track(), at(when))! });
  return { ...fix(s), from: fix(s - 30), since: at(s + late), stale, driving: false, stay: null };
};

test("whoever moves travels to the newest position, never past it, however late it came", () => {
  const newest = heard(700, 12), drawn = (s: number) => liveAt(at(s), newest).at[0];
  expect(drawn(712)).toBeCloseTo(newest.from.place[0], 6);
  expect(drawn(727)).toBeCloseTo((newest.from.place[0] + newest.place[0]) / 2, 6);
  expect(liveAt(at(3000), newest)).toEqual({ at: newest.place, moment: newest.at, ahead: null });
});

test("without a signal the picture rests at the last position received", () => {
  const last = heard(700, 0, true);
  expect(liveAt(at(701), last)).toEqual({ at: last.place, moment: last.at, ahead: null });
});
