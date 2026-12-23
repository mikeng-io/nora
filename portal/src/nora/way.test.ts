import { expect, test } from "vitest";
import { course, drawn, turned, type Station } from "./way";

const hooks = [[30, 0], [230, 0], [430, 2], [30, 200], [230, 200], [430, 200], [30, 400]].map(([x, y]) => ({ x: x!, y: y! }));
const numbers = (d: string) => d.match(/-?[\d.]+/g)!.map(Number);

test("one thread reaches what hangs in rows by going there and back", () => {
  expect(turned(hooks).map((p) => [p.x, p.way])).toEqual([[30, "right"], [230, "right"], [430, "right"], [430, "left"], [230, "left"], [30, "left"], [30, "right"]]);
  expect(turned([])).toEqual([]);
});

test("where it turns back it goes round outside of the words, on the side it was going to", () => {
  const round = (from: number, to: number) => numbers(drawn(turned(hooks).slice(from, to), { left: -14, right: 580 }).split("C").slice(1).join(" "));
  expect([Math.max(...round(2, 4)), Math.min(...round(5, 7))]).toEqual([580, -14]);
  // Along a row it stays between what it carries.
  expect([Math.min(...round(0, 3).filter((_, i) => i % 2 === 0)), Math.max(...round(0, 3))]).toEqual([80, 430]);
});

test("beside the words it runs straight down, and without anything to run through there is none", () => {
  const down = (y: number) => ({ x: -14, y, way: "down" as const });
  expect(numbers(drawn([down(100), down(400)], { left: -14, right: 580 }))).toEqual([-14, 100, -14, 280, -14, 220, -14, 400]);
  expect(drawn([], { left: 0, right: 0 })).toBe("");
});

/** The page as a phone or a wider window lays it out, with so many groups. What is said below each stands from edge to edge, as the longest line may. */
function laidOut(count: number, wide: number, tall: (i: number) => number) {
  const across = wide > 520 ? 3 : 2, gap = wide > 520 ? 24 : 20, cell = (wide - gap * (across - 1)) / across, words: Station[] = [], hung: Station[] = [];
  const box = (on: Station["on"], left: number, top: number, width: number, height: number): Station => ({ on, left, top, width, height });
  const stacked = wide < 540, head = box("hail", 0, 0, wide, stacked ? 470 : 260), heading = box("past", 0, head.height + 72, wide, 32);
  words.push(stacked ? box("past", 0, 268, wide, 202) : box("past", 260, 0, wide - 260, 260), heading);
  let top = heading.top + 68;
  const list = top;
  for (let row = 0; row * across < count; row++) {
    const those = Array.from({ length: Math.min(across, count - row * across) }, (_, i) => tall(row * across + i)), deep = Math.max(...those);
    those.forEach((height, i) => { const left = i * (cell + gap); hung.push(box("hook", left, top, cell, 94 + height + 36)); words.push(box("past", left, top + 94, cell, height)); });
    top += 94 + deep + 36;
  }
  const learned = box("past", 0, top + 72, wide, 400), end = learned.top + 472, cards = stacked ? [box("end", 21, end + 20, 40, 40), box("end", 21, end + 116, 40, 40)] : [box("end", 21, end + 20, 40, 40), box("end", wide / 2 + 29, end + 20, 40, 40)];
  words.push(learned);
  return { stations: [head, box("clasp", -28, 0, 260, 260), heading, box("hung", 0, list, wide, top - list), ...hung, learned, ...cards], words, hung };
}
/** Points along the path, close enough together that no letter fits between two of them. */
function along(d: string): [number, number][] {
  const out: [number, number][] = [];
  let at: [number, number] = [0, 0], handle = at;
  for (const [, kind, rest] of d.matchAll(/([MCSV])([^MCSV]*)/g)) {
    const v = numbers(rest!);
    if (kind === "M") { out.push((at = handle = [v[0]!, v[1]!])); continue; }
    const first: [number, number] = kind === "C" ? [v.shift()!, v.shift()!] : kind === "S" ? [2 * at[0] - handle[0], 2 * at[1] - handle[1]] : at;
    const [second, to]: [number, number][] = kind === "V" ? [[at[0], v[0]!], [at[0], v[0]!]] : [[v[0]!, v[1]!], [v[2]!, v[3]!]];
    for (let i = 1; i <= 400; i++) { const t = i / 400, u = 1 - t; out.push([0, 1].map((k) => u ** 3 * at[k]! + 3 * u * u * t * first[k]! + 3 * u * t * t * second![k]! + t ** 3 * to![k]!) as [number, number]); }
    [at, handle] = [to!, second!];
  }
  return out;
}

test.each([1, 2, 3, 4, 5, 6, 7, 8, 9])("with %i groups the thread runs through every knot and through no words", (count) => {
  for (const wide of [288, 328, 358, 520, 568, 700, 896]) for (const tall of [() => 22, () => 120, (i: number) => (i % 2 ? 22 : 120), (i: number) => (i % 2 ? 120 : 22)]) {
    const { stations, words, hung } = laidOut(count, wide, tall), edge = { left: wide < 540 ? -8 : -14, right: wide + (wide < 540 ? 8 : 14) }, path = along(drawn(course(stations, edge), edge));
    const crossed = words.filter((w) => path.some(([x, y]) => x > w.left - 1 && x < w.left + w.width + 1 && y > w.top && y < w.top + w.height));
    expect({ wide, crossed }).toEqual({ wide, crossed: [] });
    expect(hung.every((h) => path.some(([x, y]) => Math.hypot(x - h.left - 32, y - h.top + 1) < 0.5))).toBe(true);
    // Nor does it leave the page, on which a phone would then move sideways.
    expect([Math.min(...path.map(([x]) => x)) >= edge.left - 0.1, Math.max(...path.map(([x]) => x)) <= edge.right + 0.1]).toEqual([true, true]);
  }
});
