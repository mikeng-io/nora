import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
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
  const [{ DataTable }, { onPhone }] = await Promise.all([import("./DataTable"), import("../shell/phone")]);
  const Any = DataTable as unknown as (all: Record<string, unknown>) => ReactNode;
  onPhone.set(phone);
  at.search = search;
  at.went.length = 0;
  if (root) await act(async () => root!.unmount());
  document.body.replaceChildren((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<Any label="Files" columns={COLUMNS} id={(r: Row) => r.id} to={(r: Row) => r.page} short={(r: Row) => ({ says: r.day, value: r.size })} {...more} />));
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
  expect([turned, scrolled.mock.calls.length]).toEqual([[1, 3], 2]);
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
  await shows({ rows: FILES.map((r) => (r.id === "f1" ? { ...r, page: undefined } : r.id === "f2" ? { ...r, note: "Look" } : r)), columns: COLUMNS.map((c) => (c.id === "note" ? { ...c, cell: (r: Row) => r.note && <button type="button">{r.note}</button> } : c)) });
  const rows = [...box.querySelectorAll("tbody tr")], links = rows.map((r) => [...r.querySelectorAll("a")].map((a) => a.getAttribute("href")));
  expect(links).toEqual([["/panel/files/f3"], [], ["/panel/files/f2"]]);
  const led: string[] = [];
  box.addEventListener("click", (e) => { const a = (e.target as Element).closest("a"); if (a) { e.preventDefault(); led.push(a.getAttribute("href")!); } });
  await press(rows[0]!.querySelector("td"));
  await press(rows[1]!.querySelector("td"));
  await press(rows[2]!.querySelector("button"));
  expect(led).toEqual(["/panel/files/f3"]);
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
  expect([...box.querySelectorAll(".cp-find button")].map((b) => b.textContent)).toEqual(["Filters"]);
  // One without a page of its own opens all of its columns from below.
  await press(box.querySelectorAll("li")[1]!.querySelector("button"));
  expect(document.querySelector(".cp-below")!.textContent).toContain("KBNot known");
});
