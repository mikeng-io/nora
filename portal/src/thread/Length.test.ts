import { expect, test } from "vitest";
import { moved, type Minutes } from "./Length";

const evening: Minutes = [19 * 60, 21 * 60], SIX = 6 * 60;

test("pulling one end leaves the other where it is, in quarters of an hour", () => {
  expect(moved(evening, "to", 50, SIX)).toEqual([1140, 1305]);
  expect(moved(evening, "from", -50, SIX)).toEqual([1095, 1260]);
});
test("the ends never meet or pass each other", () => {
  expect(moved(evening, "from", 600, SIX)).toEqual([1230, 1260]);
  expect(moved(evening, "to", -600, SIX)).toEqual([1140, 1170]);
});
test("the whole length keeps its length at either end of the day", () => {
  expect(moved(evening, "both", 600, SIX)).toEqual([1320, 1440]);
  expect(moved(evening, "both", -6000, SIX)).toEqual([360, 480]);
});
