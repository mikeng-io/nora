import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Place } from "../api/managed";
import { box, button, controls, gone, main, menu, open, press, sees, standing } from "./inTest";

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
  const only = (action: string) => ({ places: (all: Place[]) => all.filter((p) => p.kind === "instance").map((p) => ({ ...p, actions: [action] as never })), real: (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "nothing_found", when: "2026-12-28T08:00:00Z", payload: null })) : null) });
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

const FAULT = JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null });
const noSetup = (url: URL) => (url.pathname === "/v1/system/setups" ? new Response(FAULT, { status: 503 }) : null);
/** The instance where nobody was given the two actions of the panel yet, and that nobody named. */
const today = (all: Place[]) => all.map((p) => (p.kind === "instance" ? { ...p, name: null, actions: ["manage_grants"] as never } : p));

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
  expect([box.querySelector(".cp-mark b")!.textContent, main().querySelector(".cp-of")!.textContent]).toEqual(["Nora", "Nora"]);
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

/** A Nora from before any of these routes. */
const older = (url: URL) => (/\/management\/(settings|doctrine-layers|configuration-changes|passes|pass-counts|usage)$/.test(url.pathname) ? new Response(JSON.stringify({ error: "not_found" }), { status: 404 }) : null);
test("where Nora has no route for a part yet the page says so in one quiet line, and shows the rest", async () => {
  await open("behaviour", { real: older });
  expect(main().textContent).toContain("Her settings can't be shown here yet.");
  expect(main().textContent).toContain("Talkingtalker-large");
  expect(main().querySelector("[role=switch]")).not.toBeNull();
  for (const [page, says, real] of [["activity", ["What she did", "The things she did beside that", "What was changed"], older], ["activity", ["The things she did beside that"], () => null], ["usage", ["What it took"], older], ["usage", [], () => null], ["connections", ["Her accounts and keys"], () => null]] as const) {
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
  await open("instance", { oneGroup: false, places: (all) => all.filter((p) => p.kind !== "instance"), real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect(menu()).toContain("This instance");
  expect(main().textContent).toContain("How Nora is set up can't be read right now.");
  await gone();
  // Of a page that is switched it is then said that it can't be told, and never that it is off.
  await open("behaviour", { real: (url) => (url.pathname === "/v1/system/setups" ? new Response(JSON.stringify({ outcome: "unavailable", when: "2026-12-28T08:00:00Z", payload: null }), { status: 503 }) : null) });
  expect([main().textContent!.includes("Whether Pictures is on can't be told right now."), main().querySelector("[role=switch]")]).toEqual([true, null]);
});

const row = (name: string) => [...main().querySelectorAll(".cp-sets li")].find((li) => li.querySelector("b")!.textContent === name)!.textContent;
test("a setting says what it does, its value and where that comes from, and what runs until the next start", async () => {
  await open("behaviour");
  expect(row("Effort")).toMatch(/^EffortHow much she thinks.*MediumSet .* by Ines.*Runs now: Low\. From the next start: Medium\.$/);
  expect(row("Time zone")).toMatch(/Asia\/Hong_KongDefault$/);
  expect(row("Model provider")).toMatch(/openrouterSet [^b]*$/);
  expect(row("Search service")).toMatch(/TavilyDefault“brave” is stored\. This version of Nora doesn't take it, so Tavily holds\.$/);
  expect(main().textContent).toMatch(/CharacterVersion 3f9a1c loaded /);
  // Nobody is told how it runs where that is not known, and here it is.
  expect(main().querySelector("[role=status].note")).toBeNull();
  // What can't be changed yet is no control.
  expect(controls().map((c) => c.getAttribute("aria-labelledby"))).toEqual(["feature-gallery"]);
});

test("a setting that the host's file holds, one that has to be set and what runs unknown are each said", async () => {
  const sample = await import("../api/sample/settings"), all = sample.settings();
  vi.doMock("../api/sample/settings", () => ({ ...sample, settings: () => all.map((s) => (s.id === "llm.model" ? { ...s, value: null, standard: true, runs_known: false, runs: null } : s.id === "search.enabled" ? { ...s, at_host: true, changed_at: null, changed_by: null } : s)) }));
  await open("behaviour");
  expect(row("Main model")).toMatch(/Not set\. She needs one\.$/);
  expect(row("Search the web")).toMatch(/OnHeld by the file on Nora's own machine$/);
  expect(main().querySelector("[role=status].note")!.textContent).toContain("What runs now isn't known until Nora has started again.");
  vi.doUnmock("../api/sample/settings");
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

test("of a key it is told since when and by whom, and there is no field with anything in it", async () => {
  await open("connections");
  const way = (name: string) => [...main().querySelectorAll(".cp-way")].find((li) => li.querySelector("b")!.textContent === name)!;
  expect(way("Maps").textContent).toMatch(/Given .*, by Theo/);
  expect(way("Web search").textContent).toBe("Web searchNot set up");
  expect(controls().map((c) => c.textContent)).toEqual(["Link again"]);
});

test("a word that a page of the panel says is said in each language, and in its own script", async () => {
  const [{ en }, { hant }, { hans }] = await Promise.all([import("./words/en"), import("./words/zh-Hant"), import("./words/zh-Hans")]);
  const blanks = (text: string) => [...new Set(text.match(/\{\w+\}/g))].sort();
  for (const words of [hant, hans]) for (const [key, text] of Object.entries(words)) expect([key, blanks(text), text.trim() !== ""]).toEqual([key, blanks(en[key as keyof typeof en]), true]);
  const decoded = (encoding: string, first: number, last: number) => { const d = new TextDecoder(encoding), all = new Set<string>(); for (let a = first; a <= last; a++) for (let b = encoding === "big5" ? 0x40 : 0xa1; b <= 0xfe; b++) all.add(d.decode(new Uint8Array([a, b]))); return all; };
  const { settings } = await import("../api/sample/settings"), declared = (l: "zh-Hant-HK" | "zh-Hans") => JSON.stringify(settings().map((s) => s.words[l]));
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
