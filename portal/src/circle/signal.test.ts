import { beforeEach, expect, test, vi } from "vitest";
import type { LngLat } from "../api/proposed";
import { known, knownTogether, weekOf, type Week } from "./data";
import { placeAt, tracksOf } from "./movement";
import { allPlaced, lostSince, placed, signal, whereAt, whereNow } from "./signal";
import { legName, spanOf, whereabouts } from "./words";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const at = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(at(s)).toISOString();
vi.mock("../now", () => ({ nowMs: () => Date.parse("2026-12-20T14:50:00Z"), now: () => new Date("2026-12-20T14:50:00Z"), pace: () => 1 }));
const NOW = at(3000);

const line: LngLat[] = [[0, 0], [0.01, 0]];
/** Home until ten past, on the road until half past, then away. */
const track = tracksOf({
  date: iso(0), together: [], events: [],
  people: [{ person: { id: "p", name: "P" }, segments: [
    { kind: "stay", place: "home", from: iso(0), to: iso(600) },
    { kind: "trip", by: "road", line, stations: [], from_place: "home", to_place: "away", from: iso(600), to: iso(1800) },
    { kind: "stay", place: "away", from: iso(1800), to: iso(3600) },
  ] }],
}, () => line[0]!)[0]!;
const week = { nameOf: (id: string) => id } as Week;
const fix = (s: number) => ({ at: at(s), place: placeAt(track, at(s))! });
const heard = (s: number, stale: boolean) => signal.set({ down: null, heard: new Map([["p", { ...fix(s), from: fix(s), since: at(s), stale }]]), sharing: new Map([["p", "sharing"]]) });

beforeEach(() => heard(2990, false));

test("someone heard a moment ago is where they are", () => {
  expect(whereabouts(week, track, NOW, true)).toEqual({ line: "away", age: "Just now" });
});

test("an old position says how old it is", () => {
  heard(2700, false);
  expect(whereabouts(week, track, NOW, true).age).toBe("5 min ago");
});

test("once the signal has gone, nothing later than the last position is told", () => {
  heard(1000, true);
  expect(lostSince("p")).toBe(at(1000));
  expect(known(track).map((l) => l.kind)).toEqual(["stay", "trip"]);
  const [, trip] = track.legs;
  expect(legName(week, trip!, at(1000))).not.toContain("away");
  expect(spanOf(trip!, at(1000), false)).toContain("last seen");
  expect(whereabouts(week, track, NOW, true).line).toContain("No signal since");
  expect(whereabouts(week, track, NOW, false).line).not.toContain("away");
});

test("when positions cannot be read, nobody is anywhere", () => {
  signal.set({ ...signal.get(), down: at(1000) });
  expect(whereabouts(week, track, NOW, true).line).toBe("Can't check right now");
  expect(whereNow(track, NOW)).toBeNull();
  expect(whereAt(track, at(2000))).toBeNull();
  expect(allPlaced(at(2000))).toBe(false);
  expect(known(track)).toHaveLength(2);
});

test("nobody is anywhere today before a position of theirs is read", () => {
  signal.set({ down: null, heard: new Map(), sharing: null });
  expect(whereabouts(week, track, NOW, true)).toEqual({ line: "", age: "" });
  signal.set({ down: null, heard: new Map(), sharing: new Map([["p", "sharing"]]) });
  expect(whereabouts(week, track, NOW, true).line).toBe("Can't check right now");
  expect(whereNow(track, NOW)).toBeNull();
  expect(known(track)).toEqual([]);
  expect(allPlaced(NOW)).toBe(false);
});

test("the day is followed no further than the newest position, even while the signal holds", () => {
  heard(1200, false);
  expect(known(track)).toHaveLength(2);
  expect(whereabouts(week, track, NOW, true).line).toContain("Driving");
  expect(whereNow(track, NOW)!.at).toEqual(fix(1200).place);
  expect(whereAt(track, at(2000))).toEqual(fix(1200).place);
  expect(placed("p", NOW + 1)).toBe(false);
});

test("someone who does not share now is on no day, and in no company", () => {
  const person = (id: string) => ({ id, name: id });
  const day = (date: string) => ({
    date, events: [],
    people: ["p", "o", "r"].map((id) => ({ person: person(id), segments: [{ kind: "stay" as const, place: "home", from: date, to: date }] })),
    together: [["p", "o"], ["p", "o", "r"]].map((ids) => ({ label: ids.join(), place: "home", from: date, to: date, people: ids.map(person) })),
  });
  const left = weekOf({ places: [], rail: { line: [], stations: [] }, guess: null, days: [day(iso(-86_400)), day(iso(0))] }, new Set(["o", "r"]));
  for (const n of [-1, 0]) {
    expect(left.tracks(n).map((tr) => tr.person.id)).toEqual(["o", "r"]);
    expect(left.day(n)!.together.map((g) => g.people.map((p) => p.id))).toEqual([["o", "r"]]);
  }
});

test("a stay is not said to go on once it cannot be told", () => {
  expect(spanOf(track.legs[2]!, NOW - 1000, true)).toContain("Since");
  expect(spanOf(track.legs[2]!, NOW - 1000, false)).toContain("last seen");
});

test("people were together only as far as each one's positions reach", () => {
  const people = ["p", "o", "r"].map((id) => ({ id, name: id }));
  const day = { date: iso(0), events: [], people: [], together: [{ label: "Walk", place: "home", from: iso(600), to: iso(1800), people }] };
  const last = (seconds: Record<string, number>) => signal.set({ down: null, sharing: null, heard: new Map(Object.entries(seconds).map(([id, s]) => [id, { ...fix(s), from: fix(s), since: at(s), stale: false }])) });
  const seen = () => knownTogether(day).map((g) => [g.people.map((p) => p.id).join(""), g.until]);
  last({});
  expect(seen()).toEqual([]);
  last({ p: 2400, o: 2500, r: 300 });
  expect(seen()).toEqual([["po", at(2400)]]);
  last({ p: 1200, o: 900 });
  expect(seen()).toEqual([["po", at(900)]]);
  expect(knownTogether({ ...day, together: [{ ...day.together[0]!, from: iso(-86_400), to: iso(-80_000) }] })[0]!.people).toHaveLength(3);
});
