import { expect, test } from "vitest";
import { poseFromTie } from "./poses";
import { onward, type Pose } from "./strands";

const along = ({ line: [a, b, c, d] }: Pose) => Array.from({ length: 101 }, (_, i) => {
  const u = i / 100, v = 1 - u;
  return [0, 1].map((k) => v ** 3 * a![k]! + 3 * v * v * u * b![k]! + 3 * v * u * u * c![k]! + u ** 3 * d![k]!) as [number, number];
});

test("on a phone the ribbon leaves the drawing past the edge and comes back below the words", () => {
  for (const [y, under] of [[290, 610], [380, 700], [300, 760]] as const) {
    const pose = poseFromTie([290, y], under, { left: 0, top: 0, width: 390, height: 844 });
    expect(pose.line[0]).toEqual([290, y]);
    const back = along(pose).slice(50).filter(([x]) => x > 0 && x < 390 * 0.85);
    expect(back.length).toBeGreaterThan(5);
    expect(Math.min(...back.map(([, at]) => at)) - pose.wide[1]).toBeGreaterThan(under);
  }
});

test("from a thread that hangs at the left it goes on straight down before it turns", () => {
  const [from, next] = poseFromTie([328, 560], 0, { left: 268, top: 0, width: 1012, height: 860 }).line;
  expect([from, next![0], next![1] > 560]).toEqual([[328, 560], 328, true]);
});

test("on its way to another tie the ribbon eases as a whole, and once there it stays on it while that moves", () => {
  const box = { left: 0, top: 0, width: 1000, height: 800 }, [flower, stitch] = [document.createElement("i"), document.createElement("i")];
  const at = (x: number, y: number, on: Element) => ({ ...poseFromTie([x, y], 0, box), on });
  const to = at(100, 500, stitch), begins = ({ line: [at] }: Pose) => at;
  let now = onward(at(100, 300, flower), to, 0.1);
  expect(begins(now)).toEqual([100, 320]);
  for (let i = 0; i < 100; i++) now = onward(now, to, 0.1);
  const moved = at(60, 440, stitch), next = onward(now, moved, 0.1);
  expect(begins(next)).toEqual([60, 440]);
  // Only its beginning: the rest follows.
  expect(next.line[3]).not.toEqual(moved.line[3]);
});
