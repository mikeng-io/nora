import { beforeEach, expect, test, vi } from "vitest";
import { change, dateOf, dayOfDate, instant, MINUTE, play, seek, span, startOf, startView, view } from "./moment";

const clock = vi.hoisted(() => ({ ms: new Date(2026, 11, 20, 14, 0).getTime() }));
vi.mock("../now", () => ({ nowMs: () => clock.ms, now: () => new Date(clock.ms), pace: () => 1 }));
beforeEach(() => { clock.ms = new Date(2026, 11, 20, 14, 0).getTime(); view.set(startView); });

test("the night belongs to its day, so what happened at ten past one can be shown", () => {
  const late = new Date(2026, 11, 19, 1, 10).getTime();
  seek(late);
  expect([view.get().day, instant()]).toEqual([-1, late]);
  expect(span(-1)).toEqual([startOf(-1), startOf(0) - MINUTE]);
});

test("before six in the morning today ends at now, and playing it goes to no time still to come", () => {
  clock.ms = new Date(2026, 11, 20, 3, 0).getTime();
  expect(span(0)).toEqual([startOf(0), clock.ms]);
  play(startOf(0) + 12 * 60 * MINUTE);
  expect(instant()).toBeLessThanOrEqual(clock.ms);
});

test("a day begins to play when somebody first moves, and goes on from where it was stopped", () => {
  const moved = startOf(0) + 8 * 60 * MINUTE;
  play(moved);
  expect([view.get().playing, instant()]).toEqual([true, moved]);
  seek(moved + 90 * MINUTE);
  play(moved);
  expect(instant()).toBe(moved + 90 * MINUTE);
  change({ playing: false });
});

test("a date is the day it names wherever it is read", () => {
  expect([dateOf(0), dateOf(-20), dateOf(12)]).toEqual(["2026-12-20", "2026-11-30", "2027-01-01"]);
  expect(["2026-12-20", "2026-11-30", "2027-01-01"].map(dayOfDate)).toEqual([0, -20, 12]);
});
