import { expect, test } from "vitest";
import { clock, dayLabel } from "./time";

test("a day of another year is said with its year, and one of this year without", () => {
  const now = new Date(2027, 0, 20, 12), day = (y: number, m: number) => new Date(y, m, 5, 9);
  expect([clock(day(2027, 0).toISOString(), now), clock(day(2026, 0).toISOString(), now)]).toEqual([expect.not.stringContaining("2027"), expect.stringContaining("2026")]);
  expect([dayLabel(day(2027, 0).getTime(), now), dayLabel(day(2026, 0).getTime(), now)]).toEqual([expect.not.stringContaining("2027"), expect.stringContaining("2026")]);
});
