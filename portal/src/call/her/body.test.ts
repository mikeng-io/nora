import { expect, test } from "vitest";
import { makeBody, type Weights } from "./body";
import { bandsOf, BANDS, makeEar, SIZE } from "./ear";
import { GESTURES, meantBy, RIGHT, type GestureName } from "./gestures";
import type { Mood } from "./conduct";

const all = (mood: Mood): Weights => ({ awake: 0, listening: 0, thinking: 0, speaking: 0, [mood]: 1 });
const tone = (hz: number, rate: number, loud = 0.4) => Float32Array.from({ length: SIZE }, (_, i) => loud * Math.sin((2 * Math.PI * hz * i) / rate));
const highest = (bands: Float32Array) => bands.indexOf(Math.max(...bands));

test("a tone is heard in the band it belongs to, whatever the rate of the device, and silence in none", () => {
  const out = new Float32Array(BANDS), at = (hz: number, rate: number) => highest(bandsOf(tone(hz, rate), rate, out));
  expect(at(200, 48_000)).toBeLessThan(at(800, 48_000));
  expect(at(800, 48_000)).toBeLessThan(at(4_000, 48_000));
  expect(Math.abs(at(800, 48_000) - at(800, 24_000))).toBeLessThanOrEqual(1);
  expect(Math.max(...bandsOf(new Float32Array(SIZE), 48_000, out))).toBe(0);
});

test("her petals move with a voice, and not without one", () => {
  const moved = (loud: number) => {
    const ear = makeEar(), body = makeBody(ear), raw = new Float32Array(BANDS), seen: number[] = [];
    body.still = true;
    for (let k = 0; k < 420; k++) {
      ear.tick(loud ? bandsOf(tone(1_300, 48_000, loud * (k % 24 < 12 ? 1 : 0)), 48_000, raw) : null);
      body.step(1 / 60, k / 60, all("speaking"), "speaking", 0);
      if (k > 240) seen.push(body.open[RIGHT]!);
    }
    return Math.max(...seen) - Math.min(...seen);
  };
  expect(moved(0.4)).toBeGreaterThan(moved(0) * 2);
});

test("every gesture moves her, ends by itself, and leaves her whole", () => {
  for (const name of Object.keys(GESTURES) as GestureName[]) {
    const body = makeBody(makeEar());
    let most = 0;
    const step = (k: number) => body.step(1 / 60, k / 60, all("speaking"), "speaking", 0);
    for (let k = 0; k < 240; k++) step(k);
    const was = [...body.open, ...body.arm, ...body.shift, ...body.turn];
    body.gesture(name, 1);
    for (let k = 240; k < 240 + GESTURES[name].long * 60 + 4; k++) {
      step(k);
      const now = [...body.open, ...body.arm, ...body.shift, ...body.turn];
      expect(now.every(Number.isFinite)).toBe(true);
      most = Math.max(most, ...now.map((v, i) => Math.abs(v - was[i]!)));
    }
    expect([name, most > 0.1, body.doing]).toEqual([name, true, null]);
  }
});

test("the petal nearest to the word she is at reaches for it", () => {
  const body = makeBody(makeEar());
  body.at = [1.5, 0.2];
  for (let k = 0; k < 240; k++) body.step(1 / 60, k / 60, all("thinking"), "thinking", 1);
  expect(body.toward).toBe(RIGHT);
  expect(body.arm[RIGHT * 3 + 1]).toBeGreaterThan(0.15);
});

test("still, she makes no gesture, neither asked for nor by herself", () => {
  const body = makeBody(makeEar());
  body.still = true;
  body.gesture("wave");
  for (let k = 0; k < 900; k++) { body.step(1 / 60, k / 60, all("awake"), "awake", 0); expect(body.doing).toBeNull(); }
});

test("words ask for a gesture in both of her languages, from a place in the line on", () => {
  expect([meantBy("Hello there, I don't know"), meantBy("多謝你，我唔知")].map((all) => all.map((g) => g.name))).toEqual([["wave", "shrug"], ["bow", "shrug"]]);
  expect(meantBy("Hello there", 5)).toEqual([]);
});
