import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";
import { sheet } from "./testSheet";

// Imported, it would be empty here: no style is loaded in a test.
const read = (file: string) => readFileSync(join(import.meta.dirname, file), "utf8"), css = read("styles.css");
/** What is loaded with the control panel alone. */
const panel = sheet(join(import.meta.dirname, "panel/panel.css")) + read("status/status.css");
const code = readdirSync(import.meta.dirname, { recursive: true, encoding: "utf8" }).filter((f) => /\.tsx?$/.test(f) && !f.includes(".test.") && !f.startsWith("ui/")).map((f) => readFileSync(join(import.meta.dirname, f), "utf8")).join("\n");

/** Every rule outside of a condition, as its selectors and what it sets. */
function rules(text: string): { of: string[]; sets: string }[] {
  const all: { of: string[]; sets: string }[] = [], plain = text.replace(/\/\*[\s\S]*?\*\//g, "");
  let depth = 0, from = 0, of = "";
  for (let i = 0; i < plain.length; i++) {
    if (plain[i] === "{" && depth++ === 0) { of = plain.slice(from, i).trim(); from = i + 1; }
    if (plain[i] === "}" && --depth === 0) { if (!of.startsWith("@")) all.push({ of: of.split(/,(?![^()]*\))/).map((s) => s.trim()), sets: plain.slice(from, i) }); from = i + 1; }
  }
  return all;
}
/** The names that are laid out by themselves, once for each rule that does it. */
const laid = (text: string) => rules(text).filter(({ sets }) => /(^|[;\s])(display|position)\s*:/.test(sets)).flatMap(({ of }) => [...new Set(of.filter((s) => /^\.[\w-]+$/.test(s)))]);
/** Those that are laid out more than once, each time as if nobody else had them. */
const shared = (text: string) => [...new Set(laid(text).filter((name, i, all) => all.indexOf(name) !== i))];

test("outside of a condition no plain name is laid out twice, for every page shares this sheet and the later rule would undo the first", () => {
  expect(shared(".key { position: absolute; } .page .key { display: grid; } @media print { .key { display: none; } } .key:hover { display: flex; } .key { gap: 4px; }")).toEqual([]);
  expect(shared(".key { position: absolute; } :is(.list, .key, .row) b { display: flex; } b:not(.list, .key, .row) { display: flex; }")).toEqual([]);
  expect(shared(".key { position: absolute; } .list, .key { display: flex; }")).toEqual([".key"]);
  expect(rules(css).length).toBeGreaterThan(500);
  expect(shared(css)).toEqual([]);
  expect(shared(css + panel)).toEqual([]);
});

test("the question about faces is a row in the page, not an overlay, and is not seen beside another window", () => {
  expect(rules(css).find(({ of }) => of.includes(".faceask"))?.sets).not.toMatch(/position\s*:\s*(sticky|fixed)/);
  expect(rules(css).find(({ of }) => of.includes(".faceask[data-under]"))?.sets).toContain("visibility: hidden");
});

test("the menu's button on a phone is a layer of its own as the menu changes the page, and only then, for a named layer takes the frost from the glass inside", () => {
  const names = [...css.matchAll(/([^{}\n]*\.rail) \{[^}]*view-transition-name: (\w+)/g)].map(([, of, name]) => [of!.trim(), name]);
  expect(names).toEqual([[".rail", "rail"], [".rail", "none"], [":root:active-view-transition-type(menu) .rail", "rail"]]);
});

test("the menu on a phone is moved by the browser alone, and ends unseen, which the change of page waits for", () => {
  expect(css).toMatch(/\.rail \.lg-menu-card\[data-phase=leaving\] \{ animation: menu-out [^;]* both; \}/);
  const moves = [...css.matchAll(/@keyframes menu-(?:in|out) \{ (?:from|to) \{ ([^}]*)\} \}/g)].map(([, sets]) => [...sets!.matchAll(/([\w-]+):/g)].map((m) => m[1]));
  expect(moves).toEqual([["opacity", "transform"], ["opacity", "transform"]]);
  expect(css).toMatch(/@keyframes menu-out \{ to \{ opacity: 0;/);
  expect(css).toMatch(/\.rail \.lg-menu-card\[data-phase=open\] \{ animation: menu-in /);
  // What the library sets anew for each frame has no say while it does.
  const held = (of: string) => [...css.split(`.rail .lg-menu-card[data-morphing] ${of} {`)[1]!.split("}")[0]!.matchAll(/([\w-]+): [^;]*!important/g)].map((m) => m[1]);
  expect(held(".lg-menu-surface.lg-glass")).toEqual(["--lg-landed", "width", "height", "transform", "border-radius", "opacity"]);
  expect(held(".lg-menu-content")).toEqual(["transform", "opacity", "filter", "clip-path"]);
});

test("no rule on the screen looks through all of the page from its top, for then whatever is added anywhere has all of it styled anew", () => {
  const paper = css.indexOf("@media print"), found = [...css.replace(/\/\*[\s\S]*?\*\//g, (c) => " ".repeat(c.length)).matchAll(/(?::root|html|body)(?:\[[^\]]*\])*:has\((?!\s*>)/g)].map((m) => m.index);
  // On paper nothing is added any more, and there it is used.
  expect([found.filter((at) => at < paper), found.length > 0]).toEqual([[], true]);
});

test("what says that a part was not ready for paper is hidden on the screen, and nowhere else", () => {
  expect(css).toMatch(/@media screen \{ \.late \{ display: none; \} \}/);
  expect(rules(css).filter(({ of }) => of.some((s) => s.includes(".late")))).toEqual([]);
});

test("a name that a script gives something for a while is not laid out as if it were a thing of its own", () => {
  const given = [...code.matchAll(/classList\.(?:add|toggle)\("([\w-]+)"/g)].map((m) => `.${m[1]}`);
  expect(given).toContain(".under");
  expect(laid(css).filter((name) => given.includes(name))).toEqual([]);
});

// The official set in src/ui is left out of these names: src/ui/ui.css makes the rules for its own.
test("a name that a component gives has a rule, so that one which goes with a page it came with is missed", () => {
  const given = [...new Set([...code.matchAll(/className="([^"]+)"/g)].flatMap((m) => m[1]!.split(" ")))];
  expect(given.length).toBeGreaterThan(300);
  // These two are only names.
  expect(given.filter((name) => !new RegExp(`\\.${name}(?![\\w-])`).test(css + panel)).sort()).toEqual(["settings"]);
});

test("what Nora says of her waiting ends its lines where the chat does, like all else in it", () => {
  const held = rules(css).filter(({ of }) => of.some((x) => /\.(stepword|working|bub|m|log|talkin)(?![\w-])/.test(x))).filter(({ sets }) => /white-space:\s*(pre|nowrap)\s*(;|$|\})/.test(sets));
  expect(held.map(({ of }) => of.join())).toEqual([]);
  // One that is a whole sentence may stand for long, so it is still also where nothing else moves but this.
  expect([...css.matchAll(/([^{}\n]*\.stepword[^{}]*)\{[^}]*animation: fades/g)].map(([, of]) => of!.trim())).toEqual([".stepword:has(> span)"]);
});
