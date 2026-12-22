import { expect, test } from "vitest";
import { curve } from "./curve";

const bends = (d: string) => [...d.matchAll(/C([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)/g)].map((m) => m.slice(1).map(Number));

test("a chart's line passes through every value and says nothing higher or lower between two of them", () => {
  const points: [number, number][] = [[0, 10], [10, 10], [20, 90], [30, 40], [40, 40]];
  const all = bends(curve(points));
  expect(all.map((b) => b.slice(4))).toEqual(points.slice(1));
  all.forEach((b, i) => {
    const [low, high] = [points[i]![1], points[i + 1]![1]].sort((x, y) => x - y) as [number, number];
    for (const y of [b[1]!, b[3]!]) expect(y >= low && y <= high).toBe(true);
  });
});
