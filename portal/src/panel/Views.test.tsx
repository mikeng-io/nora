// What every page of the panel has alike: tables that sort and narrow, an address for how it is shown, the box that goes anywhere, and what comes next where there is nothing yet.
import { act } from "react";
import { expect, test } from "vitest";
import { at, button, choose, gone, main, open, press, proven, sees, type } from "./inTest";

const over = (name: string, within: Element = main()) => [...within.querySelectorAll(".cp-by")].find((b) => b.firstChild!.textContent === name);
const names = (of: string) => [...main().querySelectorAll(`${of} .cp-over`)].map((a) => a.textContent);
const search = () => main().querySelector<HTMLInputElement>("input[type=search]")!;
const tableOf = (label: string) => [...main().querySelectorAll("table")].find((t) => t.caption?.textContent === label)!;
const column = (label: string, i: number) => [...(tableOf(label)?.querySelectorAll("tbody tr") ?? [])].map((r) => (r.children[i]!.querySelector("a, b") ?? r.children[i]!).textContent);
const TREE = ["Sunday hikers", "Flat 12", "Crag club", "#general", "#topos", "#lifts", "#summer-trip", "Kyoto in March", "Sunday table"];

test("rooms stand by any column, the other way round, and then as they lie again, and that is in the address", async () => {
  await open("rooms");
  expect(names(".rooms")).toEqual(TREE);
  await press(over("Room"));
  expect([names(".rooms"), at.search]).toEqual([["#general", "#lifts", "#summer-trip", "#topos", "Flat 12", "Kyoto in March", "Sunday hikers", "Sunday table"], { sort: "name" }]);
  // By itself a room says which server it is on, for that does not stand above it any more.
  expect([...main().querySelectorAll(".room")][0]!.textContent).toContain("Discord, Crag club");
  await press(over("Room"));
  expect([names(".rooms")[0], at.search, over("Room")!.textContent]).toEqual(["Sunday table", { sort: "-name" }, "Room in falling order"]);
  await press(over("Room"));
  expect([names(".rooms"), at.search]).toEqual([TREE, {}]);
  await press(over("Writes by herself"));
  // What has no such thing stands last, whichever way round.
  expect([names(".rooms")[0], names(".rooms").slice(-2)]).toEqual(["Sunday hikers", ["#summer-trip", "Sunday table"]]);
  await press(over("Writes by herself"));
  expect(names(".rooms").slice(-2)).toEqual(["#summer-trip", "Sunday table"]);
});

test("rooms are narrowed by what is typed, which no address holds, and by where they are, which it does", async () => {
  await open("rooms");
  await type(search(), "crag");
  expect([names(".rooms"), main().querySelector(".cp-find [role=status]")!.textContent, at.search]).toEqual([["#general", "#topos", "#lifts", "#summer-trip"], "4 rooms", {}]);
  await type(search(), "nobody's");
  expect(main().querySelector(".cp-empty")!.textContent).toContain("No room of this group fits that.");
  await press(button(main(), "Show all of them"));
  expect([names(".rooms"), search().value]).toEqual([TREE, ""]);
  await choose("Service", "Telegram");
  expect([names(".rooms"), at.search]).toEqual([["Kyoto in March", "Sunday table"], { platform: "telegram" }]);
  await gone();
  await open("rooms", { search: { sort: "nonsense", platform: "elsewhere" } });
  expect(names(".rooms")).toEqual(TREE);
});

test("connections stand by since when they are, the newest first, and are found by name and by what for", async () => {
  await open("connections", { search: { sort: "-since" } });
  const since = [...main().querySelectorAll(".cp-ways[data-kind=chat] .cp-way")].map((w) => w.querySelector(".cp-over")!.textContent);
  expect(since).toEqual(["WhatsApp", "Discord", "Instagram", "Signal", "Telegram"]);
  await press(over("Since"));
  expect(names(".cp-ways[data-kind=chat]")).toEqual([...since].reverse());
  // The one of which it is not known stands last there too.
  expect(names(".cp-ways[data-kind=provider]").at(-1)).toBe("Tavily");
  await type(search(), "models");
  expect([names(".cp-ways"), at.search.find, main().querySelector(".cp-find [role=status]")!.textContent]).toEqual([["openrouter"], "models", "2 connections"]);
});

test("a table says by which column it stands, begins with the most, and what is not known is last", async () => {
  await open("usage", { search: { split: "model" } });
  await sees(() => expect(column("By model", 0)).toHaveLength(4));
  const head = (name: string) => over(name, tableOf("By model"))!.closest("th")!;
  expect(head("Calls").getAttribute("aria-sort")).toBeNull();
  await press(over("Cost at list price"));
  expect([column("By model", 0).slice(0, 2), head("Cost at list price").getAttribute("aria-sort"), at.search]).toEqual([["thinker-small", "talker-large"], "descending", { split: "model", sort: "-cost" }]);
  await press(over("Cost at list price"));
  expect([column("By model", 0).slice(0, 2), head("Cost at list price").getAttribute("aria-sort")]).toEqual([["talker-large", "thinker-small"], "ascending"]);
  // The one beside it has an order of its own.
  const prices = tableOf("What each model costs");
  await press(over("Tokens out", prices));
  expect([column("What each model costs", 0), at.search.sort]).toEqual([["talker-large", "thinker-small", "hearer-2", "looker-1"], "cost"]);
});

test("how Usage and the Overview are shown stands in the address, and what is not there falls back to what they show by themselves", async () => {
  const month = new Date(Date.now() - 32 * 86_400_000).toISOString().slice(0, 7);
  await open("usage", { search: { month, split: "day", show: "tokens" } });
  const on = (label: string) => [...main().querySelectorAll(`[role=group][aria-label="${label}"] [aria-pressed=true]`)].map((b) => b.textContent);
  expect([main().querySelector("[aria-label=Month]")!.textContent!.includes(new Intl.DateTimeFormat("en", { month: "long" }).format(new Date(`${month}-15`))), on("Split by"), on("What the chart shows")]).toEqual([true, ["Day"], ["Tokens"]]);
  await press(button(main(), "Group"));
  expect(at.search).toEqual({ month, split: "unit", show: "tokens" });
  await press(button(main(), "Job"));
  expect(at.search).toEqual({ month, split: undefined, show: "tokens" });
  await gone();
  await open("overview", { search: { days: "30" } });
  await sees(() => expect(on("Days to look at")).toEqual(["30 days"]));
  await gone();
  await open("overview", { search: { days: "31" } });
  await sees(() => expect(on("Days to look at")).toEqual(["14 days"]));
});

test("the group that is looked at stands in the address, by its id, for people and for rooms", async () => {
  await open("people", { search: { group: "place-books" } });
  expect(button(main(), "Book circle")!.getAttribute("aria-pressed")).toBe("true");
  await press(button(main(), "Friends"));
  await sees(() => expect(button(main(), "Friends")!.getAttribute("aria-pressed")).toBe("true"));
  expect(at.search.group).toBe("place-friends");
  await gone();
  await open("rooms", { search: { group: "nobody's" } });
  expect(button(main(), "Friends")!.getAttribute("aria-pressed")).toBe("true");
});

/* the box that goes anywhere */

const reached = async () => { const { beside, jump } = await import("../shell/Jump"); await act(async () => jump.set(true)); return beside; };
test("in the panel the box that goes anywhere goes to its pages, rooms, connections, settings and models, and to nothing of it outside", async () => {
  await open("overview");
  const beside = await reached(), item = (name: string) => beside.get()?.items.find((i) => i.name === name);
  await sees(() => expect(["Usage", "#lifts", "Friends", "Telegram", "Effort", "talker-large"].map((name) => !!item(name))).toEqual(Array(6).fill(true)));
  for (const [name, to] of [["Usage", "/panel/usage"], ["#lifts", "/panel/rooms/room-crag-lifts"], ["Telegram", "/panel/connections/telegram"], ["Effort", "/panel/behaviour/llm.reasoning_effort"], ["talker-large", "/panel/prices/talker-large"]] as const) {
    at.went.length = 0;
    await act(async () => item(name)!.go());
    expect(at.went).toEqual([to]);
  }
  await gone();
  expect(beside.get()).toBeNull();
});

test("nothing is read for it before it is opened, and it names nothing that is not theirs", async () => {
  const { client } = await open("rooms", { places: (all) => all.filter((x) => x.id === "place-books" || x.parent === "place-books") });
  const beside = await reached();
  await act(async () => { await new Promise((go) => setTimeout(go, 200)); });
  const read = client.getQueryCache().getAll().filter((x) => x.queryKey[1] === "panel" && x.state.data !== undefined).map((x) => x.queryKey[2]);
  expect([read, beside.get()!.items.map((i) => i.name)]).toEqual([[], ["People", "Groups and rooms", "Health", "Book circle", "Next chapter"]]);
});

test("once the right to the settings is gone it never names one again, not for a moment", async () => {
  let all = true;
  const { client } = await open("overview", { places: (every) => (all ? every : every.map((x) => (x.kind === "instance" ? { ...x, actions: ["manage_credentials"] as never } : x))) }), beside = await reached(), names = () => (beside.get()?.items ?? []).map((i) => i.name);
  await sees(() => expect(names()).toEqual(expect.arrayContaining(["Usage", "Effort", "talker-large"])));
  const told: string[][] = [];
  beside.subscribe(() => void told.push(names()));
  all = false;
  await act(async () => { await client.invalidateQueries({ queryKey: ["managed", "places"] }); });
  await sees(() => expect(names()).not.toContain("Usage"));
  expect(told.filter((some) => !some.includes("Usage") && (some.includes("Effort") || some.includes("talker-large")))).toEqual([]);
});

/* where there is nothing yet */

test.each([
  ["people", "There is no group yet, so nobody was given anything in one.", "/panel/rooms/new-group"], ["rooms", "There is no group yet.", "/panel/rooms/new-group"], ["usage", "No calls are on record for this time.", "/panel/set-up"],
] as const)("with nothing there yet %s says what comes next", async (page, says, to) => {
  await proven();
  (await import("../api/sample/begin")).beginSession({ secret: "x", ceremony: "c", credential: {} } as never);
  await open(page);
  expect([main().querySelector(".cp-empty")?.textContent!.includes(says), main().querySelector(".cp-empty a")?.getAttribute("href"), main().textContent!.includes("You look after nothing here")]).toEqual([true, to, false]);
});
