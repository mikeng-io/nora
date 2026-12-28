import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { at, press } from "./inTest";
import type { Column } from "./DataTable";

type Row = { id: string; name: string; size: number | null; day: string; note?: string; page?: string };
const FILES: Row[] = [
  { id: "f3", name: "Timetable 10", size: 900, day: "Today", page: "/panel/files/f3" },
  { id: "f1", name: "Timetable 9", size: null, day: "Today", page: "/panel/files/f1" },
  { id: "f2", name: "album", size: 12_000, day: "Yesterday", page: "/panel/files/f2" },
];
const COLUMNS: Column<Row>[] = [
  { id: "day", name: "When", cell: (r) => r.day },
  { id: "name", name: "File", cell: (r) => r.name, names: true, by: (r) => r.name },
  { id: "size", name: "KB", cell: (r) => r.size ?? "Not known", number: true, by: (r) => r.size },
  { id: "note", name: "For you", cell: (r) => r.note, rare: true },
];
let root: Root | undefined, box: HTMLElement;
const scrolled = vi.fn();
beforeEach(() => { scrolled.mockClear(); Element.prototype.scrollIntoView = scrolled; });
afterEach(async () => { await act(async () => root?.unmount()); root = undefined; });

async function shows(more: object = { rows: FILES }, { phone = false, search = {} }: { phone?: boolean; search?: Record<string, string> } = {}) {
  const { onPhone } = await import("../shell/phone");
  onPhone.set(phone);
  at.search = search;
  at.went.length = 0;
  if (root) await act(async () => root!.unmount());
  document.body.replaceChildren((box = document.createElement("div")));
  root = createRoot(box);
  await again(more);
}
/** The same table with something else, as when what is typed above it changes. Two of them are two on one page. */
async function again(...tables: object[]) {
  const { DataTable } = await import("./DataTable"), Any = DataTable as unknown as (all: Record<string, unknown>) => ReactNode;
  await act(async () => root!.render(tables.map((more, i) => <Any key={i} label="Files" columns={COLUMNS} id={(r: Row) => r.id} to={(r: Row) => r.page} short={(r: Row) => ({ says: r.day, value: r.size })} {...more} />)));
}
const names = () => [...box.querySelectorAll("tbody th[scope=row]")].map((th) => th.textContent), headings = () => [...box.querySelectorAll("thead th")];
const by = (name: string) => headings().find((th) => th.textContent === name)!;
const many = Array.from({ length: 60 }, (_, i): Row => ({ id: `f${i}`, name: `File ${i + 1}`, size: i, day: "Today", page: `/panel/files/f${i}` }));
const pages = () => [...box.querySelectorAll("nav button")] as HTMLButtonElement[];

test("it is a table by itself: named, with a heading for each column and one for each row", async () => {
  await shows();
  const table = box.querySelector("table")!;
  expect([table.caption!.textContent, headings().map((th) => [th.tagName, th.getAttribute("scope"), th.textContent])]).toEqual(["Files", [["TH", "col", "When"], ["TH", "col", "File"], ["TH", "col", "KB"]]]);
  expect(names()).toEqual(["Timetable 10", "Timetable 9", "album"]);
  // By the elements that a table is made of a screen reader names the column of each cell. A role that says so again, or takes it away, is a fault.
  expect(table.querySelectorAll("[role], [aria-hidden] th")).toHaveLength(0);
});

test("a column is ordered by a button in its heading: a number from the largest, a name by its number, and what is not known last", async () => {
  await shows();
  await press(by("KB").querySelector("button"));
  expect([names(), by("KB").getAttribute("aria-sort"), at.search.sort]).toEqual([["album", "Timetable 10", "Timetable 9"], "descending", "-size"]);
  await press(by("KB").querySelector("button"));
  expect([names(), by("KB").getAttribute("aria-sort")]).toEqual([["Timetable 10", "album", "Timetable 9"], "ascending"]);
  await press(by("KB").querySelector("button"));
  expect([names()[0], by("KB").getAttribute("aria-sort"), at.search.sort]).toEqual(["Timetable 10", null, undefined]);
  await press(by("File").querySelector("button"));
  expect(names()).toEqual(["album", "Timetable 9", "Timetable 10"]);
  expect(by("When").querySelector("button")).toBeNull();
});

test("what is read in parts is ordered by nothing here, for the largest would be the largest of one part", async () => {
  const turned: number[] = [];
  await shows({ part: { rows: FILES, page: 2, more: true, onPage: (to: number) => turned.push(to) } }, { search: { sort: "-size" } });
  expect([box.querySelectorAll("thead button").length, names()]).toEqual([0, ["Timetable 10", "Timetable 9", "album"]]);
  expect([pages().map((b) => b.textContent), box.querySelector("nav span")!.textContent]).toEqual([["Newer", "Older"], "26 to 28"]);
  for (const b of pages()) await press(b);
  expect(turned).toEqual([1, 3]);
});

test("of one that is here whole 25 rows are shown, the page is in the address, and ordered otherwise it begins again", async () => {
  await shows({ rows: many });
  expect([names().length, pages().map((b) => [b.textContent, b.getAttribute("aria-disabled")]), box.querySelector("nav span")!.textContent]).toEqual([25, [["Back", "true"], ["Next", "false"]], "1 to 25 of 60"]);
  await press(pages()[1]);
  expect([at.search.page, names()[0]]).toEqual([2, "File 26"]);
  await press(by("KB").querySelector("button"));
  expect([at.search.page, names()[0]]).toEqual([undefined, "File 60"]);
  // An address from before some of them were deleted leads to the last page there is.
  await shows({ rows: many }, { search: { page: "9" } });
  expect(names()).toHaveLength(10);
  await shows();
  expect(box.querySelector("nav")).toBeNull();
});

test("a row has one link, to its page, and pressed anywhere it leads there; what else is in it is pressed by itself", async () => {
  const went = () => at.went.splice(0);
  await shows({ rows: FILES.map((r) => (r.id === "f1" ? { ...r, page: undefined } : r.id === "f2" ? { ...r, note: "Look" } : r)), columns: COLUMNS.map((c) => (c.id === "note" ? { ...c, cell: (r: Row) => r.note && <button type="button">{r.note}</button> } : c)) });
  const rows = [...box.querySelectorAll("tbody tr")], links = rows.map((r) => [...r.querySelectorAll("a")].map((a) => a.getAttribute("href")));
  expect(links).toEqual([["/panel/files/f3"], [], ["/panel/files/f2"]]);
  const cell = rows[0]!.querySelector("td")!, pressed = (on: Element, how: MouseEventInit = {}) => act(async () => { on.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ...how })); });
  await pressed(cell);
  expect(went()).toEqual(["/panel/files/f3"]);
  await pressed(rows[1]!.querySelector("td")!);
  await pressed(rows[2]!.querySelector("button")!);
  // With a key or another button it is the browser's, which knows what to do with a link alone.
  for (const how of [{ metaKey: true }, { ctrlKey: true }, { shiftKey: true }, { button: 1 }]) await pressed(cell, how);
  for (const role of ["switch", "combobox"]) { const own = cell.appendChild(document.createElement("span")); own.setAttribute("role", role); await pressed(own); own.remove(); }
  const label = cell.appendChild(document.createElement("label")); await pressed(label); label.remove();
  const taken = cell.appendChild(document.createElement("span")); taken.addEventListener("click", (e) => e.preventDefault()); await pressed(taken); taken.remove();
  expect(went()).toEqual([]);
  // To choose text in a row is no press on it.
  getSelection()!.selectAllChildren(cell);
  await pressed(cell);
  getSelection()!.removeAllRanges();
  expect(went()).toEqual([]);
});

test("a column that is empty in every row in sight isn't there, and an empty cell says that it doesn't apply", async () => {
  await shows();
  expect(headings().map((th) => th.textContent)).not.toContain("For you");
  await shows({ rows: FILES.map((r) => (r.id === "f1" ? { ...r, note: "Look at it" } : r)) });
  expect([...box.querySelectorAll("tbody td:last-child")].map((td) => td.textContent)).toEqual(["Doesn't apply", "Look at it", "Doesn't apply"]);
});

test("what rows have in common heads them, while they stand as they came", async () => {
  await shows({ rows: FILES, group: (r: Row) => ({ id: r.day, name: r.day }) });
  const heads = () => [...box.querySelectorAll("th[scope=rowgroup]")].map((th) => [th.textContent, th.closest("tbody")!.querySelectorAll("th[scope=row]").length]);
  expect(heads()).toEqual([["Today", 2], ["Yesterday", 1]]);
  await press(by("KB").querySelector("button"));
  expect(heads()).toEqual([]);
});

test.each([false, true])("a row may belong to no group, and a page that begins inside one begins with its heading again (on a phone: %s)", async (phone) => {
  const heads = () => [...box.querySelectorAll(phone ? ".cp-part h2" : "th[scope=rowgroup]")].map((h) => h.textContent);
  const group = (r: Row) => (r.size! < 10 ? null : { id: "big", name: "Big ones" });
  await shows({ rows: many, group }, { phone });
  expect(heads()).toEqual(["Big ones"]);
  await shows({ rows: many, group }, { phone, search: { page: "2" } });
  expect([heads(), box.querySelector(phone ? ".cp-entry [data-slot=item-title]" : "tbody th[scope=row]")!.textContent]).toEqual([["Big ones"], "File 26"]);
});

test("what narrows it stands above it with one way to clear it, and how many are left is said", async () => {
  let cleared = 0;
  const filters = { controls: <button type="button">Kind</button>, chosen: 1, onClear: () => { cleared++; } };
  await shows({ rows: FILES.slice(0, 2), filters });
  const clear = () => [...document.querySelectorAll("button")].filter((b) => b.textContent === "Clear filters");
  expect([box.querySelector("[role=status]")!.textContent, clear()]).toEqual(["2 match", [expect.anything()]]);
  await press(clear()[0]);
  expect(cleared).toBe(1);
  await shows({ rows: [], filters, empty: "No file yet" });
  expect([box.querySelector("table"), box.textContent!.includes("No file yet"), clear().length]).toEqual([null, false, 1]);
  await shows({ rows: [], filters: { ...filters, chosen: 0 }, empty: "No file yet" });
  expect([box.textContent!.includes("No file yet"), clear().length]).toEqual([true, 0]);
});

test("on a phone it is a list: each row its name, one line and how it stands, with all that orders it behind one button", async () => {
  await shows({ rows: FILES.map((r) => (r.id === "f1" ? { ...r, page: undefined } : r)) }, { phone: true });
  expect([box.querySelector("table"), box.querySelector("ul")!.getAttribute("aria-label")]).toEqual([null, "Files"]);
  expect([...box.querySelectorAll("li")].map((li) => [li.querySelector("a")?.getAttribute("href"), li.textContent])).toEqual([["/panel/files/f3", "Timetable 10Today900"], [undefined, "Timetable 9Today"], ["/panel/files/f2", "albumYesterday12000"]]);
  expect([...box.querySelectorAll(".cp-find button")].map((b) => b.textContent)).toEqual(["Order"]);
  // One without a page of its own opens all of its columns from below.
  await press(box.querySelectorAll("li")[1]!.querySelector("button"));
  expect(document.querySelector(".cp-below")!.textContent).toContain("KBNot known");
});

test("a zero is something: it stands in its cell, keeps its column and is told on a phone", async () => {
  const none = FILES.map((r) => ({ ...r, size: 0 })), columns = COLUMNS.map((c) => (c.id === "size" ? { ...c, rare: true } : c));
  await shows({ rows: none, columns });
  expect([headings().map((th) => th.textContent), [...box.querySelectorAll("tbody td:last-child")].map((td) => td.textContent)]).toEqual([["When", "File", "KB"], ["0", "0", "0"]]);
  await shows({ rows: none.map(({ page: _, ...r }) => r) }, { phone: true });
  expect(box.querySelector("li .cp-worth")!.textContent).toBe("0");
  await press(box.querySelector("li button"));
  expect(document.querySelector(".cp-below")!.textContent).toContain("KB0");
});

test("what is no number and what is empty stand last like what is not known, whichever way round", async () => {
  const rows = [NaN, 5, null, 0, 9].map((size, i): Row => ({ id: `f${i}`, name: ["b", "", "c", "a", "d"][i]!, size, day: "Today" }));
  await shows({ rows, columns: COLUMNS.map((c) => (c.id === "size" ? { ...c, cell: (r: Row) => String(r.size) } : c)) });
  const sizes = () => [...box.querySelectorAll("tbody td[data-number]")].map((td) => td.textContent);
  await press(by("KB").querySelector("button"));
  expect([sizes().slice(0, 3), new Set(sizes().slice(3))]).toEqual([["9", "5", "0"], new Set(["NaN", "null"])]);
  await press(by("KB").querySelector("button"));
  expect([sizes().slice(0, 3), new Set(sizes().slice(3))]).toEqual([["0", "5", "9"], new Set(["NaN", "null"])]);
  await press(by("File").querySelector("button"));
  expect(names()).toEqual(["a", "b", "c", "d", ""]);
});

test("a search without a match says what was sought and has one way to clear it, which clears the filters too where there are any", async () => {
  const cleared: string[] = [], find = { label: "Find a file", value: "zzz", onFind: (to: string) => cleared.push(`find ${to}`) }, filters = { controls: null, chosen: 1, onClear: () => cleared.push("filters") };
  const ways = () => [...box.querySelectorAll("button")].filter((b) => b.textContent!.startsWith("Clear"));
  await shows({ rows: [], find });
  expect([box.querySelector(".cp-empty p")!.textContent, ways().map((b) => b.textContent)]).toEqual(["Nothing matches “zzz”.", ["Clear the search"]]);
  await press(ways()[0]);
  expect(cleared.splice(0)).toEqual(["find "]);
  for (const phone of [false, true]) {
    await shows({ rows: [], find, filters }, { phone });
    expect([box.querySelector(".cp-empty p")!.textContent, ways().map((b) => b.textContent)]).toEqual(["Nothing matches “zzz” with these filters.", ["Clear all"]]);
    await press(ways()[0]);
    expect(cleared.splice(0)).toEqual(["find ", "filters"]);
  }
});

test("each of two tables on a page opens its own from below", async () => {
  const filters = { controls: null, chosen: 0, onClear: () => {} }, rows = FILES.map(({ page: _, ...r }) => r);
  await shows({ rows: [] }, { phone: true });
  await again({ rows, filters, alone: true }, { rows, filters, alone: true });
  const open = () => [...document.querySelectorAll(".cp-below")].filter((x) => !x.hasAttribute("data-closed"));
  await press([...box.querySelectorAll("button")].filter((b) => b.textContent === "Filters and order")[1]);
  expect(open()).toHaveLength(1);
  // The same thing is a row of both.
  await shows({ rows: [] }, { phone: true });
  await again({ rows, alone: true }, { rows, alone: true });
  await press(box.querySelectorAll("ul")[1]!.querySelector("li button"));
  expect(open()).toHaveLength(1);
});

test("one of two tables begins at its first page once it is ordered or narrowed otherwise, and stays there", async () => {
  const third = async () => { await press(pages()[1]); await press(pages()[1]); expect(names()[0]).toMatch(/^File (51|10)$/); };
  await shows({ rows: many, alone: true });
  await third();
  // Its address stays, so it brings its own top into sight.
  expect(scrolled).toHaveBeenCalledTimes(2);
  await press(by("KB").querySelector("button"));
  expect([names()[0], at.search]).toEqual(["File 60", {}]);
  await third();
  const find = { label: "Find a file", value: "file", onFind: () => {} };
  await again({ rows: many, alone: true, find });
  expect(names()[0]).toBe("File 60");
  await again({ rows: many, alone: true });
  expect(names()[0]).toBe("File 60");
});

test("what is typed above a table and held by the page itself begins it at its first page too", async () => {
  await shows({ rows: many }, { search: { page: "3" } });
  expect(names()[0]).toBe("File 51");
  await again({ rows: many, find: { label: "Find a file", value: "file", onFind: () => {} } });
  expect([names()[0], at.search.page]).toEqual(["File 1", undefined]);
});

test("without a column that is marked for it the first one heads the row", async () => {
  await shows({ rows: FILES, columns: COLUMNS.map(({ names: _, ...c }) => c) });
  expect([...box.querySelectorAll("tbody th[scope=row]")].map((th) => [th.textContent, th.querySelector("a")?.getAttribute("href")])[0]).toEqual(["Today", "/panel/files/f3"]);
});

test("that it is read again is told of all it holds, also of nothing", async () => {
  for (const rows of [FILES, []]) { await shows({ rows, busy: true, empty: "No file yet" }); expect(box.querySelector("[aria-busy=true]")!.textContent).toContain(rows.length ? "album" : "No file yet"); }
});

test("the button on a phone is called after what it holds", async () => {
  const filters = { controls: null, chosen: 1, onClear: () => {} }, name = () => box.querySelector(".cp-find button")!.textContent;
  await shows({ rows: FILES }, { phone: true });
  expect(name()).toBe("Order");
  await shows({ rows: FILES, filters }, { phone: true, search: { sort: "-size" } });
  expect(name()).toBe("Filters and order (2)");
  await shows({ rows: FILES, filters, columns: COLUMNS.map(({ by: _, ...c }) => c) }, { phone: true });
  expect(name()).toBe("Filters (1)");
});

test("the table draws in the words that all parts share and none of any one part, for pages outside of the panel have it too", () => {
  const seen = new Set<string>(), here = import.meta.dirname;
  const read = (file: string) => {
    if (seen.has(file)) return;
    seen.add(file);
    // What is imported for its type alone is gone once it is built.
    for (const [, from] of readFileSync(join(here, file), "utf8").matchAll(/^import (?!type )[^;]*?from "(\.\.?\/[^"]+)";$/gm)) {
      const next = join(file, "..", from!), found = [".tsx", ".ts", "/index.ts"].map((end) => next + end).find((at) => existsSync(join(here, at)));
      if (found && !found.startsWith("..")) read(found);
    }
  };
  read("DataTable.tsx");
  expect([...seen].filter((file) => file.startsWith("words/")).sort()).toEqual(["words/common.ts", "words/in-each.ts", "words/shared.ts"]);
});
