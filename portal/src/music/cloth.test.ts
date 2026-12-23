import { expect, test } from "vitest";
import { cloth, THREADS } from "./cloth";

/** How many crossings each path covers: a line covers one more than its length, less the .6 its ends are drawn in. */
const crossings = (path: string) => [...path.matchAll(/[vh]([\d.]+)/g)].reduce((sum, [, long]) => sum + Math.round(Number(long) + 0.6), 0);
const names = Array.from({ length: 200 }, (_, i) => `Song ${i}\nSomebody ${i % 7}`);

test("a song is the same cloth each time, and songs are told apart", () => {
  expect(cloth("Ditto\nNewJeans")).toEqual(cloth("Ditto\nNewJeans"));
  expect(new Set(names.map((n) => JSON.stringify(cloth(n)))).size).toBeGreaterThan(150);
});

test("at every crossing one thread lies on top, and never the same one all across", () => {
  for (const name of names) {
    const { warp, second, weft } = cloth(name), over = crossings(warp) + crossings(second);
    expect(over + crossings(weft), name).toBe(THREADS * THREADS);
    expect(over / THREADS ** 2, name).toBeGreaterThan(0.25);
    expect(over / THREADS ** 2, name).toBeLessThan(0.75);
  }
});
