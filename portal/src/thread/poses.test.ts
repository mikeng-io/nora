import { expect, test } from "vitest";
import { poseAfter, poseBehind, poseBeside, poseCorner, poseFromTie } from "./poses";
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

/** How far the outermost threads go from the middle of the ribbon, in parts of its width. */
const OUT = 1.21;
const points = (pose: Pose) => along(pose).map(([x, y], i) => ({ x, y, out: OUT * (i < 50 ? pose.wide[0] + (pose.wide[1] - pose.wide[0]) * (i / 50) : pose.wide[1] + (pose.wide[2] - pose.wide[1]) * (i / 50 - 1)) }));

test("beside the list of threads the ribbon keeps clear of the rows and of the line above them", () => {
  for (const [left, width, height] of [[72, 748, 1100], [265, 1015, 860], [265, 1015, 700], [265, 1295, 1080], [265, 1880, 1300]] as const) {
    const box = { left, top: 0, width, height }, under = 330, inside = Math.min(960, width) - 64, words = left + (width - inside) / 2 + inside * 0.64 + 1;
    const seen = points(poseBeside(under, 60, box)).filter(({ x, y, out }) => x - out < left + width && y - out < height);
    expect(Math.min(...seen.map(({ x, out }) => x - out))).toBeGreaterThan(words);
    expect(Math.min(...seen.map(({ y }) => y))).toBeGreaterThan(under - 10);
  }
});

test("on the page of one thing the ribbon lies below the last words, or in what is free under the shorter column", () => {
  for (const [left, width, height, under] of [[0, 390, 844, 500], [0, 390, 844, 1400], [265, 1015, 860, 620], [265, 1295, 1080, 860]] as const) {
    const seen = points(poseAfter(under, { left, top: 0, width, height })).filter(({ x }) => x > left && x < left + width);
    expect(Math.min(...seen.map(({ y, out }) => y - out))).toBeGreaterThan(under);
  }
  const seen = points(poseAfter(400, { left: 265, top: 0, width: 1015, height: 860 }, 900)).filter(({ x, y, out }) => x > 265 && y - out < 860);
  expect(Math.min(...seen.map(({ y, out }) => y - out))).toBeGreaterThan(400);
  expect(Math.max(...seen.map(({ x, out }) => x + out))).toBeLessThan(900);
});

test("in the corner by a title the ribbon ends above the words below it, and behind a card it shows only at the sides and above", () => {
  for (const [left, width, height] of [[0, 390, 844], [72, 748, 1100], [265, 1015, 860], [265, 1295, 1080]] as const) {
    const box = { left, top: 0, width, height }, inside = (pose: Pose) => points(pose).filter(({ x }) => x > left && x < left + width);
    for (const low of [54, 68, 94]) expect(Math.max(...inside(poseCorner(low, box)).map(({ y, out }) => y + out))).toBeLessThan(low + 8);
    for (const [top, tall] of [[24, 252], [72, 144]] as const) expect(Math.max(...inside(poseBehind({ top, height: tall }, box)).map(({ y, out }) => y + out))).toBeLessThan(top + tall * 1.08);
  }
});
