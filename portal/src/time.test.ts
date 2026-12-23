import { expect, test } from "vitest";
import { setLanguage } from "./i18n";
import { clock, dayHeading } from "./time";

test("a list is parted by days that are named as near as they are, the day before the month and with the year when it is another", () => {
  const now = new Date(2026, 11, 23, 9), days = [[2026, 11, 23], [2026, 11, 22], [2026, 11, 20], [2026, 10, 3], [2025, 11, 23]].map(([y, m, d]) => new Date(y!, m!, d!, 21).getTime());
  const said = (l: Parameters<typeof setLanguage>[0]) => { setLanguage(l); return days.map((ms) => dayHeading(ms, now)); };
  expect(said("en")).toEqual(["Today", "Yesterday", "Sunday", "3 Nov", "23 Dec 2025"]);
  expect(clock(new Date(days[3]!).toISOString(), now)).toBe("3 Nov");
  expect(said("zh-Hant-HK")).toEqual(["今日", "昨日", "星期日", "11月3日", "2025年12月23日"]);
  expect(said("zh-Hans")).toEqual(["今天", "昨天", "星期日", "11月3日", "2025年12月23日"]);
});
