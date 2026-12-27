import { expect, test, vi } from "vitest";
import { at, button, choose, main, open, press, rows, sees } from "./inTest";

test("an empty page of a list that goes on is passed over", async () => {
  const sample = await import("../api/sample/panel"), { passes } = sample;
  vi.doMock("../api/sample/panel", () => ({ ...sample, passes: (narrowed: object, cursor: string | null) => (cursor === null ? { items: [], complete: true, next_cursor: "on" } : passes(narrowed, cursor === "on" ? null : cursor)) }));
  await open("activity", { until: ".cp-row" });
  expect(main().querySelectorAll(".cp-one").length).toBeGreaterThan(5);
});

test("a change says from what to what in the words of its setting, and by whom, or that it was done at the host", async () => {
  await open("activity");
  await choose("Kind", "Changes");
  await sees(() => expect(rows().map((r) => [r.querySelector(".cp-what")!.textContent, r.querySelectorAll(".soft:not(.small)")[1]!.textContent])).toEqual([
    ["Changed a setting: EffortLow to Medium", "by Ines"], ["Changed a setting: Quiet before she reflects1,800 seconds to 1,200 seconds", "by Ines"], ["Changed a setting: Voiceexample-voice to Default", "by Ines"],
    ["Changed a setting: Main modeltalker-small to talker-large", "by Ines"], ["Changed a setting: Speak without being askedDefault to On", "by Theo"], ["Changed a setting: Read social networksDefault to On", "by Theo"], ["Changed a setting: Model providerDefault to openrouter", "On her own machine"],
  ]));
});

test("Nora is asked to narrow what she did, and what was changed is narrowed here, for she has no filter for it", async () => {
  const asked: string[] = [], real = (url: URL) => { if (/passes|configuration-changes/.test(url.pathname)) asked.push(url.pathname.split("/").at(-1)! + url.search); return null; };
  await open("activity", { real, search: { kind: "reflection", group: "place-books", outcome: "done", day: "2026-12-27" } });
  expect(asked.sort()).toEqual(["configuration-changes", "passes?unit=place-books&kind=reflection&outcome=done&date=2026-12-27"]);
  // Who changed something is asked once for the filter alone. No setting belongs to a group and none is left as failed, so of either nothing is asked.
  asked.length = 0;
  await choose("Kind", "Changes");
  await sees(() => expect(main().querySelector(".cp-empty")).not.toBeNull());
  expect(asked).toEqual([]);
});

test("beyond the day that is asked for no older changes are read", async () => {
  const sample = await import("../api/sample/settings"), { changes } = sample, all = changes(), pages: (string | null)[] = [];
  const page = (items: unknown[], next_cursor: string | null) => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items, order: "at desc", complete: true, next_cursor } }));
  const { dateOfDay, calendarDay } = await import("../time"), day = dateOfDay(calendarDay(Date.parse(all[3]!.at)));
  await open("activity", { search: { kind: "change", day }, real: (url) => { if (!url.pathname.endsWith("configuration-changes")) return null; const at = url.searchParams.get("cursor"); pages.push(at); return at === null ? page(all.slice(0, 2), "two") : at === "two" ? page(all.slice(2, 6), "six") : page(all.slice(6), null); } });
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toContain("Changed a setting: Main modeltalker-small to talker-large"));
  expect([pages.includes("six"), button(main(), "Show earlier")]).toEqual([false, undefined]);
});

test("what she did and what was changed are one list, newest first, and nothing is missing where one of the two goes on", async () => {
  await open("activity");
  const times = () => rows().map((r) => Date.parse(r.querySelector("time")!.dateTime));
  const { passes, acts } = await import("../api/sample/panel"), { changes } = await import("../api/sample/settings"), first = passes({}, null).items.map((r) => Date.parse(r.began_at)), whole = [...first, ...[...acts({}, null).items, ...changes()].map((r) => Date.parse(r.at))];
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
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Changed a setting: Speak without being askedDefault to On", "Changed a setting: Read social networksDefault to On"]));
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
