import { act } from "react";
import { afterEach, expect, onTestFinished, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { at, box, button, choose, controls, gone, main, menu, open, press, sees } from "./inTest";

const EVERY = ["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Activity", "Usage", "Health", "This instance", "Set up"];
test("whoever holds everything finds every page, and the menu says which one is open", async () => {
  await open("usage");
  expect(menu()).toEqual(EVERY);
  expect([...box.querySelectorAll(".cp-menu [aria-current]")].map((a) => a.textContent)).toEqual(["Usage"]);
  expect(box.querySelector(".rail .cp-back")!.getAttribute("href")).toBe("/");
});

test("whoever looks after one group finds People, Groups and rooms and Health, and no sign of the rest", async () => {
  await open("people", { oneGroup: true });
  expect(menu()).toEqual(["People", "Groups and rooms", "Health"]);
  await gone();
  // Its first page is where the way into the panel leads, and the address of another is one that does not exist.
  await open("overview", { oneGroup: true });
  expect(main().querySelector("[data-sent]")!.getAttribute("data-sent")).toBe("/panel/people");
  for (const page of ["connections", "behaviour", "activity", "usage", "instance", "set-up"] as const) {
    await gone();
    await open(page, { oneGroup: true });
    expect([page, main().querySelector("h1")!.textContent]).toEqual([page, "There is no page here"]);
  }
});

test("each of the two actions on the instance opens its own pages", async () => {
  const only = (action: string) => ({ places: (all: Place[]) => all.filter((p) => p.kind === "workspace").map((p) => ({ ...p, actions: [action] as never })), real: (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "nothing_found", when: "2026-12-28T08:00:00Z", payload: null })) : null) });
  await open("overview", only("manage_credentials"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Health", "This instance"]);
  await gone();
  await open("overview", only("manage_settings"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Behaviour", "Activity", "Usage", "Health", "This instance"]);
});

test("whoever looks after nothing is told so and led to their own page", async () => {
  await open("overview", { places: () => [] });
  expect([menu(), main().textContent, main().querySelector("a")!.getAttribute("href")]).toEqual([[], "NoraControl panelYou look after nothing here.Go to your own page", "/you"]);
});

const needs = () => [...main().querySelectorAll(".cp-needs b")].map((b) => b.textContent);
const how = () => [main().querySelector(".cp-how")!.textContent, main().querySelector<HTMLElement>(".cp-how")!.dataset.mood];
test("the overview begins with how she is, and each thing that needs somebody is one way to where it is mended", async () => {
  await open("overview", { until: ".cp-lately li" });
  expect([how(), needs()]).toEqual([["Nora answers people. 1 thing needs you.", "bad"], ["WhatsApp needs you.", "Still to set up: Your own chat account."]]);
  expect([...main().querySelectorAll(".cp-needs a")].map((a) => [a.getAttribute("href"), a.textContent!.includes("Go to")])).toEqual([["/panel/connections", true], ["/panel/set-up", true]]);
  expect(main().querySelector(".cp-needs li:last-child")!.textContent).toContain("5 of 6 steps done");
});

const FAULT = JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null });
const noSetup = (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(FAULT, { status: 503 }) : null);
/** The instance as the contract has it today: a workspace without the two actions of the panel, and with the name it has there. */
const today = (all: Place[]) => all.map((p) => (p.kind === "workspace" ? { ...p, name: "default", actions: ["manage_grants"] as never } : p));

test.each(["overview", "connections", "behaviour", "instance", "activity", "usage", "set-up"] as const)("once the right is gone %s is gone with it, and so is all that was read by it", async (page) => {
  let all = true;
  const { client } = await open(page, { places: (every) => (all ? every : every.filter((p) => p.id === "place-books" || p.parent === "place-books")) });
  const kept = () => client.getQueryCache().getAll().filter((x) => x.state.data !== undefined).map((x) => x.queryKey.slice(0, 3).join(" ")).filter((key) => key === "managed setup" || key.startsWith("managed panel"));
  expect(kept()).toContain("managed setup");
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(menu()).toEqual(["People", "Groups and rooms", "Health"]));
  await sees(() => expect(kept()).toEqual([]));
  expect(main().querySelector(".cp-way, .cp-sets, .cp-needs, .cp-sheet, .cp-row, .cp-steps, [role=switch], dl.told")).toBeNull();
});

test("a Nora without the two actions who can't say how she is set up has Connections and Behaviour all the same, and each says what can't be read", async () => {
  for (const page of ["overview", "connections", "behaviour"] as const) {
    if (box?.isConnected) await gone();
    await open(page, { places: today, real: noSetup });
    expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Health", "This instance"]);
    expect([page, main().querySelector(".note.bad")?.textContent]).toEqual([page, expect.stringMatching(/can't be read right now/)]);
    expect(main().textContent).not.toContain("Nothing needs you");
    expect([page, main().textContent!.includes("Her accounts and keys can't be shown here yet")]).toEqual([page, false]);
  }
});

/** The connections, steps and parts of the sample, made into others. */
async function standing(states: Record<string, string>, { steps = "done", parts = {} }: { steps?: "done" | "unread"; parts?: Record<string, string> } = {}) {
  const sample = await import("../api/sample/panel"), { connections } = sample, all = connections(), vital = await import("../api/sample/health"), { healthList } = vital, read = healthList();
  vi.doMock("../api/sample/panel", () => ({ ...sample, connections: () => ({ ...all, items: all.items.map((c) => ({ ...c, state: states[c.id] ?? "connected" })) }), steps: () => { if (steps === "unread") throw new Error("no line"); return { items: [{ id: "model", state: "done" }], complete: true }; } }));
  vi.doMock("../api/sample/health", () => ({ ...vital, healthList: () => ({ ...read, payload: { ...read.payload, items: read.payload!.items.map((x) => ({ ...x, state: parts[x.id] ?? "ok", reason: null, since: null })) } }) }));
  vi.resetModules();
}
afterEach(() => { vi.doUnmock("../api/sample/panel"); vi.doUnmock("../api/sample/health"); });

test("that nothing needs somebody is said only when her parts, every connection and the steps were read and are as they should be", async () => {
  await standing({ search: "not_set_up", signal: "paused" });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora is well. Nothing needs you.", "ok"], []]);
  await gone();
  await standing({ maps: "not_working", signal: "partly", discord: "unknown" });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora answers people. 2 things need you.", "bad"], ["Only part of Signal is connected.", "How Discord stands isn't known.", "Maps is not working."]]);
});

test("while message handling is down it is said that she answers nobody, and never that nothing needs somebody", async () => {
  await standing({}, { parts: { messages: "unavailable" } });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora can't answer anybody right now.", "bad"], ["Message handling is down."]]);
  expect(main().querySelector(".cp-needs a")!.getAttribute("href")).toBe("/panel/health");
  await gone();
  await standing({}, { parts: { model: "unknown" } });
  await open("overview");
  expect(how()).toEqual(["Whether Nora can answer people can't be told right now.", "soft"]);
  await gone();
  await standing({}, { parts: { files: "degraded" } });
  await open("overview");
  expect([how(), needs()]).toEqual([["Nora answers people, but not everything works.", "soft"], []]);
});

test("an account that was signed out is down, whatever the part says that watches its process, on both pages", async () => {
  await standing({ whatsapp: "needs_you" });
  await open("overview");
  expect(box_("Health").textContent).toContain("WhatsAppSigned out");
  // It is said once: the connection says it already.
  expect(needs()).toEqual(["WhatsApp needs you."]);
  await gone();
  await open("health");
  expect(main().querySelector('[data-part="platform.whatsapp"]')!.textContent).toContain("Down");
});

test("each part that is not well says how it is itself, and one that can't be checked is not called slow", async () => {
  await standing({}, { parts: { files: "degraded", computer: "unknown" } });
  await open("overview");
  expect([...box_("Health").querySelectorAll("li")].map((li) => li.textContent)).toEqual(["File storageSlow", "Her computerNot checked", "Hears and answersWorks", "Thinks and remembersWorks", "Lets people inWorks"]);
});

test("where the steps can't be read, that nothing needs somebody is not said", async () => {
  await standing({}, { steps: "unread" });
  await open("overview");
  expect([how(), main().textContent!.includes("The steps of the first set-up")]).toEqual([["Nora answers people. Whether anything needs you can't be told right now.", "soft"], true]);
  await gone();
  await open("set-up");
  expect(main().querySelector("h1")!.textContent).toBe("Set up");
});

test("the page of the steps waits for them, and never says meanwhile that it is not there", async () => {
  const seen: string[] = [], watch = new MutationObserver(() => { const h1 = document.querySelector("main h1"); if (h1) seen.push(h1.textContent!); });
  watch.observe(document.body, { childList: true, subtree: true });
  await open("set-up");
  watch.disconnect();
  expect([...new Set(seen)]).toEqual(["Set up"]);
});

test("the group that was chosen among the people is the one whose rooms are shown, until somebody else is here", async () => {
  await open("people");
  await press(button(main(), "Book circle"));
  await sees(() => expect(button(main(), "Book circle")!.getAttribute("aria-pressed")).toBe("true"));
  const { chosen } = await import("../manage/chosen"), { askAgain } = await import("../shell/session");
  await gone();
  await open("rooms");
  expect([button(main(), "Book circle")!.getAttribute("aria-pressed"), button(main(), "Friends")!.getAttribute("aria-pressed")]).toEqual(["true", "false"]);
  await gone();
  askAgain();
  expect(chosen.get()).toBeNull();
});

test("that a group is not theirs any more is said once, and not on every page from then on", async () => {
  let all = true;
  const { client } = await open("people", { places: (every) => (all ? every : every.filter((x) => x.id === "place-books" || x.parent === "place-books")) });
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(main().textContent).toContain("You don't look after Friends any more."));
  await gone();
  await open("rooms", { places: (every) => every.filter((x) => x.id === "place-books" || x.parent === "place-books") });
  expect(main().textContent).not.toContain("any more");
});

test("the instance is called Nora while the contract has no name for it, and the page says so where the menu can't", async () => {
  await open("overview", { places: today });
  expect([box.querySelector(".cp-mark b")!.textContent, main().querySelector(".cp-of")!.textContent, box.textContent!.includes("default")]).toEqual(["Nora", "Nora", false]);
});

test("a chat that no longer lets her in says what to do, and so does a key that is refused", async () => {
  await standing({ telegram: "needs_you", maps: "needs_you" });
  await open("connections");
  expect([...main().querySelectorAll(".cp-way")].slice(0, 2).map((w) => w.querySelector("b")!.textContent)).toEqual(["Telegram", "Signal"]);
  expect([...main().querySelectorAll(".cp-do")].map((d) => d.textContent)).toEqual([
    "The service no longer lets her in. Sign her in again, or give her a new key, on Nora's own machine.", "The service no longer takes her key. Give her a new one on Nora's own machine.",
  ]);
});

test("every value of a row carries its name for whoever hears it", async () => {
  await open("connections");
  const signal = main().querySelectorAll(".cp-way")[1]!;
  expect([...signal.querySelectorAll(".cp-name")].map((n) => n.textContent!.trim())).toEqual(["Account", "Key", "Since", "Last message"]);
  await gone();
  await open("rooms", { until: ".room" });
  expect(main().querySelector(".room .head")!.textContent).toMatch(/Takes in: .+Where people are: .+Writes by herself: /);
  expect(main().querySelector(".room .column[aria-hidden]")).toBeNull();
});

test("an empty page of a list that goes on is passed over", async () => {
  const sample = await import("../api/sample/panel"), { passes } = sample;
  vi.doMock("../api/sample/panel", () => ({ ...sample, passes: (narrowed: object, cursor: string | null) => (cursor === null ? { items: [], complete: true, next_cursor: "on" } : passes(narrowed, cursor === "on" ? null : cursor)) }));
  await open("activity", { until: ".cp-row" });
  expect(main().querySelectorAll(".cp-one").length).toBeGreaterThan(5);
});

test("a change of who looks after something names it", async () => {
  await open("activity");
  await choose("Kind", "Changes");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toContain("May now look after Book circle: Theo"));
});

test("where Nora has no route for a part yet the page says so in one quiet line, and shows the rest", async () => {
  const real = () => null;
  await open("behaviour", { real });
  expect(main().textContent).toContain("Her settings can't be shown here yet.");
  expect(main().textContent).toContain("Talkingtalker-large");
  expect(main().querySelector("[role=switch]")).not.toBeNull();
  for (const [page, says] of [["activity", ["What she did", "The things she did beside that", "What was changed"]], ["usage", ["What it took"]], ["connections", ["Her accounts and keys"]]] as const) {
    await gone();
    await open(page, { real });
    expect([page, [...main().querySelectorAll(".unserved")].map((u) => u.textContent)]).toEqual([page, says.map((what) => `${what} can't be shown here yet.`)]);
    expect(main().querySelector(".note.bad")).toBeNull();
  }
  // Those that how she is set up names are there all the same, and so is linking again.
  expect(main().querySelectorAll(".cp-way")).toHaveLength(6);
  expect(button(main(), "Link again")).toBeDefined();
});

test("a fault in how she is set up hides no page, and is said", async () => {
  await open("instance", { oneGroup: false, places: (all) => all.filter((p) => p.kind !== "workspace"), real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect(menu()).toContain("This instance");
  expect(main().textContent).toContain("How Nora is set up can't be read right now.");
  await gone();
  // Of a page that is switched it is then said that it can't be told, and never that it is off.
  await open("behaviour", { real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect([main().textContent!.includes("Whether Pictures is on can't be told right now."), main().querySelector("[role=switch]")]).toEqual([true, null]);
});

test("a setting says what it does, its value and where that comes from, and what runs until the next start", async () => {
  await open("behaviour");
  const row = (name: string) => [...main().querySelectorAll(".cp-sets li")].find((li) => li.querySelector("b")!.textContent === name)!.textContent;
  expect(row("Effort when talking")).toMatch(/^Effort when talkingHow long she thinks.*Low.?Set .* by Ines/);
  expect(row("Reflection")).toMatch(/Default$/);
  expect(row("Conversations at once")).toMatch(/Runs now: 2\. From the next start: 4\.$/);
  // What the host's file holds is to read, and is no control.
  expect([row("Looking at pictures"), [...main().querySelectorAll(".cp-sets li")].find((li) => li.querySelector("b")!.textContent === "Looking at pictures")!.querySelector("button, input")]).toEqual([expect.stringMatching(/looker-1Held by the file on Nora's own machine$/), null]);
});

test("of a key it is told since when and by whom, and there is no field with anything in it", async () => {
  await open("connections");
  const way = (name: string) => [...main().querySelectorAll(".cp-way")].find((li) => li.querySelector("b")!.textContent === name)!;
  expect(way("Maps").textContent).toMatch(/Given .*, by Theo/);
  expect(way("Web search").textContent).toBe("Web searchNot set up");
  expect(controls().map((c) => c.textContent)).toEqual(["Link again"]);
});

/** One card by its name. */
const box_ = (name: string) => [...main().querySelectorAll("[role=region]")].find((c) => c.querySelector("h2")?.textContent === name)!;
const rows = () => [...main().querySelectorAll(".cp-row:not(.cp-heads)")];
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
  expect([button(main(), "Problems only")!.getAttribute("aria-pressed"), main().querySelector("[role=combobox][aria-label=Result]")!.textContent]).toEqual(["true", expect.stringContaining("Result: Failed")]);
  await press(button(main(), "Clear filters"));
  await sees(() => expect(new Set(rows().map((r) => r.querySelector(".st")!.textContent)).size).toBeGreaterThan(3));
  expect(at.search).toEqual({});
  await choose("Kind", "Reflection");
  expect(at.search).toEqual({ kind: "reflection" });
});

test("choosing who changed something leaves the kind as it is and says what that leaves out", async () => {
  await open("activity");
  await choose("Changed by", "Theo");
  await sees(() => expect(rows().map((r) => r.querySelector(".cp-what")!.textContent)).toEqual(["Switched a page: PicturesOff to On", "Replaced a key: Maps", "Replaced a key: Maps"]));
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

test("what was not told is no zero, and a sum with a model that has no price says that it is not whole", async () => {
  await open("usage", { until: ".cp-sheet" });
  const cells = (name: string) => [...[...main().querySelectorAll(".cp-sheet tbody tr")].find((r) => r.querySelector("th")!.textContent === name)!.querySelectorAll("td")].slice(1).map((c) => c.textContent);
  expect(cells("Hearing voice messages")).toEqual(["Not known", "Not known", "Not known", "Not known"]);
  expect(cells("Looking at pictures").at(-1)).toBe("Not priced");
  expect(part_("Cost at list price").textContent).toContain("Not whole: some calls have no price, or their provider gave no numbers.");
  expect(box_("Private rooms").textContent).toContain("once the month is over");
  // Private rooms are one sum a month, in no group.
  await press(button(main(), "Group"));
  await sees(() => expect([...main().querySelectorAll(".cp-sheet tbody")][0]!.querySelectorAll("tr")).toHaveLength(2));
  expect([...main().querySelectorAll(".cp-sheet tbody")][0]!.textContent).not.toContain("rivate");
});

/** One of the figures that stand side by side, by its name. */
const part_ = (name: string) => [...main().querySelectorAll(".cp-figures > section")].find((c) => c.querySelector("h2, h3")?.textContent === name)!;
const figure = (name: string) => [part_(name).querySelector(".cp-figure")!.textContent, part_(name).querySelector(".cp-change")!.textContent];
/** The sample with something else for some of its reads. */
async function answering(what: (sample: typeof import("../api/sample/panel")) => object) { const sample = await import("../api/sample/panel"); vi.doMock("../api/sample/panel", () => ({ ...sample, ...what(sample) })); return sample; }

test("a figure and what it is held against are both of full days, and it says so in words", async () => {
  const { counts } = await import("../api/sample/panel"), { days } = counts(14), sum = (some: typeof days) => some.reduce((n, d) => n + d.answered, 0), now = sum(days.slice(14, -1)), before = sum(days.slice(1, 14));
  await open("overview");
  expect(figure("Messages answered")).toEqual([String(now), `in 13 full days, ${before} in the 13 before${Math.round((now / before - 1) * 100)}% moreof what is known`]);
  expect(figure("Time to answer")).toEqual(["6.3 sec", "7.1 sec in the 14 days before11% shorter"]);
  // In both of the two something has no price, so how much less it is holds for what is known alone.
  expect(figure("Cost at list price")[1]).toMatch(/^in 13 full days, US\$[\d.]+ in the 13 before\d+% (more|less)of what is known$/);
  expect(["Messages answered", "Time to answer", "Cost at list price"].map((n) => part_(n).querySelector("h3 a")!.getAttribute("href"))).toEqual(["/panel/activity", "/panel/activity", "/panel/usage"]);
  expect(main().querySelector(".cp-figures > p")!.textContent).toBe("Private rooms, and work for no single group, are in none of these figures.");
});

test("all of what she did and what it took is of the days that are chosen", async () => {
  await open("overview");
  const note = () => box_("What it went to").querySelector("[data-slot=card-description]")!.textContent;
  expect(note()).toBe("Tokens in the last 14 days");
  await press(button(main(), "30 days"));
  await sees(() => expect([figure("Messages answered")[1], note(), main().querySelectorAll('table[aria-label="What she did"] tbody tr').length]).toEqual([expect.stringContaining("in 29 full days"), "Tokens in the last 30 days", 30]));
});

test("nothing is said to be more or less than days that were not recorded, and none of those is drawn as an idle one", async () => {
  await answering(({ counts, usage }) => ({
    counts: (n: 14 | 30) => ({ ...counts(n), days: counts(n).days.slice(-n - 3), middle_seconds_before: null }),
    usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), { days } = counts(14); return of[1] === "day" ? { ...page, items: page.items.filter((i) => i.value !== null && i.value >= days[20]!.date) } : page; },
  }));
  await open("overview");
  for (const name of ["Messages answered", "Time to answer", "Cost at list price"]) expect([name, figure(name)[1]]).toEqual([name, expect.stringMatching(/Nothing to compare with yet$/)]);
  await press(button(box_("What she did"), "Cost"));
  await sees(() => expect(main().querySelectorAll('table[aria-label="Cost at list price"] tbody tr')).toHaveLength(8));
});

test("today is not over, and is called so", async () => {
  await open("overview");
  expect(main().querySelector('table[aria-label="What she did"] tbody tr:last-child th')!.textContent).toBe("Today, so far");
  // How a figure went ends with the last day that is over.
  expect(main().querySelectorAll('table[aria-label="Messages answered"] tbody tr')).toHaveLength(13);
});

test("a share is of everything, also of what stands together as the others, and what was not told is said", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), one = page.items[0]!; return of[1] === "job" ? { ...page, items: Array.from({ length: 9 }, (_, i) => ({ ...one, id: `j${i}`, value: i ? `job-${i}` : "talking", input_tokens: 100, output_tokens: 0, calls_without_tokens: i === 8 ? 5 : 0 })) } : page; } }));
  await open("overview");
  expect([...box_("What it went to").querySelectorAll(".cp-shares li")].map((li) => li.textContent)).toEqual(["Answering people11%100", ...[1, 2, 3, 4].map((i) => `job-${i}11%100`), "Others44%400"]);
  expect(box_("What it went to").textContent).toContain("5 calls aren't counted: the provider gave no numbers.");
});

test("each job that Nora counts has a word of its own", async () => {
  const { jobName } = await import("./parts");
  for (const job of ["talking", "remembering", "reviewing", "checking", "revising", "reacting", "phrasing", "helping", "browsing", "looking", "watching", "listening", "speaking", "drawing", "filming", "calling", "other"]) expect(jobName(job)).not.toBe(job);
});

test("the numbers at a chart go up in even, round steps", async () => {
  const { steps } = await import("./charts");
  expect([steps(71, false), steps(165, false), steps(2, false), steps(0.75, true), steps(0, false)]).toEqual([[0, 25, 50, 75], [0, 100, 200], [0, 1, 2], [0, 0.25, 0.5, 0.75], [0, 1]]);
});

test("every chart can be read as a table, and no drawing is read out", async () => {
  const { counts } = await import("../api/sample/panel"), { days, hours, units } = counts(14);
  // The library draws only where there is room, and there is none here by itself.
  const measured = vi.fn(() => new DOMRect(0, 0, 600, 280)), own = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = measured;
  onTestFinished(() => { Element.prototype.getBoundingClientRect = own; });
  await open("overview");
  const table = (name: string) => [...main().querySelectorAll(`table[aria-label="${name}"] tbody tr`)].map((r) => [...r.querySelectorAll("td")].map((c) => Number(c.textContent)));
  const each = (c: (typeof days)[number] | (typeof units)[number]) => [c.answered, c.reflected, c.own, c.silent, c.failed];
  expect(table("What she did")).toEqual(days.slice(-14).map(each));
  expect(table("Groups")).toEqual(units.map(each));
  expect(table("When she is busy").map(([n]) => n)).toEqual(hours.map((h) => Math.round((10 * (h.answered + h.reflected + h.own + h.silent + h.failed)) / 14) / 10));
  await sees(() => expect(main().querySelectorAll("svg.recharts-surface").length).toBeGreaterThan(4));
  for (const svg of main().querySelectorAll("svg.recharts-surface")) expect(svg.closest("[aria-hidden=true]")).not.toBeNull();
  expect(main().querySelector(".cp-chart [tabindex='0']")).toBeNull();
});

test("a part that can't be read says so for itself, and the others stand", async () => {
  await answering(() => ({ counts: () => { throw new TypeError("no line"); } }));
  await open("overview");
  expect(part_("Messages answered").querySelector("[role=status]")!.textContent).toContain("How much she did");
  expect([part_("Cost at list price").querySelector(".cp-figure"), box_("Connections").querySelector(".cp-list"), box_("Last changes").querySelector("li")].every(Boolean)).toBe(true);
});

test("a part that no route tells yet says so for itself", async () => {
  await open("overview", { real: () => null });
  expect(box_("What she did").textContent).toContain("How much she did can't be shown here yet.");
  expect(part_("Cost at list price").textContent).toContain("What it took can't be shown here yet.");
  expect(box_("Connections").querySelectorAll(".cp-list li").length).toBeGreaterThan(2);
});

test("a cost is said to be at list price only while every price in it is", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i, n) => (n ? i : { ...i, costs: i.costs.map((c) => ({ ...c, list_price: false })) })) }; } }));
  await open("usage", { until: ".cp-sheet" });
  expect([!!part_("Cost"), !!part_("Cost at list price")]).toEqual([true, false]);
});

test("a flat plan costs nothing, which is another thing than having no price", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_price: 0, costs: [{ currency: "USD", amount: "0", list_price: true }] })) }; } }));
  await open("usage", { until: ".cp-sheet" });
  expect(part_("Cost at list price").querySelector(".cp-figure")!.textContent).toBe("US$0.00");
});

test("a word that a page of the panel says is said in each language, and in its own script", async () => {
  const [{ en }, { hant }, { hans }] = await Promise.all([import("./words/en"), import("./words/zh-Hant"), import("./words/zh-Hans")]);
  const blanks = (text: string) => [...new Set(text.match(/\{\w+\}/g))].sort();
  for (const words of [hant, hans]) for (const [key, text] of Object.entries(words)) expect([key, blanks(text), text.trim() !== ""]).toEqual([key, blanks(en[key as keyof typeof en]), true]);
  const decoded = (encoding: string, first: number, last: number) => { const d = new TextDecoder(encoding), all = new Set<string>(); for (let a = first; a <= last; a++) for (let b = encoding === "big5" ? 0x40 : 0xa1; b <= 0xfe; b++) all.add(d.decode(new Uint8Array([a, b]))); return all; };
  const { settings } = await import("../api/sample/panel"), declared = (l: "zh-Hant-HK" | "zh-Hans") => JSON.stringify(settings().items.map((s) => s.words[l]));
  const strange = (text: string, known: Set<string>) => [...new Set(text.match(/\p{Script=Han}/gu))].filter((c) => !known.has(c));
  expect(strange(Object.values(hant).join("") + declared("zh-Hant-HK"), decoded("big5", 0xa4, 0xf9)).filter((c) => !"着".includes(c))).toEqual([]);
  expect(strange(Object.values(hans).join("") + declared("zh-Hans"), decoded("gbk", 0xb0, 0xf7))).toEqual([]);
});

const lever = () => box.querySelector<HTMLElement>("[aria-labelledby=feature-gallery]");
const gallery = () => [lever()?.getAttribute("aria-checked"), lever()?.closest(".kept")!.querySelector("span:last-child")!.textContent];

test("the pictures are switched for everybody once somebody proved who they are, and it is said by whom", async () => {
  await open("behaviour");
  const { sampleState } = await import("../api/sample/state");
  sampleState.signedInAgain = false;
  expect(gallery()).toEqual(["true", expect.stringMatching(/^On since .*, by Theo$/)]);
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect([sampleState.gallery.on, lever()!.getAttribute("aria-checked")]).toEqual([true, "true"]);
  await press(button(box, "Leave it as it is"));
  sampleState.signedInAgain = true;
  await sees(() => expect(lever()!.hasAttribute("disabled")).toBe(false));
  await press(lever());
  await sees(() => expect(gallery()).toEqual(["false", expect.stringMatching(/^Off since .*, by Ines$/)]));
  expect(sampleState.gallery.on).toBe(false);
});

test("a switch that Nora refuses stays as it stands, and that is said", async () => {
  await open("behaviour");
  const { routes } = await import("../api/sample/fetch");
  const door = routes.find(([method, path]) => method === "POST" && path.test("/v1/management/operations"))!;
  door[2] = () => new Response(JSON.stringify({ outcome: "denied", when: "2026-10-25T08:00:00Z", payload: null }), { headers: { "Content-Type": "application/json" } });
  await press(lever());
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBeTruthy());
  expect(lever()!.getAttribute("aria-checked")).toBe("true");
});

/** Presses *Link again* as somebody who proved who they are, and has the page look for the `looks`th time. */
async function linking(ends = "linked", looks = 1) {
  await open("connections", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: true, relink: { id: "", key: "", looks: 0, ends } });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector(".again [role=status]")?.textContent).toBe("Asking WhatsApp for a code."));
  sampleState.relink!.looks = looks;
  return sampleState;
}
const linkSays = () => box.querySelector(".again [role=status]")?.textContent;

test("WhatsApp is linked again with a code that is drawn on the page, and the button goes once it is", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")?.getAttribute("aria-label")).toBe("Code to scan with WhatsApp"));
  expect([box.querySelector(".again .qr")!.getAttribute("viewBox"), linkSays()]).toEqual(["0 0 65 65", expect.stringContaining("tap Link a device and scan this")]);
  state.relink!.looks = 12;
  await sees(() => expect([...box.querySelectorAll(".cp-way")].find((w) => w.querySelector("b")!.textContent === "WhatsApp")!.querySelector(".st")!.textContent).toBe("Connected"));
  expect(box.querySelector(".again")).toBeNull();
}, 10_000);

test("a phone with another number is told apart, and another try is a new request", async () => {
  const state = await linking("other_number", 12);
  await sees(() => expect(linkSays()).toContain("another number than the one Nora had"));
  const first = state.relink!.id;
  expect(box.querySelector(".again .qr")).toBeNull();
  await press(button(box, "Try again"));
  await sees(() => expect(linkSays()).toBe("Asking WhatsApp for a code."));
  expect(state.relink!.id).not.toBe(first);
}, 10_000);

test("a code is not shown any more once it was stopped or Nora does not answer", async () => {
  const state = await linking();
  await sees(() => expect(box.querySelector(".again .qr")).not.toBeNull());
  const { api } = await import("../api/client");
  const gone = vi.spyOn(api, "GET").mockRejectedValue(new TypeError("no line"));
  await sees(() => expect(linkSays()).toBe("Nora can't be reached just now. Trying again."));
  expect(box.querySelector(".again .qr")).toBeNull();
  gone.mockRestore();
  await press(button(box, "Stop"));
  const { looks } = state.relink!;
  await act(async () => { await new Promise((told) => setTimeout(told, 2_200)); });
  expect([linkSays(), state.relink!.looks, !!button(box, "Link again")]).toEqual([undefined, looks, true]);
}, 12_000);

test("linking WhatsApp again asks who it is first, and nothing is asked of WhatsApp when that is left", async () => {
  await open("connections", { until: ".again" });
  const { sampleState } = await import("../api/sample/state");
  Object.assign(sampleState, { signedInAgain: false, relink: null });
  await press(button(box, "Link again"));
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  expect(sampleState.relink).toBeNull();
});
