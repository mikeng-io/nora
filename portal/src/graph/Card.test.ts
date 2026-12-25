import { describe, expect, it } from "vitest";
import { clearOf } from "./Card";

const HEAD = { left: 250, top: 460, right: 620, bottom: 770 }, SIZE = [300, 160] as const;
const at = (left: number, top: number, least = 70, end = 1000) => clearOf(HEAD, [left, top], SIZE, end, least);

describe("the card beside a row", () => {
  it("stands beside its row where that is clear of the heading", () => {
    expect(at(700, 500)).toEqual([700, 500]);
    expect(at(300, 200)).toEqual([300, 200]);
    expect(clearOf(null, [300, 500], SIZE, 1000, 70)).toEqual([300, 500]);
  });
  it("goes above the heading, and beside it where there is no room above", () => {
    expect(at(300, 500)).toEqual([300, 290]);
    expect(at(300, 500, 400)).toEqual([630, 500]);
  });
  it("is not shown where it would lie on the heading wherever it stood", () => expect(at(300, 500, 400, 800)).toBeNull());
});
