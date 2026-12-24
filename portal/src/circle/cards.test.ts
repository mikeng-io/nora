import { expect, test } from "vitest";
import { arrange, meet, mostOf, sideBySide, type Box, type Card } from "./cards";

const free = { left: 0, top: 50, right: 390, bottom: 420 };
const face = (x: number, y: number): Box => ({ x, y, w: 46, h: 46 });
const card = (own: Box, w = 90, more: Partial<Card> = {}): Card => ({ x: own.x, y: own.y, w, h: 20, gap: 23, own: [own], sure: false, was: true, ...more });

test("a card stands under its face, over it where that is taken, and not at all where both are", () => {
  const [a, under, over] = [face(200, 200), face(210, 240), face(190, 160)];
  expect(arrange([card(a)], [a], free)[0]).toMatchObject({ over: false, shift: 0 });
  expect(arrange([card(a)], [a, under], free)[0]).toMatchObject({ over: true });
  expect(arrange([card(a)], [a, under, over], free)).toEqual([null]);
  // What is looked at has its words in any case.
  expect(arrange([card(a, 90, { sure: true })], [a, under, over], free)[0]).not.toBeNull();
});

test("a card is never cut off by the edge of the map, nor under what lies over it, and none is there for a face that is out of view", () => {
  const [left, right, low, gone] = [face(12, 200), face(380, 200), face(200, 400), face(-30, 200)];
  const [l, r, up, none] = arrange([card(left), card(right), card(low), card(gone)], [left, right, low, gone], free);
  expect([l!.box.x - 45, r!.box.x + 45]).toEqual([6, 384]);
  expect(up).toMatchObject({ over: true });
  expect(none).toBeNull();
});

test("however many people are close, no card covers a face or another card", () => {
  // Always the same crowd, so that a failure can be looked at.
  let seed = 7;
  const any = (to: number) => ((seed = (seed * 16_807) % 2_147_483_647) / 2_147_483_647) * to;
  for (let crowd = 0; crowd < 200; crowd++) {
    const faces = Array.from({ length: 8 }, () => face(20 + any(350), 80 + any(320)));
    const placed = arrange(faces.map((f) => card(f, 40 + any(120))), faces, free);
    const boxes = placed.flatMap((p) => p?.box ?? []);
    placed.forEach((p, i) => p && expect(faces.some((f, n) => n !== i && meet(f, p.box))).toBe(false));
    boxes.forEach((a, i) => expect(boxes.slice(i + 1).some((b) => meet(a, b))).toBe(false));
  }
});

test("pictures that would cover each other stand in one row inside the map, also where only a third joins two", () => {
  const units = [[100, 200], [150, 205], [125, 200], [300, 200]].map(([x, y], i) => ({ ids: [String(i)], x: x!, y: y!, w: 46 }));
  const at = new Map(sideBySide(units, 46, free).map((u) => [u.ids[0], u.x]));
  expect([at.get("2")! - at.get("0")!, at.get("1")! - at.get("2")!, at.get("3")]).toEqual([46, 46, 300]);
  const edge = sideBySide([[370, 200], [380, 200]].map(([x, y], i) => ({ ids: [String(i)], x: x!, y: y!, w: 46 })), 46, free);
  expect(Math.max(...edge.map((u) => u.x + 23))).toBe(390);
});

test("the first view has most people in it: a few far off are left out only where the rest is seen from much nearer then", () => {
  // Each stands at a distance, and the ground is as near as the farthest allows.
  const zoom = (some: readonly number[]) => 16 - Math.log2(1 + Math.max(...some)), farthest = (some: readonly number[]) => Math.max(...some);
  const first = (all: number[]) => mostOf(all, 13.2, zoom, farthest);
  expect(first([0, 1, 2, 2, 3, 3, 4, 90])).toEqual([0, 1, 2, 2, 3, 3, 4]);
  // Two homes apart are both shown, however near one of them could be seen.
  expect(first([0, 0, 0, 60, 60, 60])).toHaveLength(6);
  expect(first([0, 90])).toEqual([0, 90]);
  expect(first([])).toEqual([]);
});
