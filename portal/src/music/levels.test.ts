import { expect, test } from "vitest";
import { BANDS, levels, levelsAt, RATE } from "./levels";

const RATE_OF_SOUND = 22_050;
const tone = (hz: number, seconds: number) => Float32Array.from({ length: seconds * RATE_OF_SOUND }, (_, i) => Math.sin((2 * Math.PI * hz * i) / RATE_OF_SOUND));
/** A quarter of every band's own tone in turn, so that each has had a loud moment to be measured against. */
const scale = () => { const parts = BANDS.map((hz) => tone(hz, 1)); const all = new Float32Array(parts.length * RATE_OF_SOUND); parts.forEach((p, i) => all.set(p, i * RATE_OF_SOUND)); return all; };

test("while a note sounds, its own band is the loudest", () => {
  const all = levels(scale(), RATE_OF_SOUND), now = new Float32Array(BANDS.length);
  const loudest = BANDS.map((_, i) => (levelsAt(all, i + 0.5, now), now.indexOf(Math.max(...now))));
  expect(loudest).toEqual(BANDS.map((_, i) => i));
});

test("silence, and a moment past the end, are nothing", () => {
  const all = levels(new Float32Array(RATE_OF_SOUND), RATE_OF_SOUND), now = new Float32Array(BANDS.length).fill(1);
  expect(all).toHaveLength(RATE * BANDS.length);
  levelsAt(all, 0.5, now);
  expect(Math.max(...now)).toBe(0);
  levelsAt(levels(tone(60, 1), RATE_OF_SOUND), 9, now);
  expect(Math.max(...now)).toBe(0);
});
