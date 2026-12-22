import { expect, test } from "vitest";
import { daylight, sunAt } from "./sun";

const HK: [number, number] = [114.16, 22.28];
const deg = (r: number) => (r * 180) / Math.PI;

// Hong Kong at the December solstice: noon near 12:22, the sun 44° up in the south.
test("the sun stands where the almanac puts it", () => {
  const noon = sunAt(Date.parse("2026-12-20T12:22:00+08:00"), HK);
  expect(deg(noon.altitude)).toBeCloseTo(44.3, 0);
  expect(deg(noon.azimuth)).toBeGreaterThan(178);
  expect(deg(noon.azimuth)).toBeLessThan(182);
});

test("it is dark before dawn, and the afternoon sun is in the west", () => {
  expect(daylight(sunAt(Date.parse("2026-12-20T05:30:00+08:00"), HK))).toBe(0);
  expect(deg(sunAt(Date.parse("2026-12-20T16:30:00+08:00"), HK).azimuth)).toBeGreaterThan(230);
});
