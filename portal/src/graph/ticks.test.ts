import { expect, test } from "vitest";
import { firstOf, ticksOf, type Step } from "./ticks";

const noon = new Date(2026, 4, 13, 12).getTime();

test("days are named from the first of their month, their week or themselves, a step apart, and no more than there is room for", () => {
  const named = (step: Step) => ticksOf(firstOf(noon, step), step, 3, () => [0, 0]).map(({ d }) => [d.getMonth() + 1, d.getDate(), d.getHours()]);
  expect(named(30)).toEqual([[5, 1, 0], [6, 1, 0], [7, 1, 0]]);
  expect(named(7)).toEqual([[5, 11, 0], [5, 18, 0], [5, 25, 0]]);
  expect(named(0.25)).toEqual([[5, 13, 0], [5, 13, 6], [5, 13, 12]]);
});

test("looking for days ends, for an eye that sees none and for a time that is none", () => {
  let tried = 0;
  const nowhere = () => { if (++tried > 10_000) throw new Error("it goes on without end"); return "none" as const; };
  expect(ticksOf(firstOf(noon, 1), 1, 14, nowhere)).toEqual([]);
  expect(ticksOf(firstOf(NaN, 30), 30, 14, () => [0, 0])).toEqual([]);
});
