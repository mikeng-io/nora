import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Event } from "../threads/event";
import { zone } from "../zone";
import { eventTime } from "./Events";
import { atTime, change, dateOf, dayOf, dayOfDate, instant, MINUTE, play, seek, showDay, span, startOf, startView, view } from "./moment";
import { dayWords } from "./words";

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

const home = zone.get();
afterEach(() => { vi.unstubAllEnvs(); zone.set(home); });

test.each(["Asia/Hong_Kong", "Europe/London", "America/New_York", "Pacific/Kiritimati"])("on a device in %s the days are the group's, and an hour that is picked is one of theirs", (device) => {
  vi.stubEnv("TZ", device); zone.set("Asia/Hong_Kong");
  clock.ms = Date.parse("2026-12-20T17:00:00Z");
  expect([dateOf(0), dayOf(Date.parse("2026-12-20T15:59:00Z")), dayOfDate("2026-12-24")]).toEqual(["2026-12-21", -1, 3]);
  expect([startOf(0), atTime(1, 19 * 60)].map((ms) => new Date(ms).toISOString())).toEqual(["2026-12-20T16:00:00.000Z", "2026-12-22T11:00:00.000Z"]);
});

test("from day to day the hour that is shown stays, over a night on which the clocks change", () => {
  zone.set("Europe/London");
  clock.ms = Date.parse("2026-10-26T12:00:00Z");
  seek(Date.parse("2026-10-24T08:15:00Z"));
  showDay(-1);
  // A quarter past nine in summer, and in winter.
  expect([dateOf(-1), new Date(instant()).toISOString()]).toEqual(["2026-10-25", "2026-10-25T09:15:00.000Z"]);
});

test("what is in the evening for the group is tonight, and a day of the map is called what they call it", () => {
  vi.stubEnv("TZ", "America/New_York"); zone.set("Asia/Hong_Kong");
  clock.ms = Date.parse("2026-12-31T17:00:00Z");
  const event = { from: "2027-01-01T11:30:00Z", to: null } as Event;
  expect([eventTime({ event, day: 0 }), dayWords(startOf(1)), dayWords(startOf(-1))]).toEqual(["Tonight, 19:30", "Sat 2 Jan", "Thu, 31 Dec 2026"]);
});

test("an event says no more of its time than Nora was told, and one that is far off has its date", () => {
  zone.set("Asia/Hong_Kong");
  clock.ms = Date.parse("2026-12-20T02:00:00Z");
  const when = (day: number, event: Partial<Event>) => eventTime({ event: { from: null, to: null, part: null, ...event } as Event, day });
  expect([when(2, { part: "morning" }), when(0, { part: "evening" }), when(0, {}), when(2, {}), when(16, { from: "2027-01-05T11:30:00Z" })]).toEqual(["Tuesday, in the morning", "Today, in the evening", "Today", "Tuesday", "5 Jan 2027, 19:30"]);
});
