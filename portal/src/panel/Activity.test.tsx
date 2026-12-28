import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { at, button, choose, gone, main, open, press, rows, sees } from "./inTest";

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

test("Nora is asked to narrow what she did, and what was changed is narrowed here, for she has no filter for it", async () => {
  const asked: string[] = [], real = (url: URL) => { if (/passes|configuration-changes/.test(url.pathname)) asked.push(url.pathname.split("/").at(-1)! + url.search); return null; };
  await open("activity", { real, search: { kind: "reflection", group: "place-books", outcome: "done", day: "2026-12-27" } });
  expect(asked.sort()).toEqual(["configuration-changes", "passes?unit=place-books&kind=reflection&outcome=done&date=2026-12-27"]);
  // No setting belongs to a group, so none of them is among what was changed in this one.
  await gone();
  await open("activity", { real, search: { kind: "change", group: "place-books" } });
  expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Theo now looks after Book circle"]);
});

/** One page of what was changed, as Nora answers it. */
const page = (items: unknown[], next_cursor: string | null) => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items, order: "at desc", complete: true, next_cursor } }));
/** The changes of the sample. What it loaded is forgotten, for whether Nora herself is asked is decided as it loads. */
const made = async () => { const all = (await import("../api/sample/record")).changesMade(), { dateOfDay, calendarDay } = await import("../time"), days = all.map((c) => dateOfDay(calendarDay(Date.parse(c.at)))); vi.resetModules(); return { all, days }; };

test("beyond the day that is asked for no older changes are read", async () => {
  const { all, days } = await made(), day = days[5]!, pages: (string | null)[] = [];
  await open("activity", { search: { kind: "change", day }, real: (url) => { if (!url.pathname.endsWith("configuration-changes")) return null; const at = url.searchParams.get("cursor"); pages.push(at); return at === null ? page(all.slice(0, 2), "two") : at === "two" ? page(all.slice(2, 7), "seven") : page(all.slice(7), null); } });
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Added a room: #lifts"]));
  expect([pages.filter((at) => at !== null), button(main(), "Show earlier")]).toEqual([["two"], undefined]);
});

test("what she did and what was changed are one list, newest first, and nothing is missing where one of the two goes on", async () => {
  await open("activity");
  const times = () => rows().map((r) => Date.parse(r.querySelector("time")!.dateTime));
  const { passes, acts, changed } = await import("../api/sample/panel"), first = passes({}, null).items.map((r) => Date.parse(r.began_at)), whole = [...first, ...[...acts({}, null).items, ...changed(null).items].map((r) => Date.parse(r.at))];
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
    "Woken byA message to her", "Took6.2 sec", "Modelstalker-large 2 calls, 14.1K in, 220 out", "Toolsgraph_read", "What she sentSent",
  ]);
});

test("where there is no room for the filters one button has them, and it says how many are on", async () => {
  await open("activity", { search: { kind: "answer", outcome: "failed" } });
  const more = button(main(), "Filters (2)")!, rest = document.getElementById(more.getAttribute("aria-controls")!)!;
  expect([more.getAttribute("aria-expanded"), rest.hasAttribute("data-open"), rest.querySelectorAll("[role=combobox]").length]).toEqual(["false", false, 5]);
  await press(more);
  expect([more.getAttribute("aria-expanded"), rest.hasAttribute("data-open")]).toEqual(["true", true]);
});

test("a Nora without a route for her acts says of an empty list that nothing matches, and offers no such kind", async () => {
  await open("activity", { real: () => null, search: { kind: "act" } });
  // What the address asks for stays to be seen in the list.
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("Nothing matches these filters.Clear filters"));
  expect([main().querySelector(".unserved")!.textContent, main().querySelector("[role=combobox][aria-label=Kind]")!.textContent]).toEqual(["What she made, followed and liked can't be shown here yet.", expect.stringContaining("Kind: Acts")]);
  await press(button(main(), "Clear filters"));
  await press(main().querySelector("[role=combobox][aria-label=Kind]"));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["any", "Answers", "Reflection", "Wrote by herself", "Changes"]));
});

test("a Nora who did nothing yet says so also where a part has no route", async () => {
  await open("activity", { real: (url) => (/passes$|configuration-changes$/.test(url.pathname) ? page([], null) : null) });
  await sees(() => expect(main().querySelector(".cp-empty")).not.toBeNull());
});

test("everybody who changed something can be chosen, also who is named further back only", async () => {
  const { all } = await made(), asked: (string | null)[] = [];
  await open("activity", { search: { kind: "answer" }, real: (url) => { if (!url.pathname.endsWith("configuration-changes")) return null; const at = url.searchParams.get("cursor"); asked.push(at); return at === null ? page(all.slice(0, 2), "two") : at === "two" ? page(all.slice(2, 4), "four") : page(all.slice(4), null); } });
  await sees(() => expect(asked).toEqual([null]));
  await press(main().querySelector('[role=combobox][aria-label="Changed by"]'));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["anybody", "Ines", "RosalindFernandezMontgomeryWinterborough", "Theo"]));
  expect(asked).toEqual([null, "two", "four"]);
});

/** Whoever holds these on the instance, and nothing else anywhere. */
const only = (...actions: string[]) => (all: Place[]) => all.map((x) => ({ ...x, actions: (x.kind === "instance" ? actions : []) as never }));
const said = () => rows().map((r) => r.querySelector(".cp-what")!.textContent);

test("whoever may manage her connections alone is told what was changed of those, and by nothing that there is more", async () => {
  const asked: string[] = [], real = (url: URL) => { asked.push(url.pathname.split("/").at(-1)!); return null; };
  // An address that somebody with more was sent narrows by nothing that this one can't see.
  const { client } = await open("activity", { real, places: only("manage_credentials"), search: { kind: "answer", group: "place-books" } });
  expect(said()).toEqual(["Replaced a key: Google Maps", "Replaced a key: Google Maps"]);
  expect(asked.filter((path) => ["passes", "acts", "usage", "pass-counts", "settings", "prices", "doctrine-layers"].includes(path))).toEqual([]);
  // For her acts there is no address yet, so what was asked is seen by what is kept.
  expect(client.getQueryCache().getAll().filter((x) => ["passes", "acts"].includes(String(x.queryKey[2])) && x.state.status !== "pending")).toEqual([]);
  expect(main().querySelector(".top p")!.textContent).toBe("Who changed which connection, and how it ended.");
  expect([...main().querySelectorAll("[role=combobox]")].map((c) => c.getAttribute("aria-label"))).toEqual(["Result", "Day", "Changed by"]);
  expect([...main().querySelectorAll(".cp-heads span")].map((c) => c.textContent).filter(Boolean)).toEqual(["When", "What", "By", "Result"]);
  expect([main().querySelector(".unserved, .note"), main().querySelector(".cp-did")!.hasAttribute("data-short")]).toEqual([null, true]);
  // She never chooses to say nothing where something is changed.
  await press(main().querySelector("[role=combobox][aria-label=Result]"));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["any", "Done", "Failed"]));
  await gone();
  await open("activity", { real, places: only("manage_credentials"), search: { by: "person-theo" } });
  expect([said().length, main().querySelector(".note")]).toEqual([2, null]);
  await gone();
  await open("activity", { real: (url) => (url.pathname.endsWith("configuration-changes") ? page([], null) : null), places: only("manage_credentials") });
  expect(main().querySelector(".cp-empty p")!.textContent).toBe("Nobody has changed a connection yet. What is changed appears here by itself.");
});

test("whoever may manage her settings alone is told of no connection that was changed", async () => {
  await open("activity", { places: only("manage_settings"), search: { kind: "change" } });
  expect([said().length, said().filter((x) => x!.includes("key"))]).toEqual([6, []]);
});

test("once one of the two rights is gone the page stays, and what was read by that one is gone from it at once", async () => {
  let holds = ["manage_settings", "manage_credentials"];
  const { client } = await open("activity", { search: { kind: "change" }, places: (all) => only(...holds)(all) });
  expect(said()).toHaveLength(8);
  // Every answer takes its time now, so that what stands meanwhile is seen.
  (await import("../api/demo")).demo.answers.set("late");
  holds = ["manage_credentials"];
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(main().querySelector(".top p")!.textContent).toBe("Who changed which connection, and how it ended."));
  expect(said()).toEqual([]);
  await sees(() => expect(said()).toEqual(["Replaced a key: Google Maps", "Replaced a key: Google Maps"]));
  expect(client.getQueryCache().getAll().filter((x) => x.queryKey[2] === "changed").map((x) => x.queryKey[3])).toEqual(["connections"]);
});
