import { afterEach, expect, test, vi } from "vitest";
import { zone } from "../zone";
import { knotOf, NORA, STRIP } from "./model";
import { row } from "./testing";
import { firstOf, ticksOf, type Step } from "./ticks";

const home = zone.get();
afterEach(() => { vi.unstubAllEnvs(); zone.set(home); });

const noon = new Date(2026, 4, 13, 12).getTime();

test("days are named from the first of their month, their week or themselves, a step apart, and no more than there is room for", () => {
  const named = (step: Step) => ticksOf(firstOf(noon, step), step, 3, () => [0, 0]).map(({ d: ms }) => { const d = new Date(ms); return [d.getMonth() + 1, d.getDate(), d.getHours()]; });
  expect(named(30)).toEqual([[5, 1, 0], [6, 1, 0], [7, 1, 0]]);
  expect(named(7)).toEqual([[5, 11, 0], [5, 18, 0], [5, 25, 0]]);
  expect(named(0.25)).toEqual([[5, 13, 0], [5, 13, 6], [5, 13, 12]]);
});

test("they are the days of the group's own clock, each beginning at its midnight though one of them has 25 hours", () => {
  vi.stubEnv("TZ", "America/New_York"); zone.set("Europe/London");
  const named = (at: string, step: Step) => ticksOf(firstOf(Date.parse(at), step), step, 3, () => [0, 0]).map(({ d }) => new Date(d).toISOString().slice(0, 16));
  expect(named("2026-10-24T23:30:00Z", 1)).toEqual(["2026-10-24T23:00", "2026-10-26T00:00", "2026-10-27T00:00"]);
  expect(named("2026-10-24T23:30:00Z", 0.25)).toEqual(["2026-10-24T23:00", "2026-10-25T06:00", "2026-10-25T12:00"]);
  expect(named("2026-10-31T23:30:00Z", 30)).toEqual(["2026-09-30T23:00", "2026-11-01T00:00", "2026-12-01T00:00"]);
});

test("looking for days ends, for an eye that sees none and for a time that is none", () => {
  let tried = 0;
  const nowhere = () => { if (++tried > 10_000) throw new Error("it goes on without end"); return "none" as const; };
  expect(ticksOf(firstOf(noon, 1), 1, 14, nowhere)).toEqual([]);
  expect(ticksOf(firstOf(NaN, 30), 30, 14, () => [0, 0])).toEqual([]);
});

test("across a strip a stitch lies at the hour it was for the group", () => {
  vi.stubEnv("TZ", "America/New_York"); zone.set("Asia/Hong_Kong");
  const at = "2026-10-25T10:00:00Z", k = knotOf({ ...row("hi", "item", "message", 0, { by: "ann" }), at }, "u", Date.parse(at), [{ by: "ann", z: 0 }, { by: null, z: 1 }, { by: NORA, z: 2 }])!;
  expect(k.z).toBeCloseTo(STRIP * 0.75);
});
