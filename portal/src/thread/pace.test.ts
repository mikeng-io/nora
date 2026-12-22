import { afterEach, expect, test, vi } from "vitest";
import { watch } from "./pace";

const solid = () => "solid" in document.documentElement.dataset;
afterEach(() => { delete document.documentElement.dataset.solid; });
const frames = (felt: (gap: number) => void, gap: number, n = 90) => { for (let i = 0; i < n; i++) felt(gap); };

test("a device that keeps up is asked for everything, and time spent away does not count against it", () => {
  const ease = vi.fn();
  const felt = watch(ease);
  frames(felt, 16);
  frames(felt, 5_000);
  expect(ease).not.toHaveBeenCalled();
  expect(solid()).toBe(false);
});

test("one that cannot has its glass made solid, and is asked for less and then for nothing", () => {
  const ease = vi.fn();
  const felt = watch(ease);
  frames(felt, 40, 400);
  expect(ease.mock.calls.flat()).toEqual([1, 2]);
  expect(solid()).toBe(true);
});
