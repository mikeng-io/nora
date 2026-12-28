// What the panel is on a phone (docs/design/web/control-panel.md#on-a-phone). Everywhere else it is as the other files here have it.
import { join } from "node:path";
import { act } from "react";
import { expect, test, vi } from "vitest";
import { sheet } from "../testSheet";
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
  expect(texts(foot().querySelectorAll("[role=menuitem]"))).toEqual(["Back to the portal", "Overview", "People", "Groups and rooms", "Connections", "Behaviour (open now)", "Audit log", "Usage", expect.stringMatching(/^Health/), "This instance", "Set up", expect.stringMatching(/^Fern/), "Nora"]);
});

test("on one thing of a page the foot has its name, and all of that is the way back to the page", async () => {
  await open("connections", { ...phone, item: "whatsapp" });
  const back = foot().querySelector("a")!;
  expect([main().querySelector("h1")!.textContent, back.querySelector("b")!.textContent, back.querySelector("small")!.textContent, back.getAttribute("href"), back.querySelector(".sr")!.textContent]).toEqual(["WhatsApp", "WhatsApp", "Connections", "/panel/connections", "Back to Connections"]);
});

test("nothing of a page ends under the foot, and none of it is as low as a finger can't hit", () => {
  const css = sheet(join(import.meta.dirname, "panel.css")), px = (of: RegExp) => Number(of.exec(css)![1]);
  const high = px(/\.cp-bar \{[^}]*height: calc\((\d+)px \+ env\(safe-area-inset-bottom\)\)/);
  expect(px(/\.frame\.solo \.main > \.in\.cp, \.in\.cp \{[^}]*calc\((\d+)px \+ env\(safe-area-inset-bottom\)\)/)).toBeGreaterThan(high);
  // What the keyboard comes to is scrolled clear of it too.
  expect(px(/scroll-padding-block: 16px calc\((\d+)px/)).toBeGreaterThan(high);
  for (const of of [/\.cp-entry:is\(\[data-slot\]\) \{[^}]*min-height: (\d+)px/, /\[data-slot=collapsible-trigger\] \{[^}]*min-height: (\d+)px/, /\.cp-bar > \.ib \{[^}]*height: (\d+)px/, /\.cp-any \.cp-way-of, \.cp-turn \{[^}]*min-height: (\d+)px/, /\.cp-server-head\) \.cp-entry \{[^}]*min-height: (\d+)px/, /\.cp-doing > div:not\(\.cp-another\)\) > \[data-slot=button\] \{[^}]*height: (\d+)px/, /:not\(\[data-open\]\) \.cp-step \{[^}]*min-height: (\d+)px/]) expect(px(of)).toBeGreaterThanOrEqual(44);
});

test("the Overview says how she is, what needs somebody and three numbers, and has one line for each of the rest", async () => {
  await open("overview", { ...phone, until: ".cp-fold" });
  const [how, needs, tiles, folds] = [".cp-how", ".cp-needs", ".cp-tiles", ".cp-folds"].map((s) => main().querySelector(s)!);
  for (const [a, b] of [[how, needs], [needs, tiles], [tiles, folds]] as const) expect(a!.compareDocumentPosition(b!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(texts(tiles!.querySelectorAll("h3"))).toEqual(["Messages answered", "Time to answer", "Cost at list price"]);
  expect(texts(folds!.querySelectorAll("h2"))).toEqual(["Connections1 needs a look", "Health11 of 14 parts work", expect.stringMatching(/^What she did\d+ failed$/), expect.stringMatching(/^When she is busy\d\d:00–\d\d:00$/), "What it went to", "Groups2", expect.stringMatching(/^Last changes/)]);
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

test("what can't be read of what she did is said on each line that would tell it, and of what is read only unfolded once that was tried", async () => {
  await answering(({ usage }) => ({ counts: () => { throw new Error("no line"); }, usage: (...of: Parameters<typeof usage>) => { if (of[1] === "job") throw new Error("no line"); return usage(...of); } }));
  await open("overview", { ...phone, until: ".cp-fold" });
  const says = (name: string) => fold(name).querySelector("h2 .small")?.textContent;
  await sees(() => expect(["What she did", "When she is busy", "Groups"].map(says)).toEqual(Array(3).fill("Can't be read")));
  expect(says("What it went to")).toBeUndefined();
  await press(fold("What it went to").querySelector("h2 button"));
  await sees(() => expect(says("What it went to")).toBe("Can't be read"));
  await press(fold("What it went to").querySelector("h2 button"));
  expect(says("What it went to")).toBe("Can't be read");
});

test("a line that can't be read anew says from when it is what it still says", async () => {
  let dead = false;
  const vital = await import("../api/sample/health");
  vi.doMock("../api/sample/health", () => ({ ...vital, healthList: () => { if (dead) throw new Error("no line"); return vital.healthList(); } }));
  await answering(({ counts, connections }) => ({ counts: (...of: Parameters<typeof counts>) => { if (dead) throw new Error("no line"); return counts(...of); }, connections: () => { if (dead) throw new Error("no line"); return connections(); } }));
  const { client } = await open("overview", { ...phone, until: ".cp-fold" }), says = (name: string) => fold(name).querySelector("h2 .small")!.textContent;
  expect([says("Connections"), says("Groups")]).toEqual(["1 needs a look", "2"]);
  dead = true;
  await act(async () => { await client.invalidateQueries(); });
  await sees(() => expect([says("Connections"), says("Groups"), says("What she did")]).toEqual([expect.stringMatching(/^1 needs a lookas of .*\d\d:\d\d$/), expect.stringMatching(/^2as of .*\d\d:\d\d$/), expect.stringMatching(/^\d+ failedas of .*\d\d:\d\d$/)]));
  // How she is now is another matter: nothing of before is said of it.
  expect(says("Health")).toBe("Can't be read");
});

test("a number that isn't all of it says so where it stands, and why where it opens", async () => {
  const wrong = () => [...main().querySelectorAll(".cp-tile")].map((t) => [t.querySelector("h3")!.textContent, t.querySelector(".cp-wrong")?.textContent]);
  let lacks = 0;
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const all = usage(...of); return { ...all, items: all.items.map((i) => ({ ...i, calls_without_tokens: lacks, calls_without_price: lacks, failed_calls: 2 * lacks })) }; } }));
  await open("usage", { ...phone, until: ".cp-tile" });
  expect(wrong()).toEqual([["Cost at list price", undefined], ["Tokens", undefined], ["Calls", undefined]]);
  await gone();
  lacks = 1;
  await open("usage", { ...phone, until: ".cp-tile" });
  expect(wrong()).toEqual([["Cost at list price", "Incomplete"], ["Tokens", "Incomplete"], ["Calls", expect.stringMatching(/^\d+ failed$/)]]);
  await press(button(main(), "Cost at list price"));
  await sees(() => expect(below()?.textContent).toContain("Some of it is missing: calls without a price"));
  await gone();
  await open("overview", { ...phone, until: ".cp-tile" });
  expect(wrong()).toEqual([["Messages answered", undefined], ["Time to answer", undefined], ["Cost at list price", "Incomplete"]]);
});

test("a number opens to what it is of, how it was before and the page that has all of it", async () => {
  await open("overview", { ...phone, until: ".cp-fold" });
  expect(main().querySelector(".cp-tiles")!.textContent).not.toContain("full days");
  await press(button(main(), "Messages answered"));
  await sees(() => expect(below()?.textContent).toContain("in 13 full days"));
  expect([below()!.querySelector("h2")!.textContent, below()!.textContent!.includes("Private rooms, and work for no single group"), below()!.querySelector(".cp-go")!.getAttribute("href")]).toEqual(["Messages answered", true, "/panel/audit-log"]);
});

test("a setting is one row with its name and value, and opens to what it does, who set it and the way back to the default", async () => {
  await open("behaviour", phone);
  expect(setting("llm.reasoning_effort").textContent).toBe("EffortRuns now: LowMedium");
  expect(main().textContent).not.toContain("Back to the default");
  await row(setting("llm.reasoning_effort"));
  await sees(() => expect(below()).not.toBeNull());
  expect(at.search).toEqual({ over: "llm.reasoning_effort" });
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
  await open("people", { item: "person-ada", until: ".where" });
  const opened_ = [...main().querySelectorAll(".soul [aria-expanded=true]")].map((b) => b.closest(".soul")!.querySelector("b")!.textContent);
  expect([opened_, main().querySelector("[data-sent]")]).toEqual([["Ada"], null]);
});

test("what is looked for among the settings leaves the rows that fit", async () => {
  await open("behaviour", phone);
  await type(main().querySelector("input[type=search]"), "voice");
  await vi.waitFor(() => expect(texts(main().querySelectorAll("[data-setting]:not([hidden]) .cp-over"))).toEqual(["Listen to voice notes", "Speak in voice channels", "Voice"]));
});

/* the pages with a list, and what one of it opens to */

/** The rows of a list, each as its name, what it says and what it comes to. */
const lines = (within: Element) => [...within.querySelectorAll(".cp-entry")].map((e) => ["[data-slot=item-title]", "[data-slot=item-description]", ".cp-worth"].map((s) => e.querySelector(s)?.textContent ?? ""));
/** The lists of a page by what stands over them. */
const lists = () => Object.fromEntries([...main().querySelectorAll(".cp-part")].map((s) => [s.querySelector("h2")?.textContent ?? s.querySelector(".cp-over")!.textContent, s]));
const names = (within: Element) => lines(within).map(([name]) => name);
const line = (name: string, within: Element = main()) => [...within.querySelectorAll(".cp-entry")].find((e) => e.querySelector("[data-slot=item-title]")!.textContent === name)!;

test("rooms are a list with what she does in each in words, a server with its own below it, and adding one comes after them", async () => {
  await open("rooms", { ...phone, until: ".cp-lines" });
  const { "Sunday hikers": loose, "Add a room": more } = lists(), server = main().querySelector(".cp-part:has(.cp-server-head)")!;
  expect(main().querySelector(".rooms, .columns, .cp-lead")).toBeNull();
  expect(lines(loose!)).toEqual(expect.arrayContaining([["Sunday hikers", "Takes in everything, may tell where people are, writes by herself", ""], ["Kyoto in March", "Takes in what is said to her", ""], ["Sunday table", "", "Waits for a sign"]]));
  expect([server.querySelector("h2 a")!.textContent, names(server)]).toEqual(["Crag club", ["#general", "#topos", "#lifts", "#summer-trip"]]);
  expect(names(more!)).toEqual(["Add a room", "Add a group", "Change this group"]);
  expect(server.compareDocumentPosition(more!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("a list is narrowed from below, and its button says by how many", async () => {
  await open("rooms", { ...phone, until: ".cp-lines" });
  expect(main().querySelector("[role=combobox]")).toBeNull();
  await press(button(main(), "Filters and order"));
  await sees(() => expect(below()).not.toBeNull());
  await choose("Service", "Discord", below()!);
  // Narrowed, a room stays below its server, which says whose it is once.
  await vi.waitFor(() => expect(lines(main().querySelector(".cp-lines")!)[0]).toEqual(["#general", "Takes in everything", ""]));
  await press(button(below()!, "Close"));
  await sees(() => expect(below()).toBeNull());
  await press(button(main(), "Filters and order (1)"));
  await press(button(below()!, "Clear filters"));
  await vi.waitFor(() => expect(names(main())).toContain("Flat 12"));
});

test("a few rooms have no filters, and can be put in order all the same", async () => {
  await open("rooms", { ...phone, until: ".cp-lines", places: (all) => all.filter((x) => x.kind !== "room" || ["room-hikers", "room-flat", "room-kyoto"].includes(x.id)) });
  expect([main().querySelector("input[type=search]"), main().querySelectorAll("[role=combobox]").length]).toEqual([null, 0]);
  await press(button(main(), "Order")!);
  await choose("Order", "Room", below()!);
  const rooms = names(main().querySelector(".cp-lines")!);
  expect([rooms.length > 1, rooms]).toEqual([true, rooms.toSorted((a, b) => a!.localeCompare(b!))]);
});

test("how she is in a room is changed one thing at a time from below, and its row says that it was saved", async () => {
  await open("rooms", { ...phone, item: "room-hikers", until: ".cp-lines" });
  await proven();
  expect(lines(lists()["How she is there"]!).map(([name, , is]) => [name, is])).toEqual([["What she calls it", "Sunday hikers"], ["What it is for", expect.stringContaining("Walks")], ["Takes in", "Everything"], ["Where people are", "May be told"], ["Writes by herself", ""], ["May use", expect.stringContaining("Weather")]]);
  expect(main().querySelector(".cp-how-set, .cp-saves, textarea, input.cp-text")).toBeNull();
  const pick = async (what: string) => { await press(line("Takes in").querySelector(".cp-over")); await sees(() => expect(below()).not.toBeNull()); await press([...below()!.querySelectorAll("label")].find((l) => l.textContent === what)!.querySelector("[role=radio]")); };
  expect(below()).toBeNull();
  await pick("What is said to her");
  await press(button(below()!, "Leave it as it is"));
  await sees(() => expect(below()).toBeNull());
  expect(lines(line("Takes in").parentElement!)).toEqual([["Takes in", "", "Everything"]]);
  // Left, nothing of it is meant any more.
  await press(line("Takes in").querySelector(".cp-over"));
  await sees(() => expect(below()?.querySelector("[role=radio][aria-checked=true]")!.closest("label")!.textContent).toBe("Everything"));
  expect(button(below()!, "Save")).toBeUndefined();
  await press(button(below()!, "Close"));
  await sees(() => expect(below()).toBeNull());
  await pick("What is said to her");
  await press(button(below()!, "Save"));
  await sees(() => expect(lines(line("Takes in").parentElement!)).toEqual([["Takes in", "Saved", "What is said to her"]]));
  await sees(() => expect(below()).toBeNull());
});

test("what a room has from its server is said beside what holds, and a switch in a row asks from below as well", async () => {
  await open("rooms", { ...phone, item: "room-crag-lifts", until: ".cp-lines" });
  await proven();
  expect(lines(lists()["How she is there"]!)).toEqual(expect.arrayContaining([["Where people are", "As its server", "Never told"]]));
  await press(line("Writes by herself").querySelector("[role=switch]"));
  await sees(() => expect(below()?.textContent).toContain("Sunday hikers is no longer the room she writes in by herself."));
  expect(button(below()!, "Save")).toBeDefined();
});

test("connections begin with those that need somebody, each with why, and none of them stands there twice", async () => {
  await open("connections", { ...phone, until: ".cp-lines" });
  const all = lists();
  expect(Object.keys(all)).toEqual(["1 needs a look", "Where people reach her", "What she works with", "Not connected"]);
  expect(lines(all["1 needs a look"]!)).toEqual([["WhatsApp", "Needs youWhat is written on WhatsApp doesn't reach her, and she can't answer there. Its account was signed out. Connect it again to have it back.", ""]]);
  expect(names(main()).filter((n) => n === "WhatsApp")).toHaveLength(1);
  expect(lines(all["Where people reach her"]!)).toContainEqual(["Discord", expect.stringMatching(/^Last message: .* ago$/), "Works"]);
  // Its account and its key stand at its own page.
  expect(main().textContent).not.toMatch(/nora_sample_bot|Given/);
  await press(button(main(), "Order")!);
  await choose("Order", "Service", below()!);
  // Put in another order they are one list.
  await vi.waitFor(() => expect([main().querySelectorAll(".cp-lines").length, names(main())]).toEqual([1, names(main()).toSorted((a, b) => a!.localeCompare(b!))]));
});

test("the audit log is a list for each day that leads to the page of each thing, tells what came of it and says how it ended only if something is to be said of that", async () => {
  await open("audit-log", { ...phone, until: ".cp-lines" });
  expect([Object.keys(lists())[0], main().querySelector("table")]).toEqual(["Today", null]);
  const time = /^\d\d:\d\d/, told = (what: string) => lines(main()).find(([name]) => name!.startsWith(what))!.slice(1);
  expect(told("Looked back at 14 new messages")).toEqual([expect.stringMatching(/^\d\d:\d\d, Friends · Learned 6 things, planned 1\.$/), ""]);
  expect(told("Didn't answer a message.")).toEqual([expect.stringMatching(/^\d\d:\d\d, Book circle · no answer from the model$/), "Failed"]);
  // Its name says already that she was restarted, so here stands what it was at.
  expect(told("Interrupted when Nora restarted.")).toEqual([expect.stringMatching(/^\d\d:\d\d, Friends · She was looking back at 12 new messages and 1 post\. Checked her memory\.$/), "Failed"]);
  expect(told("Set “Effort”")).toEqual([expect.stringMatching(/^\d\d:\d\d, Ines$/), ""]);
  expect([...main().querySelectorAll(".cp-entry")].every((e) => time.test(e.querySelector("[data-slot=item-description]")!.textContent!))).toBe(true);
  const links = [...main().querySelectorAll<HTMLAnchorElement>(".cp-entry a")].map((a) => a.getAttribute("href")!);
  expect([links.filter((x) => x.includes("audit-log/pass-")).length > 5, links.some((x) => x.includes("audit-log/change-"))]).toEqual([true, true]);
  // Of an act there is no page, so what there is to tell of it opens from below.
  await press(line("Revised a document.").querySelector("button"));
  await sees(() => expect(below()!.textContent).toMatch(/Where.*Friends.*Who.*Nora/));
  await press(button(below()!, "Close"));
  await press(button(main(), "Filters"));
  await sees(() => expect([...below()!.querySelectorAll("[role=combobox]")].map((c) => c.getAttribute("aria-label"))).toEqual(["Result", "Kind", "Group", "Who", "Day"]));
});

test("one pass begins with what happened and what came of it, and how it went is folded below", async () => {
  await open("audit-log", { ...phone, until: ".cp-lines a" });
  const href = main().querySelector(".cp-lines a[href*=pass-]")!.getAttribute("href")!;
  await gone();
  await open("audit-log", { ...phone, item: decodeURIComponent(href.split("/").at(-1)!), until: ".log-fold" });
  const order = ["h1", ".log-more", ".log-parts", ".log-fold"].map((x) => main().querySelector(x)!);
  expect(order.slice(1).every((x, i) => order[i]!.compareDocumentPosition(x) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
  expect(main().querySelector(".log-steps")).toBeNull();
});

test("usage is three numbers and a line for each of the rest, and what is folded is read once it is unfolded", async () => {
  const asked: string[] = [];
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { asked.push(of[1]); return usage(...of); } }));
  await open("usage", { ...phone, until: ".cp-fold" });
  expect([texts(main().querySelectorAll(".cp-tile h3")), texts(main().querySelectorAll(".cp-fold h2 span:first-child"))]).toEqual([["Cost at list price", "Tokens", "Calls"], ["Each day", "Tokens by model", "By job, model, group or day", "Private rooms", "What each model costs"]]);
  // The sentence on top is in sight, so what it is made of is read: each day, and the jobs.
  expect([new Set(asked), main().querySelector("table, ul, .cp-chart")]).toEqual([new Set(["day", "job"]), null]);
  // Under the name of the page no step of its headings is left out.
  expect([...main().querySelectorAll("h1, h2, h3")].slice(0, 3).map((h) => h.tagName)).toEqual(["H1", "H2", "H3"]);
  await press(button(main(), "Tokens"));
  await sees(() => expect(below()?.textContent).toMatch(/came from the cache.*about four letters/));
  await press(button(below()!, "Close"));
  const split = fold("By job, model, group or day");
  await press(split.querySelector("h2 button"));
  await sees(() => expect(names(split)).toContain("Answering people"));
  expect(asked).toContain("job");
  expect(split.querySelector("table")).toBeNull();
  await press(line("Answering people", split).querySelector("button"));
  await sees(() => expect(texts(below()!.querySelectorAll("dt"))).toEqual(["Calls", "Tokens in", "of those, from the cache", "Tokens out", "Cost at list price"]));
});

test("what a model costs is a row that leads to its own page", async () => {
  await open("usage", { ...phone, until: ".cp-fold" });
  const prices = fold("What each model costs");
  await press(prices.querySelector("h2 button"));
  await sees(() => expect(lines(prices)).toContainEqual(["talker-large", expect.stringMatching(/US\$1\.10 · US\$0\.11 · US\$4\.40/), "List price"]));
  expect(line("talker-large", prices).querySelector("a")!.getAttribute("href")).toBe("/panel/prices/talker-large");
});

test("health begins with what does not work and why, and reads the days before of the rest only when one is opened", async () => {
  const asked: string[] = [], vital = await import("../api/sample/health");
  vi.doMock("../api/sample/health", () => ({ ...vital, interruptionList: (...of: Parameters<typeof vital.interruptionList>) => { asked.push(of[0]); return vital.interruptionList(...of); } }));
  vi.resetModules();
  await open("health", { ...phone, until: ".cp-lines" });
  const [off, rest] = [...main().querySelectorAll(".cp-lines")];
  expect([main().querySelector(".cp-how")!.textContent, main().querySelector(".weft"), names(off!), main().querySelector(".cp-part h2")!.textContent]).toEqual(["WhatsApp needs you.", null, ["WhatsApp", "File storage", "Her computer"], "11 of 14 parts work"]);
  expect(lines(off!)[0]![1]).toMatch(/^Needs you, down for \d+ hours?What is written on WhatsApp doesn't reach her/);
  expect(names(rest!)).toHaveLength(11);
  expect(asked.toSorted()).toEqual(["computer", "files", "platform.whatsapp"]);
  await row(line("Signal", rest!));
  await sees(() => expect(below()?.querySelector(".seam")).not.toBeNull());
  expect([asked.includes("platform.signal"), below()!.textContent!.includes("90 days ago")]).toEqual([true, true]);
});

test("of this Nora whoever looks after her is a row that leads to that person's own page", async () => {
  await open("instance", { ...phone, until: ".cp-lines" });
  expect(lines(lists()["Who looks after it"]!).map(([name]) => name)).toEqual(["You", "Theo", "Let somebody else look after it"]);
  expect(line("Theo").querySelector("a")!.getAttribute("href")).toBe("/panel/people/person-theo");
});

test("a step of the set-up has no page of its own, so the foot leads back to none", async () => {
  await open("set-up", { ...phone, item: "own_account" });
  expect([foot().querySelector("a"), foot().querySelector("b")!.textContent]).toEqual([null, "Set up"]);
});

/* what somebody may, place by place */

const place = (name: string) => line(name, main().querySelector(".person1")!);
const opened = async (name: string) => {
  for (const show of main().querySelectorAll(".cp-alike button")) await press(show);
  await press(place(name).querySelector(".cp-over")); await sees(() => expect(below()).not.toBeNull());
};
const picks = (name: string) => press([...below()!.querySelectorAll("label")].find((l) => l.textContent!.startsWith(name))!.querySelector("[role=radio]"));
const picked = () => below()!.querySelector("[role=radio][aria-checked=true]")?.closest("label")!.textContent;

test("each place of a person is a row that says in words what holds there and from where", async () => {
  await open("people", { ...phone, item: "person-ada", until: ".person1 .cp-lines" });
  expect(main().querySelector(".person1 [aria-pressed]")).toBeNull();
  expect(lines(main().querySelector(".person1 .cp-lines")!)).toEqual(expect.arrayContaining([["All of Friends", "", "Nothing given"], ["All of Crag club", expect.stringMatching(/^Given here/), "Look"], ["#general", "Look in all of Crag club", "Look"], ["#topos", expect.stringMatching(/^Given here/), "Talk"]]));
});

test("a place opens to the four choices written out with what each means, and what is chosen counts once it is saved", async () => {
  await open("people", { ...phone, item: "person-ada", until: ".person1 .cp-lines" });
  await proven();
  await opened("Flat 12");
  expect([...below()!.querySelectorAll("label")].map((l) => [l.lastElementChild!.firstChild!.textContent, !!l.querySelector(".small")!.textContent])).toEqual([["Not set", true], ["Look", true], ["Talk", true], ["Shut out", true]]);
  expect(button(below()!, "Save")).toBeUndefined();
  await picks("Talk");
  expect([picked(), below()!.querySelector(".will")!.textContent]).toEqual([expect.stringContaining("Nora answers there."), "Give Ada: Talk, Look · Flat 12"]);
  await press(button(below()!, "Leave it"));
  await sees(() => expect(below()).toBeNull());
  expect(lines(place("Flat 12").parentElement!)).toEqual([["Flat 12", "", "Nothing given"]]);
  await opened("Flat 12");
  await picks("Look");
  // Back to what holds there is nothing to save.
  await picks("Not set");
  expect(below()!.querySelector("[role=alert]")).toBeNull();
  await picks("Look");
  await press(button(below()!, "Save"));
  await sees(() => expect(lines(place("Flat 12").parentElement!)).toEqual([["Flat 12", expect.stringMatching(/^SavedGiven here, /), "Look"]]));
  await sees(() => expect(below()).toBeNull());
});

test("what comes from a member list is not saved away, but asked about by what ends it", async () => {
  await open("people", { ...phone, item: "person-mei", until: ".person1 .cp-lines" });
  await proven();
  await opened("Sunday hikers");
  await picks("Not set");
  expect([below()!.querySelector("[role=alert]")!.textContent!.includes("comes from the room's member list"), button(below()!, "Save")]).toEqual([true, undefined]);
});

test("anyone at all can be let in to talk or not, and that is said to show them nothing", async () => {
  await open("people", { ...phone, item: "anyone", until: ".person1 .cp-lines" });
  await opened("Flat 12");
  expect(texts(below()!.querySelectorAll("label"))).toEqual([expect.stringMatching(/^Not set/), expect.stringMatching(/^TalkNora answers everybody there.*Looking isn't part of it\.$/)]);
});

test("what somebody looks after is a row with a switch, and what giving it means is said from below before it is given", async () => {
  await open("people", { ...phone, item: "person-theo", until: ".person1 .cp-lines" });
  await proven();
  const turn = () => place("Look after groups and rooms").querySelector("[role=switch]")!;
  expect(turn().getAttribute("aria-checked")).toBe("false");
  await press(turn());
  await sees(() => expect(below()?.textContent).toContain("Theo will add and take away rooms in Friends"));
  await press(button(below()!, "Leave it"));
  await sees(() => expect(below()).toBeNull());
  expect(turn().getAttribute("aria-checked")).toBe("false");
  await press(turn());
  await press(button(below()!, "Give it"));
  await sees(() => expect([turn().getAttribute("aria-checked"), below()]).toEqual(["true", null]));
});

test("closed by a key that the form and the window both hear, it goes back one step and not two", async () => {
  await open("rooms", { ...phone, item: "room-hikers", until: ".cp-lines" });
  await press(line("Takes in").querySelector(".cp-over"));
  await sees(() => expect(below()).not.toBeNull());
  await press([...below()!.querySelectorAll("[role=radio]")][1]);
  history.replaceState({ over: true }, "");
  const back = vi.spyOn(history, "back").mockImplementation(() => {});
  await act(async () => { below()!.querySelector("form")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
  expect(back).toHaveBeenCalledTimes(1);
  history.replaceState(null, "");
});
