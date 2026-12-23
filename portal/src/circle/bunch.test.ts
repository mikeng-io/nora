import { beforeEach, expect, test, vi } from "vitest";
import type { LngLat } from "../api/proposed";
import { bunchesAt } from "./bunch";
import type { Day } from "./data";
import type { Live } from "./movement";
import { signal } from "./signal";

vi.mock("../now", () => ({ nowMs: () => Date.parse("2026-12-20T20:00:00Z"), now: () => new Date("2026-12-20T20:00:00Z"), pace: () => 1 }));
const T0 = Date.parse("2026-12-20T10:00:00Z");
const at = (min: number) => T0 + min * 60_000;
const people = ["a", "b", "c"].map((id) => ({ id, name: id }));
const day = (from: number, to: number): Pick<Day, "together"> => ({ together: [{ id: "met", place: null, name: null, people, from: at(from), to: at(to) }] });
const HERE: LngLat = [0, 0];
/** Each of them standing at a point, at one moment. */
const stand = (min: number, spots: Record<string, LngLat>) =>
  new Map(Object.entries(spots).map(([id, spot]): [string, Live] => [id, { at: spot, moment: at(min), run: null, ahead: null, guess: false }]));

beforeEach(() => signal.set({
  down: null, complete: true, sharing: new Map(people.map((p) => [p.id, "sharing"])),
  heard: new Map(people.map((p) => [p.id, { at: at(600), place: HERE, from: { at: at(600), place: HERE }, since: at(600), stale: false, driving: false }])),
}));

test("people recorded together and standing in one place are one bunch", () => {
  expect(bunchesAt(day(0, 60), stand(30, { a: HERE, b: HERE, c: HERE }))).toEqual([["a", "b", "c"]]);
});

test("being near each other is not being together", () => {
  expect(bunchesAt({ together: [] }, stand(30, { a: HERE, b: HERE }))).toEqual([]);
  expect(bunchesAt(day(0, 60), stand(61, { a: HERE, b: HERE }))).toEqual([]);
});

test("someone who has moved away, or is not on the map, is not drawn into it", () => {
  expect(bunchesAt(day(0, 60), stand(30, { a: HERE, b: HERE, c: [0.01, 0] }))).toEqual([["a", "b"]]);
  expect(bunchesAt(day(0, 60), stand(30, { a: HERE, c: [0.01, 0] }))).toEqual([]);
});

test("someone whose signal is lost rests alone, and the others stay together", () => {
  const where = stand(30, { a: HERE, b: HERE, c: HERE });
  expect(bunchesAt(day(0, 60), where, (id) => id === "a")).toEqual([["b", "c"]]);
  expect(bunchesAt(day(0, 60), where, () => true)).toEqual([]);
});
