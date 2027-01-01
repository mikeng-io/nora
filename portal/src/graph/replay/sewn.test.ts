import { expect, test } from "vitest";
import { broken } from "./sewn";

/** Every sign is as wide as the next. */
const brush = { measureText: (text: string) => ({ width: [...text].length }) as TextMetrics };
const set = (text: string) => broken(brush, text, 20);

test("words are set in few even lines, and no mark begins one", () => {
  expect(set("Dinner with the cousins, at the pier")).toEqual(["Dinner with the", "cousins, at the pier"]);
});
test("a word that is wider than a line goes on in the next, and marks without an end do too", () => {
  for (const text of ["a".repeat(70), "https://example.test/" + "path".repeat(12), "!".repeat(70)]) {
    const lines = set(text);
    expect(Math.max(...lines.map((l) => l.length))).toBeLessThanOrEqual(24);
    expect(lines.join("")).toBe(text);
  }
});
test("where nothing is said there is one empty line, and what is very long ends in dots", () => {
  expect([set(""), set("  \n ")]).toEqual([[""], [""]]);
  const long = set("many words ".repeat(60));
  expect([long.length, long.at(-1)!.at(-1)]).toEqual([8, "…"]);
});
