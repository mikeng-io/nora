import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { at, button, choose, gone, main, open, press, rows, said, sees } from "./inTest";

/** What each row says that happened, without what came of it. */
const names = () => rows().map((r) => r.querySelector("[data-names] :is(a, b)")!.textContent);
const headings = () => [...main().querySelectorAll(".dt thead th")].map((th) => th.textContent), cell = (row: Element | undefined, name: string) => said(row)[headings().indexOf(name)], filter = (name: string) => main().querySelector(`[role=combobox][aria-label="${name}"]`);

test("an empty page of a list that goes on is passed over", async () => {
  const sample = await import("../api/sample/panel"), { passes } = sample;
  vi.doMock("../api/sample/panel", () => ({ ...sample, passes: (narrowed: object, cursor: string | null) => (cursor === null ? { items: [], complete: true, next_cursor: "on" } : passes(narrowed, cursor === "on" ? null : cursor)) }));
  await open("audit-log", { until: ".dt tbody" });
  expect(rows().length).toBeGreaterThan(5);
});

test("a change of who looks after something names it", async () => {
  await open("audit-log");
  await choose("Kind", "Changes");
  await sees(() => expect(names()).toContain("Theo now looks after Book circle."));
});

test("Nora is asked to narrow what she did, and what was changed is narrowed here, for she has no filter for it", async () => {
  const asked: string[] = [], real = (url: URL) => { if (/passes|configuration-changes/.test(url.pathname)) asked.push(url.pathname.split("/").at(-1)! + url.search); return null; };
  await open("audit-log", { real, search: { kind: "reflection", group: "place-books", outcome: "done", day: "2026-12-27" } });
  expect(asked.sort()).toEqual(["configuration-changes", "passes?unit=place-books&kind=reflection&outcome=done&date=2026-12-27"]);
  // No setting belongs to a group, so none of them is among what was changed in this one.
  await gone();
  await open("audit-log", { real, search: { kind: "change", group: "place-books" } });
  expect(names()).toEqual(["Theo now looks after Book circle."]);
});

/** One page of what was changed, as Nora answers it. */
const page = (items: unknown[], next_cursor: string | null) => new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items, order: "at desc", complete: true, next_cursor } }));
/** The changes of the sample. What it loaded is forgotten, for whether Nora herself is asked is decided as it loads. */
const made = async () => { const all = (await import("../api/sample/record")).changesMade(), { dateOfDay, calendarDay } = await import("../time"), days = all.map((c) => dateOfDay(calendarDay(Date.parse(c.at)))); vi.resetModules(); return { all, days }; };

test("beyond the day that is asked for no older changes are read", async () => {
  const { all, days } = await made(), day = days[5]!, pages: (string | null)[] = [];
  await open("audit-log", { search: { kind: "change", day }, real: (url) => { if (!url.pathname.endsWith("configuration-changes")) return null; const at = url.searchParams.get("cursor"); pages.push(at); return at === null ? page(all.slice(0, 2), "two") : at === "two" ? page(all.slice(2, 7), "seven") : page(all.slice(7), null); } });
  await sees(() => expect(names()).toEqual(["Added a room: #lifts."]));
  expect([pages.filter((at) => at !== null), button(main(), "Older")]).toEqual([["two"], undefined]);
});

test("what she did and what was changed are one list, newest first, 25 to a page, and nothing is missing on any of them", async () => {
  const { passes, acts, changed } = await import("../api/sample/panel"), all = (read: (cursor: string | null) => { items: { at?: string; began_at?: string }[]; next_cursor: string | null }) => { const at: number[] = []; for (let cursor: string | null = null, first = true; first || cursor; first = false) { const page = read(cursor); at.push(...page.items.map((x) => Date.parse(x.at ?? x.began_at!))); cursor = page.next_cursor; } return at; };
  const whole = [...all((c) => passes({}, c)), ...all((c) => acts({}, c)), ...all((c) => changed(c))].sort((a, b) => b - a).map((ms) => Math.round(ms / 60_000)), seen: number[] = [], times = () => rows().map((r) => Math.round(Date.parse(r.querySelector("time")!.dateTime) / 60_000));
  await open("audit-log");
  for (let page = 1; ; page++) {
    await sees(() => expect(main().querySelector(".dt-pages span")!.textContent).toBe(`${25 * (page - 1) + 1} to ${Math.min(25 * page, whole.length)}`));
    seen.push(...times());
    const older = button(main(), "Older")!;
    if (older.getAttribute("aria-disabled") === "true") break;
    await press(older);
  }
  // The minute can turn between the two readings.
  expect(seen.map((at, i) => Math.abs(at - whole[i]!) <= 1)).toEqual(whole.map(() => true));
  expect(at.search.page).toBe(Math.ceil(whole.length / 25));
});

test("the list is narrowed in its address, so that it can be sent and the way back leads to it, and each thing narrows it once", async () => {
  await open("audit-log", { search: { outcome: "failed" } });
  await sees(() => expect(rows().every((r) => r.querySelector(".st")!.textContent!.startsWith("Failed: "))).toBe(true));
  expect([filter("Result")!.textContent, main().querySelectorAll("[role=combobox]").length, main().querySelector("[role=status]")!.textContent]).toEqual([expect.stringContaining("Result: Failed"), 5, expect.stringMatching(/^\d+ match$/)]);
  await press(button(main(), "Clear filters"));
  await sees(() => expect(new Set(rows().map((r) => r.querySelector(".st")!.textContent)).size).toBeGreaterThan(3));
  expect(Object.values(at.search).filter(Boolean)).toEqual([]);
  await choose("Kind", "Reflection");
  expect(at.search).toMatchObject({ kind: "reflection" });
});

test("of the results that which failed is the first to choose, for it is looked for most", async () => {
  await open("audit-log");
  await press(filter("Result"));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["any", "Failed", "Done", "Stayed silent"]));
});

test("who did something is chosen among her and everybody who changed something", async () => {
  await open("audit-log");
  await choose("Who", "Theo");
  await sees(() => expect(names()).toEqual(["Set “Pictures” from Off to On.", "Replaced a key: Google Maps.", "Couldn't replace a key: Google Maps."]));
  expect(rows().map((r) => cell(r, "Who"))).toEqual(["Theo", "Theo", "Theo"]);
  await choose("Who", "Nora");
  await sees(() => expect([new Set(rows().map((r) => cell(r, "Who"))), rows().length]).toEqual([new Set(["Nora"]), 25]));
  await choose("Kind", "Changes");
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("Nothing matches these filters.Clear filters"));
}, 15_000);

test("a Nora without a route for her acts says of an empty list that nothing matches, and offers no such kind", async () => {
  await open("audit-log", { real: () => null, search: { kind: "act" } });
  // What the address asks for stays to be seen in the list.
  await sees(() => expect(main().querySelector(".cp-empty")!.textContent).toBe("Nothing matches these filters.Clear filters"));
  expect([main().querySelector(".unserved")!.textContent, filter("Kind")!.textContent]).toEqual(["What she made, followed and liked can't be shown here yet.", expect.stringContaining("Kind: Acts")]);
  await press(button(main(), "Clear filters"));
  await press(main().querySelector("[role=combobox][aria-label=Kind]"));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["any", "Answers", "Reflection", "Wrote by herself", "Changes"]));
});

test("a Nora who did nothing yet says so also where a part has no route", async () => {
  await open("audit-log", { real: (url) => (/passes$|configuration-changes$/.test(url.pathname) ? page([], null) : null) });
  await sees(() => expect(main().querySelector(".cp-empty")).not.toBeNull());
});

test("everybody who changed something can be chosen, also who is named further back only", async () => {
  const { all } = await made(), asked: (string | null)[] = [];
  await open("audit-log", { search: { kind: "answer" }, real: (url) => { if (!url.pathname.endsWith("configuration-changes")) return null; const at = url.searchParams.get("cursor"); asked.push(at); return at === null ? page(all.slice(0, 2), "two") : at === "two" ? page(all.slice(2, 4), "four") : page(all.slice(4), null); } });
  await sees(() => expect(asked).toEqual([null]));
  await press(main().querySelector('[role=combobox][aria-label="Who"]'));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["anybody", "Nora", "Ines", "Theo"]));
  expect(asked).toEqual([null, "two", "four"]);
});

/** Whoever holds these on the instance, and nothing else anywhere. */
const only = (...actions: string[]) => (all: Place[]) => all.map((x) => ({ ...x, actions: (x.kind === "instance" ? actions : []) as never }));

test("whoever may manage her connections alone is told what was changed of those, and by nothing that there is more", async () => {
  const asked: string[] = [], real = (url: URL) => { asked.push(url.pathname.split("/").at(-1)!); return null; };
  // An address that somebody with more was sent narrows by nothing that this one can't see.
  const { client } = await open("audit-log", { real, places: only("manage_credentials"), search: { kind: "answer", group: "place-books" } });
  expect(names()).toEqual(["Replaced a key: Google Maps.", "Couldn't replace a key: Google Maps."]);
  expect(asked.filter((path) => ["passes", "acts", "usage", "pass-counts", "settings", "prices", "doctrine-layers"].includes(path))).toEqual([]);
  // For her acts there is no address yet, so what was asked is seen by what is kept.
  expect(client.getQueryCache().getAll().filter((x) => ["passes", "acts"].includes(String(x.queryKey[2])) && x.state.status !== "pending")).toEqual([]);
  expect(main().querySelector(".top p")!.textContent).toBe("Who changed which connection, and how it ended.");
  expect([...main().querySelectorAll("[role=combobox]")].map((c) => c.getAttribute("aria-label"))).toEqual(["Result", "Who", "Day"]);
  expect(headings()).toEqual(["When", "What happened", "Result", "For you", "Who"]);
  expect(main().querySelector(".unserved, .note")).toBeNull();
  // She never chooses to say nothing where something is changed.
  await press(main().querySelector("[role=combobox][aria-label=Result]"));
  await sees(() => expect([...document.querySelectorAll("[role=option]")].map((o) => o.textContent)).toEqual(["any", "Failed", "Done"]));
  await gone();
  await open("audit-log", { real, places: only("manage_credentials"), search: { by: "person-theo" } });
  expect([names().length, main().querySelector(".note")]).toEqual([2, null]);
  await gone();
  await open("audit-log", { real: (url) => (url.pathname.endsWith("configuration-changes") ? page([], null) : null), places: only("manage_credentials") });
  expect(main().querySelector(".cp-empty p")!.textContent).toBe("Nobody has changed a connection yet. What is changed appears here by itself.");
});

test("whoever may manage her settings alone is told of no connection that was changed", async () => {
  await open("audit-log", { places: only("manage_settings"), search: { kind: "change" } });
  expect([names().length, names().filter((x) => x!.includes("key"))]).toEqual([6, []]);
});

test("once one of the two rights is gone the page stays, and what was read by that one is gone from it at once", async () => {
  let holds = ["manage_settings", "manage_credentials"];
  const { client } = await open("audit-log", { search: { kind: "change" }, places: (all) => only(...holds)(all) });
  expect(names()).toHaveLength(8);
  // Every answer takes its time now, so that what stands meanwhile is seen.
  (await import("../api/demo")).demo.answers.set("late");
  holds = ["manage_credentials"];
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(main().querySelector(".top p")!.textContent).toBe("Who changed which connection, and how it ended."));
  expect(names()).toEqual([]);
  await sees(() => expect(names()).toEqual(["Replaced a key: Google Maps.", "Couldn't replace a key: Google Maps."]));
  expect(client.getQueryCache().getAll().filter((x) => x.queryKey[2] === "changed").map((x) => x.queryKey[3])).toEqual(["connections"]);
});

test("each row says what happened, what came of it, how it ended, and only where there is something what somebody can do", async () => {
  await open("audit-log");
  expect(headings()).toEqual(["When", "What happened", "Result", "For you", "Where", "Who", "Took"]);
  const of = (what: string) => said(rows().find((r) => r.textContent!.includes(what))).slice(1);
  expect(of("14 new messages")).toEqual(["Looked back at 14 new messages and 2 files. Took 6 things to be so, means to do 1.", "Done", "Doesn't apply", "Friends", "Nora", "48 sec"]);
  expect(of("restarted")).toEqual([expect.stringMatching(/^Broke off, because Nora was restarted\. Taken up again at \d\d:\d\d\. It was looking back at 12 new messages and 1 post\. Looked in her memory\.$/), "Failed: Nora was restarted", "Doesn't apply", "Friends", "Nora", "41 sec"]);
  expect(of("Didn't answer")).toEqual(["Didn't answer a message. Looked something up on the web.", "Failed: no answer from the model", "See the connections", "Book circle", "Nora", "20 sec"]);
  expect(of("Effort")).toEqual(["Set “Effort” from Low (the default) to Medium.", "Done. Counts from the next start", "Doesn't apply", "Doesn't apply", "Ines", "Doesn't apply"]);
  // It leads there only whoever may open that page.
  const link = rows().find((r) => r.textContent!.includes("Didn't answer"))!.querySelector(".cp-go")!;
  expect(link.getAttribute("href")).toBe("/panel/connections");
  await gone();
  const { setupList } = await import("../api/sample/manage"), set = setupList(), none = { ...set, payload: { ...set.payload!, items: set.payload!.items.map((x) => ({ ...x, connections: [] })) } };
  // The app takes its answers from one place for as long as it runs, so for another one it is begun anew.
  vi.resetModules();
  await open("audit-log", { search: { outcome: "failed", kind: "answer" }, real: (url) => (url.pathname.endsWith("/system/setups") ? new Response(JSON.stringify(none)) : null), places: only("manage_settings") });
  expect([rows().length > 0, headings().includes("For you"), main().querySelector(".dt .cp-go")]).toEqual([true, false, null]);
});

test("what today came to stands above, with what failed of it", async () => {
  await open("audit-log");
  expect(main().querySelector("[role=status]")!.textContent).toMatch(/^Today: \d+ answers?, (\d+ [a-z ]+, )*\d+ changes?\.( \d+ failed\.)?$/);
});

test("with nothing on record for today that is said, and what is not known is left out", async () => {
  const none = (url: URL) => (url.pathname.endsWith("configuration-changes") ? page([], null) : null);
  await open("audit-log", { real: none, places: only("manage_credentials") });
  expect(main().querySelector("[role=status]")!.textContent).toBe("Nothing yet today.");
  await gone();
  await open("audit-log", { real: (url) => none(url) ?? (url.pathname.endsWith("pass-counts") ? new Response("", { status: 500 }) : null) });
  expect(main().querySelector("[role=status]")!.textContent).toBe("");
});

/** One pass as Nora tells it: its id is a long one of her own, and none of it is a word for people. */
const HEX = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", pass = (id: string, more: object = {}) => ({
  id: `wake:${id}${HEX.slice(id.length)}`, began_at: "2026-12-27T08:00:00Z", unit: "place-books", unit_name: "Book circle", kind: "answer", occasion: "called", rule: null, outcome: "failed", seconds: 4, tools: ["graph_read"], sent: null, models: [], trace_id: null,
  woken_by: [{ kind: "message", count: 1 }], looked_at: [{ kind: "memory", count: 4 }], kept: { claims: 0, intentions: 0 }, reason: "provider_timeout", taken_up_again: null, ...more,
});
/** A Nora who tells these passes and that nothing was changed. */
const tells = (passes: object[]) => (url: URL) => (url.pathname.endsWith("/passes") ? page(passes, null) : url.pathname.endsWith("configuration-changes") ? page([], null) : null);

test("the same failure again and again is one row that says how often and since when, and one that was broken off stands by itself", async () => {
  const day = (n: number) => ({ began_at: `2026-12-${String(n).padStart(2, "0")}T08:00:00Z` });
  await open("audit-log", { real: tells([pass("a", day(27)), pass("b", day(26)), pass("c", day(20)), pass("d", { ...day(19), reason: "rate_limited" }), pass("e", { ...day(18), reason: "restarted" }), pass("f", { ...day(17), reason: "restarted" }), pass("g", { ...day(16), unit: "place-friends" }), pass("h", day(15))]) });
  expect(rows().map((r) => said(r).slice(1, 3))).toEqual([
    ["Didn't answer a message. The same 3 times in a row since 20 December.", "Failed: no answer from the model"], ["Didn't answer a message. Looked in her memory.", "Failed: the model's service was asked too often"],
    ...[0, 1].map(() => ["Broke off, because Nora was restarted. Nothing on record took it up again. It was to answer a message. Looked in her memory.", "Failed: Nora was restarted"]),
    ["Didn't answer a message. Looked in her memory.", "Failed: no answer from the model"], ["Didn't answer a message. Looked in her memory.", "Failed: no answer from the model"],
  ]);
});

test("when it was taken up again is told with its day where that was another one", async () => {
  const again = (began_at: string) => ({ reason: "restarted", began_at: "2026-12-19T08:00:00Z", taken_up_again: { id: "wake:z", began_at } });
  await open("audit-log", { real: tells([pass("a", again("2026-12-19T08:05:00Z")), pass("b", again("2026-12-20T08:05:00Z")), pass("c", { ...again("2026-12-20T08:05:00Z"), reason: "provider_error" })]) });
  const time = names()[0]!.match(/\d\d:\d\d/)![0];
  expect(names().slice(0, 2)).toEqual([`Broke off, because Nora was restarted. Taken up again at ${time}.`, `Broke off, because Nora was restarted. Taken up again at ${time} on 20 December.`]);
  expect(cell(rows()[2], "What happened")).toBe(`Didn't answer a message. Looked in her memory. Taken up again at ${time} on 20 December.`);
});

test("no internal name reaches the page, and what this version has no word for is told as something else", async () => {
  await open("audit-log", { real: tells([pass("a", { kind: "reflection", occasion: "wake", outcome: "done", reason: null, woken_by: [{ kind: "comet", count: 2 }], looked_at: [{ kind: "stars", count: 1 }], kept: { claims: 1, intentions: 0 } }), pass("b", { reason: "eclipse" })]) });
  expect(rows().map((r) => said(r)[1])).toEqual(["Looked back at 2 other things. Took 1 thing to be so.", "Didn't answer a message. Looked in her memory."]);
  expect(said(rows()[1])[2]).toBe("Failed: why isn't recorded");
  expect(main().textContent).not.toMatch(/wake|[0-9a-f]{16}|graph_|comet|stars|eclipse|place-/);
  // The address has it as it is, for that is what Nora knows it by.
  expect(rows()[0]!.querySelector("a")!.getAttribute("href")).toBe(`/panel/audit-log/pass-wake%3Aa${HEX.slice(1)}`);
});

test("what can't be known is left out of a row and never told as none", async () => {
  const unknown = { woken_by: null, looked_at: [] };
  await open("audit-log", { real: tells([pass("a", { kind: "reflection", occasion: "wake", outcome: "done", reason: null, ...unknown }), pass("b", { kind: "reflection", occasion: "review", outcome: "unknown", reason: null, ...unknown }), pass("c", { outcome: "unknown", reason: null, ...unknown }), pass("d", { kind: null, occasion: null, outcome: "done", reason: null, ...unknown })]) });
  expect(rows().map((r) => said(r).slice(1, 3))).toEqual([["Looked back at what was new. Nothing new to keep.", "Done"], ["Looked back at what she remembers. How that ended isn't recorded.", "Not known"], ["Took up a message. How that ended isn't recorded.", "Not known"], ["Did something, and it isn't recorded what.", "Done"]]);
});

test("everything that can happen has a sentence of its own in each language, with nothing left blank in it", async () => {
  const { headOf, moreOf, whyOf } = await import("./told"), { toPass } = await import("../api/panel"), { language } = await import("../i18n");
  const WAKES = ["message", "message_changed", "file", "post", "whereabouts", "activity", "room_changed", "own_act", "due", "job", "watched", "memory", "other"], SORTS = ["chat", "memory", "people", "places", "web", "social", "media", "music", "documents", "computer", "jobs", "other"];
  for (const lang of ["en", "zh-Hant-HK", "zh-Hans"] as const) {
    language.set(lang);
    const heads: string[] = [];
    for (const kind of ["answer", "reflection", "own"]) for (const outcome of ["done", "silent", "failed", "running", "unknown"]) for (const reason of outcome === "failed" ? ["restarted", "provider_error", "provider_timeout", "rate_limited", "not_delivered", "refused", "error"] : [null]) {
      const row = toPass(pass("a", { kind, outcome, reason, woken_by: WAKES.map((x) => ({ kind: x, count: 2 })), looked_at: SORTS.map((x) => ({ kind: x, count: 1 })), kept: { claims: 2, intentions: 1 } }) as never), all = [headOf(row), moreOf(row), whyOf(row)].join(" ");
      expect([kind, outcome, reason, /[{}]|undefined|log\./.test(all), /[.。]$/.test(headOf(row))]).toEqual([kind, outcome, reason, false, true]);
      if (!reason || reason === "error") heads.push(headOf(row));
    }
    // She never chooses to say nothing where she looks back, so that one is told as done.
    expect(new Set(heads).size).toBe(heads.length - 1);
  }
});

test("another page is read until it is full, and what fails meanwhile is said and not asked for without end", async () => {
  const asked: (string | null)[] = [], few = (from: number) => Array.from({ length: 10 }, (_, i) => pass(`${from + i}`, { outcome: "done", reason: null, began_at: new Date(Date.parse("2026-12-27T08:00:00Z") - (from + i) * 60_000).toISOString() }));
  const real = (broken: boolean) => (url: URL) => { if (!url.pathname.endsWith("/passes")) return url.pathname.endsWith("configuration-changes") ? page([], null) : null; const at = url.searchParams.get("cursor"); asked.push(at); return broken && at === "20" ? new Response("", { status: 500 }) : page(few(Number(at ?? 0)), at === "50" ? null : String(Number(at ?? 0) + 10)); };
  await open("audit-log", { real: real(false) });
  expect([rows().length, asked]).toEqual([25, [null, "10", "20"]]);
  await press(button(main(), "Older"));
  await sees(() => expect([rows().length, asked.slice(3)]).toEqual([25, ["30", "40", "50"]]));
  await gone();
  asked.length = 0;
  await open("audit-log", { real: real(true) });
  await sees(() => expect([rows().length, main().querySelector(".note.bad")?.textContent]).toEqual([20, expect.stringContaining("can't be read right now")]));
  const tries = asked.length;
  await act(async () => { await new Promise((then) => setTimeout(then, 400)); });
  expect(asked.length).toBe(tries);
});
