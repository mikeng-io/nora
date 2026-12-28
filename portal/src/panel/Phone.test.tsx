// What the panel is on a phone (docs/design/web/control-panel.md#on-a-phone). Everywhere else it is as the other files here have it.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { expect, test, vi } from "vitest";
import { answering, at, box, button, choose, gone, main, open, press, proven, sees, type } from "./inTest";

const texts = (all: Iterable<Element>) => [...all].map((e) => e.textContent);
const foot = () => box.querySelector(".cp-bar")!;
const setting = (id: string) => main().querySelector(`[data-setting="${id}"]`)!;
const below = () => document.querySelector<HTMLElement>(".cp-below");
/** Presses a row where its name is, which all of it does. */
const row = (within: Element) => press(within.querySelector(".cp-over"));
const fold = (name: string) => [...main().querySelectorAll(".cp-fold")].find((f) => f.querySelector("h2 span")!.textContent === name)!;
const phone = { phone: true };

test("the foot says which page of which Nora is open, and holds the search and the list of all pages, with the other agents in it", async () => {
  await open("behaviour", phone);
  expect([foot().querySelector("b")!.textContent, foot().querySelector("small")!.textContent, foot().querySelector("a")]).toEqual(["Behaviour", "Nora", null]);
  await press(button(foot(), "Go to a page, setting, room or connection"));
  expect((await import("../shell/Jump")).jump.get()).toBe(true);
  await press(foot().querySelector("[aria-haspopup=menu]"));
  expect(texts(foot().querySelectorAll("[role=menuitem]"))).toEqual(["Back to the portal", "Overview", "People", "Groups and rooms", "Connections", "Behaviour (open now)", "Activity", "Usage", expect.stringMatching(/^Health/), "This instance", "Set up", expect.stringMatching(/^Fern/), "Nora"]);
});

test("on one thing of a page the foot has its name, and all of that is the way back to the page", async () => {
  await open("connections", { ...phone, item: "whatsapp" });
  const back = foot().querySelector("a")!;
  expect([main().querySelector("h1")!.textContent, back.querySelector("b")!.textContent, back.querySelector("small")!.textContent, back.getAttribute("href"), back.getAttribute("aria-label")]).toEqual(["WhatsApp", "WhatsApp", "Connections", "/panel/connections", "Back to Connections"]);
});

test("nothing of a page ends under the foot, and none of it is as low as a finger can't hit", () => {
  const css = readFileSync(join(import.meta.dirname, "panel.css"), "utf8"), px = (of: RegExp) => Number(of.exec(css)![1]);
  const high = px(/\.cp-bar \{[^}]*height: calc\((\d+)px \+ env\(safe-area-inset-bottom\)\)/);
  expect(px(/\.frame\.solo \.main > \.in\.cp, \.in\.cp \{[^}]*calc\((\d+)px \+ env\(safe-area-inset-bottom\)\)/)).toBeGreaterThan(high);
  // What the keyboard comes to is scrolled clear of it too.
  expect(px(/scroll-padding-block: 16px calc\((\d+)px/)).toBeGreaterThan(high);
  for (const of of [/\.cp-entry:is\(\[data-slot\]\) \{[^}]*min-height: (\d+)px/, /\[data-slot=collapsible-trigger\] \{[^}]*min-height: (\d+)px/, /\.cp-bar > \.ib \{[^}]*height: (\d+)px/, /\.cp-any \.cp-way-of, \.cp-turn \{[^}]*min-height: (\d+)px/]) expect(px(of)).toBeGreaterThanOrEqual(44);
});

test("the Overview says how she is, what needs somebody and three numbers, and has one line for each of the rest", async () => {
  await open("overview", { ...phone, until: ".cp-fold" });
  const [how, needs, tiles, folds] = [".cp-how", ".cp-needs", ".cp-tiles", ".cp-folds"].map((s) => main().querySelector(s)!);
  for (const [a, b] of [[how, needs], [needs, tiles], [tiles, folds]] as const) expect(a!.compareDocumentPosition(b!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(texts(tiles!.querySelectorAll("h3"))).toEqual(["Messages answered", "Time to answer", "Cost at list price"]);
  expect(texts(folds!.querySelectorAll("h2"))).toEqual(["Connections1 needs a look", "Health5 of 7 work", expect.stringMatching(/^What she did\d+ failed$/), expect.stringMatching(/^When she is busy\d\d:00–\d\d:00$/), "What it went to", "Groups2", expect.stringMatching(/^Last changes/)]);
  // No list, no chart and none of their tables until one is asked for.
  expect(main().querySelectorAll(".cp-folds :is(ul, ol, table, .cp-chart)")).toHaveLength(0);
});

test("a line of the Overview unfolds to all that its card has, reads only then, and is still unfolded when one comes back", async () => {
  const asked: string[] = [];
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { asked.push(of[1]); return usage(...of); } }));
  await open("overview", { ...phone, until: ".cp-fold" });
  expect(asked).not.toContain("job");
  await press(fold("What it went to").querySelector("h2 button"));
  await sees(() => expect(fold("What it went to").textContent).toContain("Reflecting"));
  expect(asked).toContain("job");
  expect(fold("What it went to").querySelector(".cp-go")!.getAttribute("href")).toBe("/panel/usage");
  await gone();
  await open("overview", { ...phone, until: ".cp-fold" });
  expect(fold("What it went to").querySelector("h2 button")!.getAttribute("aria-expanded")).toBe("true");
  await press(fold("What it went to").querySelector("h2 button"));
  expect(fold("What it went to").querySelector("h2 button")!.getAttribute("aria-expanded")).toBe("false");
});

test("that a card can't be read is said on its line, for nobody would unfold it to find that out", async () => {
  await answering(() => ({ connections: () => { throw new Error("no line"); } }));
  await open("overview", { ...phone, until: ".cp-fold" });
  await sees(() => expect(fold("Connections").querySelector("h2")!.textContent).toBe("ConnectionsCan't be read"));
});

test("a number opens to what it is of, how it was before and the page that has all of it", async () => {
  await open("overview", { ...phone, until: ".cp-fold" });
  expect(main().querySelector(".cp-tiles")!.textContent).not.toContain("full days");
  await press(button(main(), "Messages answered"));
  await sees(() => expect(below()?.textContent).toContain("in 13 full days"));
  expect([below()!.querySelector("h2")!.textContent, below()!.textContent!.includes("Private rooms, and work for no single group"), below()!.querySelector(".cp-go")!.getAttribute("href")]).toEqual(["Messages answered", true, "/panel/activity"]);
});

test("a setting is one row with its name and value, and opens to what it does, who set it and the way back to the default", async () => {
  await open("behaviour", phone);
  expect(setting("llm.reasoning_effort").textContent).toBe("EffortRuns now: LowMedium");
  expect(main().textContent).not.toContain("Back to the default");
  await row(setting("llm.reasoning_effort"));
  await sees(() => expect(below()).not.toBeNull());
  expect(at.search).toEqual({ show: "llm.reasoning_effort" });
  for (const says of ["How much she thinks before she answers.", "From the next start: Medium.", "Nora starts anew with each release", "by Ines", "Back to the default"]) expect(below()!.textContent).toContain(says);
  // All that can be chosen is in sight, and what holds is marked.
  expect([texts(below()!.querySelectorAll("label")), below()!.querySelector("[role=radio][aria-checked=true]")!.closest("label")!.textContent]).toEqual([["None", "Minimal", "Low", "Medium", "High", "Very high", "Maximum"], "Medium"]);
  await press(button(below()!, "Close"));
  await sees(() => expect(below()).toBeNull());
  expect(at.search).toEqual({});
});

test("a switch in a row changes nothing by itself: what follows is asked from below, and it counts once it is saved, which its row says", async () => {
  await open("behaviour", phone);
  await proven();
  const turn = () => setting("search.enabled").querySelector("[role=switch]")!, was = turn().getAttribute("aria-checked");
  await press(turn());
  await sees(() => expect(below()?.textContent).toContain("From On to Off."));
  await press(button(below()!, "Leave it as it is"));
  await sees(() => expect(below()).toBeNull());
  expect([turn().getAttribute("aria-checked"), setting("search.enabled").querySelector("[role=status]")!.textContent]).toEqual([was, ""]);
  await press(turn());
  await sees(() => expect(below()).not.toBeNull());
  await press(button(below()!, "Save"));
  await sees(() => expect(setting("search.enabled").querySelector("[role=status]")!.textContent).toBe("Saved"));
  await sees(() => expect(below()).toBeNull());
  expect(turn().getAttribute("aria-checked")).toBe("false");
});

test("what is on its way stays open until it is answered, for the answer is said there", async () => {
  await open("behaviour", phone);
  await proven();
  (await import("../api/demo")).demo.next.set("never");
  await press(setting("search.enabled").querySelector("[role=switch]"));
  await sees(() => expect(below()).not.toBeNull());
  await press(button(below()!, "Save"));
  await sees(() => expect(below()!.textContent).toContain("On its way."));
  await act(async () => { below()!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
  expect([below()!.textContent!.includes("On its way."), button(below()!, "Close")!.hasAttribute("disabled")]).toEqual([true, true]);
});

test("a setting's own address opens it, and closed it leaves the page", async () => {
  await open("behaviour", { ...phone, item: "llm.model" });
  await sees(() => expect(below()?.querySelector("h2")!.textContent).toBe("Main model"));
  await press(button(below()!, "Close"));
  await sees(() => expect(below()).toBeNull());
  expect(setting("llm.model")).not.toBeNull();
});

test("people are a list, each with the way to a page of their own, and no board of rooms and marks", async () => {
  await open("people", { ...phone, until: ".cp-souls" });
  expect([main().querySelector("table"), main().querySelector(".manage-legend")]).toEqual([null, null]);
  const ada = [...main().querySelectorAll(".cp-souls li")].find((l) => l.textContent!.startsWith("Ada"))!;
  expect([ada.textContent, ada.querySelector("a")!.getAttribute("href")]).toEqual(["AdaCrag club and 1 more", "/panel/people/person-ada"]);
  expect(texts(main().querySelectorAll(".cp-souls .cp-over")).at(-1)).toBe("Anyone else");
});

test("with a room chosen it is told who was given what there and from where, and apart from them who has nothing there", async () => {
  await open("people", { ...phone, until: ".cp-souls" });
  await choose("Room", "#topos in Crag club");
  const [has, none] = [...main().querySelectorAll(".cp-souls")], told = (name: string) => [...has!.querySelectorAll("li")].find((l) => l.textContent!.startsWith(name))?.textContent;
  expect(at.search.show).toBeTruthy();
  // Given there and for all around it, and shut out of all around it.
  expect(told("Ada")).toMatch(/^AdaGiven here.*Look in all of Crag club.*Talk$/);
  expect(told("Bo")).toMatch(/Shut out in all of Friends.*Shut out$/);
  expect([main().querySelector("section h2")!.textContent, none!.textContent!.includes("Jonas"), told("Jonas")]).toEqual(["Nothing given", true, undefined]);
});

test("one person has the page to themselves: what they may, place by place, under their name", async () => {
  await open("people", { ...phone, item: "person-ada", until: ".person1" });
  expect([texts(main().querySelectorAll("h1")), main().querySelector(".cp-souls"), foot().querySelector("a b")!.textContent, foot().querySelector("a")!.getAttribute("href")]).toEqual([["Ada"], null, "Ada", "/panel/people"]);
  expect(main().querySelector(".person1")!.textContent).toContain("All of Crag club");
  await gone();
  await open("people", { ...phone, item: "person-nobody", until: "[role=status]" });
  await sees(() => expect(main().textContent).toContain("Nobody here has that name."));
});

test("where there is room for the board, the address of one person opens their row in it", async () => {
  await open("people", { item: "person-ada", until: "[data-sent]" });
  expect(main().querySelector("[data-sent]")!.getAttribute("data-sent")).toBe("/panel/people");
});

test("what is looked for among the settings leaves the rows that fit", async () => {
  await open("behaviour", phone);
  await type(main().querySelector("input[type=search]"), "voice");
  await vi.waitFor(() => expect(texts(main().querySelectorAll("[data-setting]:not([hidden]) .cp-over"))).toEqual(["Listen to voice notes", "Speak in voice channels", "Voice"]));
});
