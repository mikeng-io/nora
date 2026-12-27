import { expect, test } from "vitest";
import { makeWords, type Room } from "./words";

const WIDE: Room = { w: 2.4, low: -1.2, high: 1.2, aside: null }, TALL: Room = { w: 1.2, low: -2, high: 2.2, aside: [0.4, 1.4] };
/** Chance that is the same each time. */
const luck = () => { let seed = 7; return () => (seed = (seed * 16_807) % 2_147_483_647) / 2_147_483_647; };
const words = () => makeWords((text) => ({ wide: text.length * 0.7 }), luck());
const pass = (w: ReturnType<typeof words>, seconds: number) => { for (let k = 0; k < seconds * 60; k++) w.step(1 / 60); };

test.each([["wide", WIDE], ["tall", TALL]])("on a %s page every word is in sight, beside her and beside the others", (_, room) => {
  const w = words();
  w.seek(["dinner", "Wednesday", "who's coming", "Harbour Lane", "eight seats", "8 pm"], room);
  expect(w.out.length).toBeGreaterThanOrEqual(5);
  for (const o of w.out) {
    expect(Math.abs(o.x) + o.wide / 2).toBeLessThanOrEqual(room.w);
    expect(o.y - o.tall / 2).toBeGreaterThanOrEqual(room.low);
    expect(o.y + o.tall / 2).toBeLessThanOrEqual(room.high);
    if (room.aside) expect(o.x + o.wide / 2 > room.aside[0] && o.y + o.tall / 2 > room.aside[1]).toBe(false);
    // The flower itself reaches about 1 from the middle.
    expect(Math.hypot(Math.max(0, Math.abs(o.x) - o.wide / 2), Math.max(0, Math.abs(o.y) - o.tall / 2))).toBeGreaterThanOrEqual(1);
    for (const q of w.out) if (q !== o) expect(Math.abs(o.x - q.x) > (o.wide + q.wide) / 2 || Math.abs(o.y - q.y) > (o.tall + q.tall) / 2).toBe(true);
  }
});

test("a word as long as Nora may send is made to fit a phone", () => {
  const w = words();
  w.seek(["x".repeat(48)], { ...TALL, aside: null });
  expect(w.out.map((o) => o.wide <= 2 * TALL.w)).toEqual([true]);
});

test("she goes from word to word, and what she found stays until she says it", () => {
  const w = words(), been = new Set<string>();
  w.seek(["dinner", "Wednesday", "Theo"], WIDE);
  for (let k = 0; k < 240; k++) { w.step(1 / 60); if (w.now) been.add(w.now.text); }
  expect(been.size).toBe(3);
  w.found(["Theo", "Mei"], WIDE);
  pass(w, 3);
  expect([w.out.map((o) => o.text).sort(), w.answered]).toEqual([["Mei", "Theo"], true]);
  w.take();
  expect(w.answered).toBe(false);
  pass(w, 2);
  expect(w.out).toEqual([]);
});

test("a look that came to nothing leaves no word standing", () => {
  const w = words();
  w.seek(["rain"], WIDE);
  pass(w, 1);
  w.drop();
  expect(w.now).toBeNull();
  pass(w, 2);
  expect(w.out).toEqual([]);
});
