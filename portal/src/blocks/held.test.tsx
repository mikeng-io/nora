import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { checklistKey } from "../../../app/src/components/documents/checklist-state";
import { CardView } from "../cards/CardView";
import { writtenBy } from "../conversation/unsent";
import { parseBlocks, type Node } from "./blocks";
import { Drawn } from "./registry";
import { Past, Reading } from "./shared";
import { lineKeys } from "./ticks";

let box: HTMLElement, root: Root;
const show = async (...parts: [string, object][]) => {
  await act(async () => root.render(<Reading value={{ id: "doc-1", blobs: [] }}>{parts.map(([type, props], i) => <Drawn key={i} of={{ type, props } as Node} />)}</Reading>));
  await act(async () => { await new Promise((r) => setTimeout(r)); });
};
/** A whole document as it is read: what is ticked stands where its list does. */
const read = async (children: object[], past = false) => {
  const page = parseBlocks({ blocks: 1, root: { type: "Page", props: { title: "T" }, children } }, "document")!;
  await act(async () => root.render(<Past value={past}><Reading value={{ id: "doc-1", blobs: [] }}><Drawn of={page} /></Reading></Past>));
};
const cards = async (...messages: [string, object[]][]) => {
  await act(async () => root.render(<>{messages.map(([message, children]) => <CardView key={message} message={message} blobs={[]} spec={{ blocks: 1, root: { type: "Card", props: {}, children } }} />)}</>));
};
const open = async () => { await act(async () => root?.unmount()); root = createRoot(box); };
const line = (title: string) => ({ title, tick: true });
const list = (lines: string[], title?: string) => ({ type: "List", props: { ...(title && { title }), rows: lines.map(line) } });
const under = (title: string) => ({ type: "Section", props: { title } });
const boxes = () => [...box.querySelectorAll<HTMLInputElement>("input[type=checkbox]")];
const ticked = () => boxes().map((b) => b.checked);
const tick = (at: number) => act(async () => boxes()[at]!.click());
/** As a list's ticks were once kept: by position. */
const byPosition = (lines: string[], title: string | undefined, ticks: string) => localStorage.setItem(`nora/p/${checklistKey("doc-1", title, lines)}`, ticks);
const oldKeys = () => Object.keys(localStorage).filter((k) => k.includes("nora:check:"));

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  writtenBy("p");
  document.body.append((box = document.createElement("div")));
  await open();
});
afterEach(async () => {
  await act(async () => root.unmount());
  writtenBy(null);
  localStorage.clear();
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("a list that gains a line keeps what was ticked, and the new line is not", async () => {
  await read([list(["Towel", "Water", "Water"], "Pack")]);
  await tick(2);
  await open();
  await read([list(["Hat", "Towel", "Water", "Water"], "Pack")]);
  expect(ticked()).toEqual([false, false, false, true]);
});

test.each([
  ["two cards without a title", () => cards(["m1", [list(["Passport"])]], ["m2", [list(["Passport"])]])],
  ["two cards with one title", () => cards(["m1", [list(["Passport"], "Pack")]], ["m2", [list(["Passport"], "Pack")]])],
  ["two lists of one card", () => cards(["m1", [list(["Passport"]), list(["Passport"])]])],
  ["untitled lists under two headings", () => read([under("Ann"), list(["Passport"]), under("Ben"), list(["Passport"])])],
  ["two lists of one title", () => read([list(["Passport"], "Pack"), list(["Passport"], "Pack")])],
  ["two groups of one list", () => read([{ type: "List", props: { groups: ["Ann", "Ben"].map((title) => ({ title, rows: [line("Passport")] })) } }])],
])("a tick is that list's alone: %s", async (_, show) => {
  await show();
  await tick(0);
  expect(ticked()).toEqual([true, false]);
  await open();
  await show();
  expect(ticked()).toEqual([true, false]);
});

test.each([
  ["list", [under("Ann"), list(["Passport"]), under("Ben"), list(["Passport"])], [under("Ben"), list(["Passport"])]],
  ["group", [{ type: "List", props: { groups: ["Ann", "Ben"].map((title) => ({ title, rows: [line("Passport")] })) } }], [{ type: "List", props: { groups: [{ title: "Ben", rows: [line("Passport")] }] } }]],
])("a %s that is taken away leaves its tick to no other", async (_, before, after) => {
  await read(before);
  await tick(0);
  await open();
  await read(after);
  expect(ticked()).toEqual([false]);
});

/** A list under one heading with others, told from them by nothing but the words before it. */
const whose = (name: string, ...lines: string[]) => [{ type: "Text", props: { text: `${name}:` } }, list(lines.length ? lines : ["Passport"])];
const [ann, ben, cy] = [whose("Ann"), whose("Ben"), whose("Cy")];
const anns = whose("Ann", "Passport", "Charger");

test.each([
  ["one put before another", [ann], [cy, ann], [false, false]],
  ["a third put before two", [ann, ben], [cy, ann, ben], [false, false, false]],
  ["the first of two taken out", [ann, ben], [ben], [false]],
  ["two that change places", [ann, ben], [ben, ann], [false, false]],
  ["two with lines of their own that change places", [anns, ben], [ben, anns], [false, true, false]],
])("lists with one heading and title pass no tick to one another: %s", async (_, before, after, then) => {
  await read(before.flat());
  await tick(0);
  await open();
  await read(after.flat());
  expect(ticked()).toEqual(then);
});

type Line = { title?: string; who?: string; note?: string };
const rows = (...lines: Line[]) => lines.map((l) => ({ title: "Passport", tick: true, ...l }));
const bring = (...who: string[]) => [{ type: "List", props: { title: "Bring", rows: rows(...who.map((w) => ({ who: w }))) } }];
const noted = (...notes: string[]) => [{ type: "List", props: { rows: rows(...notes.map((note) => ({ note }))) } }];
const bags = (...notes: string[]) => [{ type: "List", props: { groups: notes.map((note) => ({ title: "Bag", note, rows: rows({}) })) } }];
const packs = (text: string) => [{ type: "Section", props: { title: "Pack", text } }, list(["Passport"])];

test.each([
  ["another is put first", bring("Ann", "Ben"), bring("Cy", "Ann", "Ben"), [false, true, false]],
  ["the ticked one is taken out", bring("Ann", "Ben"), bring("Ben"), [false]],
  ["two change places", bring("Ann", "Ben"), bring("Ben", "Ann"), [false, true]],
  ["it is given to another", bring("Ann"), bring("Ben"), [false]],
  ["two told apart by a note change places", noted("Ann's", "Ben's"), noted("Ben's", "Ann's"), [false, true]],
  ["a group of one name with another note is taken out", bags("Ann's", "Ben's"), bags("Ben's"), [false]],
  ["the heading says another's name", packs("Ann's"), packs("Ben's"), [false]],
])("a line's tick is its own when %s", async (_, before, after, then) => {
  await read(before);
  await tick(0);
  await open();
  await read(after);
  expect(ticked()).toEqual(then);
});

test("a tick kept by position is not taken over to words that the list has twice", async () => {
  byPosition(["Passport", "Passport", "Towel"], "Bring", "[0,2]");
  await read([{ type: "List", props: { title: "Bring", rows: rows({ who: "Ann" }, { who: "Ben" }, { title: "Towel" }) } }]);
  expect(ticked()).toEqual([false, false, true]);
});

test("a tick keeps those made meanwhile in another tab", async () => {
  await read([list(["A", "B", "C"])]);
  await tick(0);
  const key = Object.keys(localStorage).find((k) => k.includes("nora:ticks:"))!;
  localStorage.setItem(key, JSON.stringify([...JSON.parse(localStorage.getItem(key)!), lineKeys(["B"])[0]]));
  await tick(2);
  await open();
  await read([list(["A", "B", "C"])]);
  expect(ticked()).toEqual([true, true, true]);
});

test("a device that keeps nothing still shows what was ticked", async () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
  await read([list(["A", "B"])]);
  await tick(0);
  await tick(1);
  expect(ticked()).toEqual([true, true]);
});

test("ticks kept by position are taken over by the list they were made in", async () => {
  byPosition(["A", "B"], "Pack", "[1]");
  byPosition(["C", "D"], "Pack", "[0]");
  const lists = [list(["A", "B"], "Pack"), list(["C", "D"], "Pack")];
  await read(lists);
  expect([ticked(), oldKeys()]).toEqual([[false, true, true, false], []]);
  await tick(0);
  await open();
  await read(lists);
  expect(ticked()).toEqual([true, true, true, false]);
});

test("ticks that two lists had between them are taken over by neither", async () => {
  byPosition(["Passport"], undefined, "[0]");
  await read([under("Ann"), list(["Passport"]), under("Ben"), list(["Passport"])]);
  expect([ticked(), oldKeys()]).toEqual([[false, false], []]);
});

test("a tick forgets the lines the document no longer has, but not one made in an earlier version", async () => {
  const both = [list(["Milk", "Eggs"], "Buy")], eggs = [list(["Eggs"], "Buy")];
  await read(both);
  await tick(0);
  await open();
  await read(eggs, true);
  await tick(0);
  await open();
  await read(both);
  expect(ticked()).toEqual([true, true]);
  await open();
  await read(eggs);
  await tick(0);
  await open();
  await read(both);
  expect(ticked()).toEqual([false, false]);
});

test("who is not coming takes no seat", async () => {
  const rows = [{ title: "Ann", answer: "yes" }, { title: "Ben", answer: "no" }];
  await show(["List", { title: "Table", seats: 1, groups: [{ title: "One", rows }] }]);
  expect(box.textContent).toContain("1 of 1 seats");
  expect(box.querySelector(".danger")).toBeNull();
});

test("a loss is written before its currency, and a short figure is not broken", async () => {
  await show(
    ["Chart", { kind: "bar", unit: "HK$", caption: "c", data: [{ label: "a", value: -1200 }, { label: "b", value: 5 }] }],
    ["Figure", { label: "l", value: "−HK$1,200" }],
    ["Figure", { label: "l", value: "somewhere between the two" }],
  );
  expect(box.querySelector(".bk-bars .right")!.textContent).toBe("−HK$1,200");
  expect([...box.querySelectorAll(".bk-figure > b")].map((b) => b.hasAttribute("data-whole"))).toEqual([true, false]);
});

test("a table is named by a caption that stays when the table is scrolled, and its long cells wrap", async () => {
  await show(["Table", { caption: "Who does what", columns: ["Who", "What"], rows: [["Ann", "Cleans every window of the flat"]] }]);
  const table = box.querySelector("table")!;
  const scroller = box.querySelector(".bk-table")!;
  const named = document.getElementById(table.getAttribute("aria-labelledby")!)!;
  expect([named.textContent, scroller.contains(named)]).toEqual(["Who does what", false]);
  expect([...table.querySelectorAll("td")].map((td) => td.classList.contains("long"))).toEqual([false, true]);
});
