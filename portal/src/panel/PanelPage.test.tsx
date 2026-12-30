import { act } from "react";
import { expect, test } from "vitest";
import type { Place } from "../api/managed";
import { answering, box, button, gone, main, menu, open, press, sees } from "./inTest";

const EVERY = ["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Audit log", "Usage", "Health", "This Nora", "Set up"];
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
  for (const page of ["connections", "behaviour", "audit-log", "usage", "instance", "set-up"] as const) {
    await gone();
    await open(page, { oneGroup: true });
    expect([page, main().querySelector("h1")!.textContent]).toEqual([page, "There is no page here"]);
  }
});

test("each of the two actions on the instance opens its own pages", async () => {
  const only = (action: string) => ({ places: (all: Place[]) => all.filter((p) => p.kind === "instance").map((p) => ({ ...p, actions: [action] as never })), real: (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "nothing_found", when: "2026-12-28T08:00:00Z", payload: null })) : null) });
  await open("overview", only("manage_credentials"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Audit log", "Health", "This Nora", "Set up"]);
  // The last changes are there by that right too, and nothing of how busy she was or what it took.
  expect([...main().querySelectorAll("[role=region] h2")].map((h) => h.textContent)).toEqual(["Connections", "Health", "Last changes"]);
  expect([...main().querySelectorAll(".cp-lately li a")].map((a) => a.textContent)).toEqual(["Replaced the key for Google Maps.", "Couldn't replace the key for Google Maps."]);
  await gone();
  // Of how she behaves how she is set up tells a part, and her settings are not asked for.
  const asked: string[] = [];
  await open("behaviour", { places: (all) => all.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x)), real: (url) => { asked.push(url.pathname); return null; } });
  expect([main().querySelector("h1")!.textContent, asked.filter((path) => /settings|doctrine-layers/.test(path))]).toEqual(["Behaviour", []]);
  await gone();
  await open("overview", only("manage_settings"));
  expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Behaviour", "Audit log", "Usage", "Health", "This Nora", "Set up"]);
});

test("once somebody may manage her credentials no more, what was read of her connections by that is kept nowhere, though their page stays", async () => {
  let holds = ["manage_settings", "manage_credentials"];
  const { client } = await open("overview", { places: (all) => all.map((x) => (x.kind === "instance" ? { ...x, actions: holds as never } : x)) }), read = () => client.getQueryCache().getAll().some((x) => x.queryKey[2] === "connections" && x.state.data !== undefined);
  expect([menu().includes("Connections"), read()]).toEqual([true, true]);
  holds = ["manage_settings"];
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(read()).toBe(false));
  expect([menu().includes("Connections"), menu().includes("Usage")]).toEqual([true, true]);
});

test("whoever looks after nothing is told so and led to their own page", async () => {
  await open("overview", { places: () => [] });
  expect([menu(), main().textContent, main().querySelector("a")!.getAttribute("href")]).toEqual([[], "NoraControl panelYou look after nothing here.Go to your own page", "/you"]);
});

test("the menu calls the web app and this Nora as every other page does, in each language", async () => {
  const { language } = await import("../i18n"), { p } = await import("./words"), said: Record<string, string[]> = {};
  for (const lang of ["en", "zh-Hant-HK", "zh-Hans"] as const) { language.set(lang); said[lang] = [p("back"), p("page.instance")]; }
  expect(said).toEqual({ en: ["Back to the web app", "This Nora"], "zh-Hant-HK": ["返回網頁版", "這個 Nora"], "zh-Hans": ["返回网页版", "这个 Nora"] });
});

const FAULT = JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null });
const noSetup = (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(FAULT, { status: 503 }) : null);
/** The instance where nobody was given the two actions of the panel yet, and that nobody named. */
const today = (all: Place[]) => all.map((p) => (p.kind === "instance" ? { ...p, name: null, actions: ["manage_grants"] as never } : p));

test.each(["overview", "connections", "behaviour", "instance", "audit-log", "usage", "set-up"] as const)("once the right is gone %s is gone with it, and so is all that was read by it", async (page) => {
  let all = true;
  const { client } = await open(page, { places: (every) => (all ? every : every.filter((p) => p.id === "place-books" || p.parent === "place-books")) });
  const kept = () => client.getQueryCache().getAll().filter((x) => x.state.data !== undefined).map((x) => x.queryKey.slice(0, 3).join(" ")).filter((key) => key === "managed setup" || key.startsWith("managed panel"));
  expect(kept()).toContain("managed setup");
  // One of a list, which has an address of its own.
  if (page === "audit-log") { const { panel } = await import("../api/panel"); await client.prefetchQuery(panel.pass(`wake:${"1".padStart(64, "0")}`)); await client.prefetchQuery(panel.change("both", "1".padStart(32, "0"))); expect(kept()).toEqual(expect.arrayContaining(["managed panel pass", "managed panel change"])); }
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(menu()).toEqual(["People", "Groups and rooms", "Health"]));
  await sees(() => expect(kept()).toEqual([]));
  expect(main().querySelector(".dt, .cp-sets, .cp-needs, .cp-row, .cp-steps, [role=switch], dl.told")).toBeNull();
});

test("a Nora without the two actions who can't say how she is set up has Connections and Behaviour all the same, and each says what can't be read", async () => {
  for (const page of ["overview", "connections", "behaviour"] as const) {
    if (box?.isConnected) await gone();
    await open(page, { places: today, real: noSetup });
    expect(menu()).toEqual(["Overview", "People", "Groups and rooms", "Connections", "Behaviour", "Health", "This Nora", "Set up"]);
    expect([page, main().querySelector(".note.bad")?.textContent]).toEqual([page, expect.stringMatching(/can't be read right now/)]);
    expect(main().textContent).not.toContain("Nothing needs you");
    expect([page, main().textContent!.includes("Her accounts and keys can't be shown here yet")]).toEqual([page, false]);
  }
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

test("the instance is called Nora where nobody named it, and the page says so where the menu can't", async () => {
  await open("overview", { places: today });
  expect([box.querySelector(".cp-mark b")!.textContent, main().querySelector(".cp-of b")!.textContent]).toEqual(["Nora", "Nora"]);
});

test("every value of a row carries its name for whoever hears it", async () => {
  await open("rooms", { until: "tbody" });
  expect([main().querySelector("caption")!.textContent, [...main().querySelectorAll("thead th[scope=col]")].map((th) => th.textContent)]).toEqual(["Rooms", ["Room", "State", "Takes in", "Where people are", "Writes by herself"]]);
  expect(main().querySelector("thead [aria-hidden] th, th[aria-hidden]")).toBeNull();
});

/** A Nora from before any of these routes. */
const without = (...parts: string[]) => (url: URL) => (parts.some((part) => url.pathname === `/v1/management/${part}`) ? new Response(JSON.stringify({ error: "not_found" }), { status: 404 }) : null);
const older = without("settings", "connections", "doctrine-layers", "configuration-changes", "passes", "pass-counts", "usage", "prices");
test("where Nora has no route for a part yet the page says so in one quiet line, and shows the rest", async () => {
  await open("behaviour", { real: older });
  expect(main().textContent).toContain("Her settings can't be shown here yet.");
  expect(main().textContent).not.toContain("What she goes by");
  expect(main().textContent).toContain("Talkingtalker-large");
  expect(main().querySelector("[role=switch]")).not.toBeNull();
  for (const [page, says, real] of [["audit-log", ["What she did", "What she made, followed and liked", "What was changed"], older], ["audit-log", ["What she made, followed and liked"], () => null], ["usage", ["What it took"], older], ["usage", ["What the models cost"], without("prices")], ["connections", ["Her accounts and keys"], older]] as const) {
    await gone();
    await open(page, { real });
    expect([page, [...main().querySelectorAll(".unserved")].map((u) => u.textContent)]).toEqual([page, says.map((what) => `${what} can't be shown here yet.`)]);
    expect(main().querySelector(".note.bad")).toBeNull();
  }
  // Those that how she is set up names are there all the same.
  expect(main().querySelectorAll("tbody tr:not([data-group])")).toHaveLength(6);
});

test("a fault in how she is set up hides no page, and is said", async () => {
  await open("instance", { oneGroup: false, places: (all) => all.filter((p) => p.kind !== "instance"), real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect(menu()).toContain("This Nora");
  expect(main().textContent).toContain("How Nora is set up can't be read right now.");
  await gone();
  // Of a page that is switched it is then said that it can't be told, and never that it is off.
  await open("behaviour", { real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect([main().textContent!.includes("Whether Pictures is on can't be told right now."), main().querySelector("[aria-labelledby=feature-gallery]")]).toEqual([true, null]);
});

test("a setting says what it does, its value and where that comes from, and what runs until the next start", async () => {
  await open("behaviour");
  const row = (name: string) => [...main().querySelectorAll(".cp-sets li")].find((li) => li.querySelector("b")!.textContent === name)!.textContent;
  expect(row("Effort")).toMatch(/^EffortHow much she thinks.*Medium.?Set .* by Ines.*Runs now: Low\. From the next start: Medium\.$/);
  expect(row("Make pictures")).toMatch(/Default$/);
});

const fails = (name: string) => (url: URL) => (url.pathname === `/v1/management/${name}` ? new Response(FAULT, { status: 503 }) : null);
test("while her settings can't be read the models from how she is set up are there", async () => {
  await open("behaviour", { real: fails("settings") });
  expect([main().querySelector(".note.bad")!.textContent, main().textContent!.includes("Talkingtalker-large")]).toEqual([expect.stringContaining("Her settings can't be read right now."), true]);
});

test("that the versions of what she goes by can't be read or weren't recorded is said, and the rest is there", async () => {
  await open("behaviour", { real: fails("doctrine-layers") });
  const part = () => [...main().querySelectorAll("section")].find((s) => s.querySelector("h2")!.textContent === "What she goes by")!;
  expect([part().textContent, main().querySelectorAll(".cp-sets li").length > 5]).toEqual([expect.stringContaining("What she goes by can't be read right now."), true]);
  await gone();
  await open("behaviour", { real: (url) => (url.pathname.endsWith("doctrine-layers") ? new Response(JSON.stringify({ outcome: "ok", when: "2026-12-28T08:00:00Z", payload: { items: [], order: "authority", complete: false, next_cursor: null } })) : null) });
  expect(part().textContent).toBe("What she goes byWhich versions run can't be told right now.");
});

test("whoever may switch the pictures and not manage her settings is told her models, and no setting", async () => {
  await open("behaviour", { places: today });
  expect([main().querySelector("[role=switch]") !== null, main().textContent!.includes("Talkingtalker-large"), main().querySelector(".cp-sets, .unserved, .note")]).toEqual([true, true, null]);
});

test("a word that a page of the panel says is said in each language, and in its own script", async () => {
  const { PARTS, en, hant, hans } = await import("./words");
  // The parts are joined, so what two of them say by one name only the later one would say.
  expect(Object.keys(en)).toHaveLength(PARTS.reduce((all, part) => all + Object.keys(part.en).length, 0));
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

test("the name at the top leads to the other agents that run here, each at its own address, and of none is more told", async () => {
  await open("overview");
  for (const top of [box.querySelector(".cp-mark")!, main().querySelector(".cp-of")!]) {
    const name = top.querySelector("[data-slot=collapsible-trigger]")!;
    expect([name.textContent, name.getAttribute("aria-expanded"), top.querySelector("a")]).toEqual(["Nora Also running here", "false", null]);
    await press(name);
    expect([...top.querySelectorAll("li a")].map((a) => [a.textContent, a.getAttribute("href"), a.getAttribute("rel")])).toEqual([["Fern opens in a new tabfern.example", "https://fern.example/", "noopener noreferrer"]]);
  }
});

const plain = () => [box.querySelector(".cp-mark b")!.textContent, box.querySelectorAll(".others").length];
test("where Nora has no route for what else runs here her name is a name", async () => {
  await open("overview", { real: (url) => (url.pathname === "/v1/management/instances" ? new Response(JSON.stringify({ error: "not_found" }), { status: 404, headers: { "Content-Type": "application/json" } }) : null) });
  expect(plain()).toEqual(["Nora", 0]);
});

test("against a real Nora the name at the top reads the other agents from /v1/management/instances", async () => {
  const asked: string[] = [];
  await open("overview", {
    real: (url) => {
      asked.push(url.pathname);
      if (url.pathname !== "/v1/management/instances") return null;
      return new Response(JSON.stringify({
        outcome: "ok", when: "2026-12-28T08:00:00Z", from: { source: "management.instances", complete: true },
        payload: { items: [{ id: "moss", name: "Moss", url: "https://moss.example/" }], order: "id", complete: true, next_cursor: null },
      }), { headers: { "Content-Type": "application/json" } });
    },
  });
  expect(asked).toContain("/v1/management/instances");
  const top = box.querySelector(".cp-mark")!;
  await press(top.querySelector("[data-slot=collapsible-trigger]")!);
  expect([...top.querySelectorAll("li a")].map((a) => [a.textContent, a.getAttribute("href"), a.getAttribute("rel")])).toEqual([["Moss opens in a new tabmoss.example", "https://moss.example/", "noopener noreferrer"]]);
});

test("what else runs here is asked for only by whoever manages something of the whole of her, and is gone with that", async () => {
  let all = true;
  const { client } = await open("people", { places: (every) => (all ? every : every.filter((x) => x.id === "place-books" || x.parent === "place-books")) });
  expect(plain()).toEqual(["Nora", 2]);
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(plain()).toEqual(["Nora", 0]));
  await gone();
  const { client: other } = await open("people", { oneGroup: true });
  expect([plain(), other.getQueryCache().getAll().some((x) => x.queryKey[2] === "instances" && x.state.status !== "pending")]).toEqual([["Nora", 0], false]);
});

test("an address that a browser should not open is not led to", async () => {
  await answering(() => ({ instances: () => ({ complete: true, items: [{ id: "a", name: "A", url: "http://a.example/" }, { id: "b", name: "B", url: "javascript:alert(1)" }] }) }));
  await open("overview");
  expect(plain()).toEqual(["Nora", 0]);
});
