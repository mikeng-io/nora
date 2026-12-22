import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";

// Imported, it would be empty here: no style is loaded in a test.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");

/** Every rule outside of a condition, as its selectors and what it sets. */
function rules(text: string): { of: string[]; sets: string }[] {
  const all: { of: string[]; sets: string }[] = [], plain = text.replace(/\/\*[\s\S]*?\*\//g, "");
  let depth = 0, from = 0, of = "";
  for (let i = 0; i < plain.length; i++) {
    if (plain[i] === "{" && depth++ === 0) { of = plain.slice(from, i).trim(); from = i + 1; }
    if (plain[i] === "}" && --depth === 0) { if (!of.startsWith("@")) all.push({ of: of.split(",").map((s) => s.trim()), sets: plain.slice(from, i) }); from = i + 1; }
  }
  return all;
}
/** The names that are laid out more than once, each time as if nobody else had them. */
const shared = (text: string) => {
  const laid = rules(text).filter(({ sets }) => /(^|[;\s])(display|position)\s*:/.test(sets)).flatMap(({ of }) => [...new Set(of.filter((s) => /^\.[\w-]+$/.test(s)))]);
  return [...new Set(laid.filter((name, i) => laid.indexOf(name) !== i))];
};

test("no style name belongs to two pages, for all of them share this one sheet and the later one would undo the other", () => {
  expect(shared(".key { position: absolute; } .page .key { display: grid; } @media print { .key { display: none; } } .key:hover { display: flex; } .key { gap: 4px; }")).toEqual([]);
  expect(shared(".key { position: absolute; } .list, .key { display: flex; }")).toEqual([".key"]);
  expect(rules(css).length).toBeGreaterThan(500);
  expect(shared(css)).toEqual([]);
});
