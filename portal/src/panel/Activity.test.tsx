import { expect, test, vi } from "vitest";
import { at, button, choose, main, open, press, rows, sees } from "./inTest";

test("an empty page of a list that goes on is passed over", async () => {
  const sample = await import("../api/sample/panel"), { passes } = sample;
  vi.doMock("../api/sample/panel", () => ({ ...sample, passes: (narrowed: object, cursor: string | null) => (cursor === null ? { items: [], complete: true, next_cursor: "on" } : passes(narrowed, cursor === "on" ? null : cursor)) }));
  await open("activity", { until: ".cp-row" });
  expect(main().querySelectorAll(".cp-one").length).toBeGreaterThan(5);
});

test("a change of who looks after something names it", async () => {
  await open("activity");
  await choose("Kind", "Changes");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toContain("Theo now looks after Book circle"));
});

test("what she did and what was changed are one list, newest first, and nothing is missing where one of the two goes on", async () => {
  await open("activity");
  const times = () => rows().map((r) => Date.parse(r.querySelector("time")!.dateTime));
  const { passes, acts, changed } = await import("../api/sample/panel"), first = passes({}, null).items.map((r) => Date.parse(r.began_at)), whole = [...first, ...[...acts({}, null).items, ...changed({}, null).items].map((r) => Date.parse(r.at))];
  expect(times()).toEqual([...times()].sort((a, b) => b - a));
  // A change that is older than the last thing she did that was read waits until the rest was read too.
  const last = Math.min(...first);
  expect(times().length).toBe(whole.filter((at) => at >= last - 1_000).length);
  expect(times().length).toBeLessThan(whole.length);
  await press(button(main(), "Show earlier"));
  await sees(() => expect(times().length).toBeGreaterThan(whole.length));
  expect(times()).toEqual([...times()].sort((a, b) => b - a));
});

test("the list is narrowed in its address, so that it can be sent and the way back leads to it", async () => {
  await open("activity", { search: { outcome: "failed" } });
  await sees(() => expect(new Set(rows().map((r) => r.querySelector(".st")!.textContent))).toEqual(new Set(["Failed"])));
  expect([button(main(), "Failed only")!.getAttribute("aria-pressed"), main().querySelector("[role=combobox][aria-label=Result]")!.textContent]).toEqual(["true", expect.stringContaining("Result: Failed")]);
  await press(button(main(), "Clear filters"));
  await sees(() => expect(new Set(rows().map((r) => r.querySelector(".st")!.textContent)).size).toBeGreaterThan(3));
  expect(at.search).toEqual({});
  await choose("Kind", "Reflection");
  expect(at.search).toEqual({ kind: "reflection" });
});

test("choosing who changed something leaves the kind as it is and says what that leaves out", async () => {
  await open("activity");
  await choose("Changed by", "Theo");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Switched a page: PicturesOff to On", "Replaced a key: Google Maps", "Replaced a key: Google Maps"]));
  expect([main().querySelector("[role=combobox][aria-label=Kind]")!.textContent, main().querySelector(".note")!.textContent]).toEqual([expect.stringContaining("Kind: any"), "Only changes have a name beside them, so what she did herself is left out."]);
  await choose("Kind", "Answers");
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("Nothing matches these filters.Clear filters"));
}, 15_000);

test("a pass opened tells what woke her, models, tokens and tools, and no trace that leads nowhere", async () => {
  await open("activity");
  await press(rows()[0]);
  await sees(() => expect(main().querySelector(".cp-one .told")).not.toBeNull());
  expect([...main().querySelectorAll(".cp-one .told > div")].map((d) => d.textContent)).toEqual([
    "Woken byA message to her", "Took6.2 sec", "Modelstalker-large 2 calls, 14.1K in, 220 out", "ToolsPlaces", "What she sentSent",
  ]);
});

test("where there is no room for the filters one button has them, and it says how many are on", async () => {
  await open("activity", { search: { kind: "answer", outcome: "failed" } });
  const more = button(main(), "Filters (2)")!, rest = document.getElementById(more.getAttribute("aria-controls")!)!;
  expect([more.getAttribute("aria-expanded"), rest.hasAttribute("data-open"), rest.querySelectorAll("[role=combobox]").length]).toEqual(["false", false, 5]);
  await press(more);
  expect([more.getAttribute("aria-expanded"), rest.hasAttribute("data-open")]).toEqual(["true", true]);
});
