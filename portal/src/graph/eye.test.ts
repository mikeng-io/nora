import { expect, test } from "vitest";
import { dayAt, holding, see, toward, type Eye } from "./eye";

const far: Eye = { t: 0, day: 36, high: 470, deep: 56, yaw: 0.86, tilt: 0.5, far: 1_000, x: 700, y: 700 };
const near: Eye = { ...far, t: -20, day: 900, yaw: 0, tilt: 0.34, far: 1_900 };

test("the day under a point of the page is the day that is drawn there", () => {
  for (const eye of [far, near]) for (const day of [-0.4, 0, 0.3]) for (const [y, z] of [[0, 0], [0.5, 3]] as const) {
    const t = eye.t + day;
    expect(dayAt(eye, see(eye, t, y, z)[0], y, z)).toBeCloseTo(t, 6);
  }
});

test("a day held under the hand stays there, however near the eye comes", () => {
  const held = holding(near, -12, 420);
  expect(see(held, -12, 0, 0)[0]).toBeCloseTo(420, 4);
});

test("the way from one eye to another begins at the one and ends at the other", () => {
  for (const [by, end] of [[0, far], [1, near]] as const) {
    const at = toward(far, near, by);
    for (const k of Object.keys(end) as (keyof Eye)[]) expect(at[k]).toBeCloseTo(end[k], 6);
  }
});
