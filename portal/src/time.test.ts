import { afterEach, beforeAll, expect, test, vi } from "vitest";
import { learn, setLanguage } from "./i18n";
import { age, calendar, calendarDay, clock, dayHeading, dayLabel, dayOfDate, duration, hourMinute, onDay, weekdayOf, writtenDay } from "./time";
import { zone } from "./zone";

test("a list is parted by days that are named as near as they are, the day before the month and with the year when it is another", () => {
  const now = new Date(2026, 11, 23, 9), days = [[2026, 11, 23], [2026, 11, 22], [2026, 11, 20], [2026, 10, 3], [2025, 11, 23]].map(([y, m, d]) => new Date(y!, m!, d!, 21).getTime());
  const said = (l: Parameters<typeof setLanguage>[0]) => { setLanguage(l); return days.map((ms) => dayHeading(ms, now)); };
  expect(said("en")).toEqual(["Today", "Yesterday", "Sunday", "3 Nov", "23 Dec 2025"]);
  expect(clock(new Date(days[3]!).toISOString(), now)).toBe("3 Nov");
  expect(said("zh-Hant-HK")).toEqual(["今日", "昨日", "星期日", "11月3日", "2025年12月23日"]);
  expect(said("zh-Hans")).toEqual(["今天", "昨天", "星期日", "11月3日", "2025年12月23日"]);
});

test("a day of another year is said with its year, and one of this year without", () => {
  const now = new Date(2027, 0, 20, 12), day = (y: number, m: number) => new Date(y, m, 5, 9);
  expect([clock(day(2027, 0).toISOString(), now), clock(day(2026, 0).toISOString(), now)]).toEqual([expect.not.stringContaining("2027"), expect.stringContaining("2026")]);
  expect([dayLabel(day(2027, 0).getTime(), now), dayLabel(day(2026, 0).getTime(), now)]).toEqual([expect.not.stringContaining("2027"), expect.stringContaining("2026")]);
});

/** Where the reader's device may be: at home, on the day its clocks go back, a day behind, and a day ahead. */
const DEVICES = ["Asia/Hong_Kong", "Europe/London", "America/New_York", "Pacific/Kiritimati"];
const everywhere = (say: () => unknown[]) => DEVICES.map((device) => { vi.stubEnv("TZ", device); return say(); });
const home = zone.get();
beforeAll(async () => { await learn("zh-Hant-HK"); await learn("zh-Hans"); });
afterEach(() => { vi.unstubAllEnvs(); zone.set(home); setLanguage("en"); });

test("one moment is told by the group's own clock on every device", () => {
  setLanguage("en"); zone.set("Asia/Hong_Kong");
  const now = new Date("2026-10-25T12:00:00Z"), dinner = "2026-10-25T11:30:00Z", night = "2026-10-25T17:00:00Z", before = "2026-10-24T15:00:00Z";
  const said = everywhere(() => [clock(dinner, now), clock(night, now), clock("2026-10-01T20:00:00Z", now), hourMinute(Date.parse(before)), weekdayOf(Date.parse(before), true), dayLabel(Date.parse(night), now), calendar.instant("2026-10-25", "19:30") === Date.parse(dinner)]);
  expect(said).toEqual(DEVICES.map(() => ["19:30", "Mon 01:00", "2 Oct", "23:00", "Saturday", "Monday", true]));
});

test("a list is parted where the group's day ends, and an age in days counts those days", () => {
  setLanguage("en"); zone.set("Asia/Hong_Kong");
  const now = new Date("2026-10-25T21:00:00Z");
  const said = everywhere(() => ["2026-10-25T16:00:00Z", "2026-10-25T15:59:00Z", "2026-10-24T16:00:00Z", "2026-10-24T15:59:00Z"].map((iso) => `${dayHeading(Date.parse(iso), now)}, ${age(iso, now)}`));
  // Twenty-nine hours are a day and a bit, and yet two days ago.
  expect(said).toEqual(DEVICES.map(() => ["Today, 5 hours ago", "Yesterday, 5 hours ago", "Yesterday, yesterday", "Saturday, 2 days ago"]));
});

test("the year turns when it does for the group", () => {
  setLanguage("en"); zone.set("Asia/Hong_Kong");
  const now = new Date("2026-12-31T16:30:00Z");
  const said = everywhere(() => [dayHeading(Date.parse("2026-12-31T15:00:00Z"), now), clock("2026-12-01T04:00:00Z", now), writtenDay("2027-01-02", false, now), writtenDay("2026-12-31", false, now)]);
  expect(said).toEqual(DEVICES.map(() => ["Yesterday", "1 Dec 2026", "2 January", "31 December 2026"]));
});

test("a day begins where the calendar says, though the one before had 23 hours or 25, or has no midnight", () => {
  const hours = (date: string) => (onDay(dayOfDate(date) + 1) - onDay(dayOfDate(date))) / 3_600_000;
  zone.set("Europe/London");
  expect(["2026-03-28", "2026-03-29", "2026-10-24", "2026-10-25"].map(hours)).toEqual([24, 23, 24, 25]);
  // Half past one is left out in spring, and comes twice in autumn.
  expect(["2026-03-29", "2026-10-25"].map((date) => new Date(calendar.instant(date, "01:30")).toISOString())).toEqual(["2026-03-29T01:30:00.000Z", "2026-10-25T00:30:00.000Z"]);
  for (const place of [...DEVICES, "America/Santiago", "Australia/Lord_Howe", "Asia/Kathmandu"]) {
    zone.set(place);
    const wrong = Array.from({ length: 400 }, (_, i) => dayOfDate("2026-01-01") + i).filter((day) => calendarDay(onDay(day)) !== day || calendarDay(onDay(day) - 1) !== day - 1);
    expect([place, wrong]).toEqual([place, []]);
  }
});

test.each([[20_000, "1 min"], [59 * 60_000, "59 min"], [60 * 60_000, "1 h"], [80 * 60_000 + 59_000, "1 h 20 min"], [24 * 3_600_000, "1 d"], [53.5 * 3_600_000, "2 d 5 h"]])("how long something has gone on is told short: %i ms", (ms, said) => {
  expect(duration(ms)).toBe(said);
});
