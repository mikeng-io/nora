import { expect, test } from "vitest";
import { drawn, turned } from "./way";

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
