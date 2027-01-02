import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { calendar } from "../time";
import { zone } from "../zone";
import { remaining } from "./countdown-time";

const at = (iso: string) => Date.parse(iso);
/** What is left at a moment, on the calendar of the zone that is set. */
const left = (date: string, time: string | undefined, now: string) => remaining(date, time, at(now), calendar);

const home = zone.get();
afterEach(() => zone.set(home));

// 2026-10-10 09:00 Hong Kong is 01:00 UTC.
describe("in Hong Kong", () => {
  beforeEach(() => zone.set("Asia/Hong_Kong"));

  it("counts whole days when a day or more is left", () => {
    expect(left("2026-10-10", "09:00", "2026-09-30T01:00:00Z")).toEqual({ kind: "days", days: 10 });
    expect(left("2026-10-10", "09:00", "2026-10-08T23:00:00Z")).toEqual({ kind: "days", days: 1 });
  });

  it("counts calendar days, so tomorrow is one day at any hour", () => {
    // 10:00 on the 5th, event on the 7th with no time: two days, not one and a half.
    expect(left("2026-10-07", undefined, "2026-10-05T02:00:00Z")).toEqual({ kind: "days", days: 2 });
    // 23:30 the evening before.
    expect(left("2026-10-10", "11:15", "2026-10-09T15:30:00Z")).toEqual({ kind: "days", days: 1 });
  });

  it("shows hours and minutes on the day, rounding a part minute up", () => {
    expect(left("2026-10-10", "09:00", "2026-10-09T23:00:00Z")).toEqual({ kind: "hours", hours: 2, minutes: 0 });
    expect(left("2026-10-10", "09:00", "2026-10-10T00:29:30Z")).toEqual({ kind: "hours", hours: 0, minutes: 31 });
    expect(left("2026-10-10", "09:00", "2026-10-10T00:59:59Z")).toEqual({ kind: "hours", hours: 0, minutes: 1 });
  });

  it("is today on the event's day once it has started, passed the day after", () => {
    expect(left("2026-10-10", "09:00", "2026-10-10T01:00:00Z")).toEqual({ kind: "today" });
    expect(left("2026-10-10", "09:00", "2026-10-10T10:00:00Z")).toEqual({ kind: "today" });
    expect(left("2026-10-10", undefined, "2026-10-10T05:00:00Z")).toEqual({ kind: "today" });
    expect(left("2026-10-10", "09:00", "2026-10-10T16:00:00Z")).toEqual({ kind: "passed" });
    expect(left("2026-10-10", undefined, "2026-10-10T16:00:00Z")).toEqual({ kind: "passed" });
  });

  it("turns the day at 16:00 UTC", () => {
    expect(left("2026-10-10", "23:00", "2026-10-09T15:59:00Z")).toEqual({ kind: "days", days: 1 });
    expect(left("2026-10-10", "23:00", "2026-10-09T16:30:00Z")).toEqual({ kind: "hours", hours: 22, minutes: 30 });
  });

  it("is null for a date it cannot read", () => {
    expect(left("2026-13-45", undefined, "1970-01-01T00:00:00Z")).toBeNull();
  });
});

describe("in a zone of her own", () => {
  it("reads one date and hour where she lives", () => {
    const said = ["Asia/Hong_Kong", "Europe/London", "America/New_York"].map((name) => { zone.set(name); return left("2026-10-10", "09:00", "2026-10-10T00:30:00Z"); });
    expect(said).toEqual([{ kind: "hours", hours: 0, minutes: 30 }, { kind: "hours", hours: 7, minutes: 30 }, { kind: "days", days: 1 }]);
  });

  it("counts the hours that pass, on a day of 23 and on one of 25", () => {
    zone.set("Europe/London");
    // From midnight to noon, when the clocks go forward at one and when they go back at two.
    expect(left("2026-03-29", "12:00", "2026-03-29T00:00:00Z")).toEqual({ kind: "hours", hours: 11, minutes: 0 });
    expect(left("2026-10-25", "12:00", "2026-10-24T23:00:00Z")).toEqual({ kind: "hours", hours: 13, minutes: 0 });
    // Days are the calendar's, though these two are 47 hours and 49.
    expect(left("2026-03-30", "00:00", "2026-03-28T00:00:00Z")).toEqual({ kind: "days", days: 2 });
    expect(left("2026-10-26", "00:00", "2026-10-23T23:00:00Z")).toEqual({ kind: "days", days: 2 });
  });

  it("counts an hour that is left out on from before, and takes the first of one that comes twice", () => {
    zone.set("Europe/London");
    expect(left("2026-03-29", "01:30", "2026-03-29T00:30:00Z")).toEqual({ kind: "hours", hours: 1, minutes: 0 });
    expect(left("2026-10-25", "01:30", "2026-10-25T00:00:00Z")).toEqual({ kind: "hours", hours: 0, minutes: 30 });
    expect(left("2026-10-25", "01:30", "2026-10-25T01:00:00Z")).toEqual({ kind: "today" });
  });

  it("begins a day that has no midnight at its first hour", () => {
    // In Santiago the clocks go from 24:00 on the 5th to 01:00 on the 6th, which is 04:00 UTC.
    zone.set("America/Santiago");
    expect(left("2026-09-06", undefined, "2026-09-06T03:59:00Z")).toEqual({ kind: "days", days: 1 });
    expect(left("2026-09-06", undefined, "2026-09-06T04:00:00Z")).toEqual({ kind: "today" });
  });

  it("keeps the quarter of an hour of a zone that has one, in winter and in summer", () => {
    // Chatham is 12:45 ahead of UTC, and 13:45 from 27 September 2026 at 02:45.
    zone.set("Pacific/Chatham");
    expect(left("2026-07-01", "09:00", "2026-06-30T19:15:00Z")).toEqual({ kind: "hours", hours: 1, minutes: 0 });
    expect(left("2026-12-01", "09:00", "2026-11-30T18:15:00Z")).toEqual({ kind: "hours", hours: 1, minutes: 0 });
    expect(left("2026-09-27", "04:00", "2026-09-26T13:45:00Z")).toEqual({ kind: "hours", hours: 0, minutes: 30 });
    expect([left("2026-12-02", "09:00", "2026-12-01T10:14:00Z"), left("2026-12-02", "00:30", "2026-12-01T10:15:00Z")]).toEqual([{ kind: "days", days: 1 }, { kind: "hours", hours: 0, minutes: 30 }]);
  });
});
