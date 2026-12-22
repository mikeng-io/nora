import { beforeEach, expect, test, vi } from "vitest";
import type { LngLat } from "../api/proposed";
import { known, weekOf, type Week } from "./data";
import { tracksOf } from "./movement";
import { lostSince, signal } from "./signal";
import { legName, spanOf, whereabouts } from "./words";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const at = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(at(s)).toISOString();
vi.mock("../now", () => ({ nowMs: () => Date.parse("2026-12-20T14:50:00Z"), now: () => new Date("2026-12-20T14:50:00Z") }));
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
const heard = (s: number, stale: boolean) => signal.set({ down: null, heard: new Map([["p", { at: at(s), stale }]]), hidden: new Set(), unsure: new Set() });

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
  expect(spanOf(trip!, at(1000))).toContain("last seen");
  expect(whereabouts(week, track, NOW, true).line).toContain("No signal since");
  expect(whereabouts(week, track, NOW, false).line).not.toContain("away");
});

test("when positions cannot be read, nobody is anywhere", () => {
  signal.set({ ...signal.get(), down: at(1000) });
  expect(whereabouts(week, track, NOW, true).line).toBe("Can't check right now");
  expect(known(track)).toHaveLength(2);
});

test("someone who stopped sharing has no place", () => {
  signal.set({ down: null, heard: new Map(), hidden: new Set(["p"]), unsure: new Set() });
  expect(whereabouts(week, track, NOW, true)).toEqual({ line: "Not sharing where they are", age: "" });
});

test("someone who does not share now is on no day, and in no company", () => {
  const person = (id: string) => ({ id, name: id });
  const day = (date: string) => ({
    date, events: [],
    people: ["p", "o", "r"].map((id) => ({ person: person(id), segments: [{ kind: "stay" as const, place: "home", from: date, to: date }] })),
    together: [["p", "o"], ["p", "o", "r"]].map((ids) => ({ label: ids.join(), place: "home", from: date, to: date, people: ids.map(person) })),
  });
  const left = weekOf({ places: [], rail: { line: [], stations: [] }, guess: null, days: [day(iso(-86_400)), day(iso(0))] }, new Set(["p"]));
  for (const n of [-1, 0]) {
    expect(left.tracks(n).map((tr) => tr.person.id)).toEqual(["o", "r"]);
    expect(left.day(n)!.together.map((g) => g.people.map((p) => p.id))).toEqual([["o", "r"]]);
  }
});
