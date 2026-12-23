import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { checklistKey } from "../../../app/src/components/documents/checklist-state";
import { writtenBy } from "../conversation/unsent";
import type { Node } from "./blocks";
import { Drawn } from "./registry";
import { Reading } from "./shared";

let box: HTMLElement, root: Root;
const show = async (...parts: [string, object][]) => {
  await act(async () => root.render(<Reading value={{ id: "doc-1", blobs: [] }}>{parts.map(([type, props], i) => <Drawn key={i} of={{ type, props } as Node} />)}</Reading>));
  await act(async () => { await new Promise((r) => setTimeout(r)); });
};
const open = async () => { await act(async () => root?.unmount()); root = createRoot(box); };
const line = (title: string) => ({ title, tick: true });
const list = (...lines: string[]): [string, object] => ["List", { title: "Pack", rows: lines.map(line) }];
const boxes = () => [...box.querySelectorAll<HTMLInputElement>("input[type=checkbox]")];
const ticked = () => boxes().map((b) => b.checked);

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  writtenBy("p");
  document.body.append((box = document.createElement("div")));
  await open();
});
afterEach(async () => {
  await act(async () => root.unmount());
  writtenBy(null);
  localStorage.clear();
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("a list that gains a line keeps what was ticked, and the new line is not", async () => {
  await show(list("Towel", "Water", "Water"));
  await act(async () => boxes()[2]!.click());
  await open();
  await show(list("Hat", "Towel", "Water", "Water"));
  expect(ticked()).toEqual([false, false, false, true]);
});

test("ticks kept by position are taken over, also where two lists have one title", async () => {
  localStorage.setItem(`nora/p/${checklistKey("doc-1", "Pack", ["A", "B"])}`, "[1]");
  localStorage.setItem(`nora/p/${checklistKey("doc-1", "Pack", ["C", "D"])}`, "[0]");
  await show(list("A", "B"), list("C", "D"));
  expect(ticked()).toEqual([false, true, true, false]);
  expect(Object.keys(localStorage).filter((k) => k.includes("nora:check:"))).toEqual([]);
  await act(async () => boxes()[0]!.click());
  await open();
  await show(list("A", "B"), list("C", "D"));
  expect(ticked()).toEqual([true, true, true, false]);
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
