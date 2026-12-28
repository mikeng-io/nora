// What is open over a page of the panel on a phone, and the ways out of it: with the app's own router and the browser's own steps, for a stand-in for either would close it as the test thinks and not as they do.
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { access } from "../api/sample/manage";
import { sampleState } from "../api/sample/state";
import { router } from "../router";
import { onPhone } from "../shell/phone";
import { onceDone } from "../testWait";

/** What becomes of the next change: it waits here until it is let on, or is refused. */
const door = vi.hoisted(() => ({ shut: null as null | Promise<"on" | "refused"> }));
vi.mock("../api/sample/fetch", async (all) => {
  const real = await all<typeof import("../api/sample/fetch")>();
  return { ...real, sampleFetch: async (asked: Request) => {
    if (asked.method === "POST" && asked.url.endsWith("/v1/management/operations") && (await door.shut) === "refused") return new Response(JSON.stringify({ outcome: "rejected", payload: { id: "op", outcome: "rejected", reason: "not_allowed" } }), { headers: { "Content-Type": "application/json" } });
    return real.sampleFetch(asked);
  } };
});

let box: HTMLElement, root: Root;
/** Drawing a page can take a busy machine more than the second that is waited by itself. */
const sees = (is: () => void) => vi.waitFor(() => onceDone(is), { timeout: 10_000 });
const press = (el: Element | null | undefined) => act(async () => (el as HTMLElement).click());
const go = (to: string) => act(async () => void (await router.navigate({ to: to as never })));
/** The browser's own way back, until the page has heard of it. */
const back = () => act(async () => { const came = new Promise((go) => addEventListener("popstate", go, { once: true })); history.back(); await came; await new Promise((go) => setTimeout(go, 60)); });
const main = () => box.querySelector("main")!, below = () => document.querySelector<HTMLElement>(".cp-below");
const button = (name: string) => [...below()!.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const line = (name: string) => [...main().querySelectorAll(".cp-entry")].find((e) => e.querySelector("[data-slot=item-title]")!.textContent === name)!;
/** The button that shows the places of one person that say nothing of their own. */
const others = () => main().querySelector<HTMLElement>(".cp-alike button");
/** Waits for a row, which may be one of those. */
const there = async (name: string) => { await sees(() => expect(line(name) ?? others()).toBeTruthy()); if (!line(name)) await press(others()); };
const pick = (name: string) => press([...below()!.querySelectorAll("label")].find((l) => l.textContent!.startsWith(name))!.querySelector("[role=radio]"));
const over = () => new URLSearchParams(location.search).get("over");

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  onPhone.set(true);
  sampleState.signedInAgain = true;
  await access.prove();
  document.body.append((box = document.createElement("div")));
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await go("/settings");
  await sees(() => expect(main().querySelector("h1")?.textContent).toBe("Settings"));
});
afterEach(async () => {
  door.shut = null;
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

const turned = (name: string) => () => line(name).querySelector("[role=switch]")!.getAttribute("aria-checked"), worth = (name: string) => () => line(name).querySelector(".cp-worth")!.textContent;
/** Each kind of thing that is changed there: where, by what row, what is pressed, and how its row says what holds. */
const KINDS = [
  { what: "a setting, by the switch in its row", at: "/panel/behaviour", row: "Search the web", begin: () => press(line("Search the web").querySelector("[role=switch]")), holds: turned("Search the web"), save: "Save" },
  { what: "a setting", at: "/panel/behaviour", row: "Effort", begin: async () => { await press(line("Effort").querySelector(".cp-over")); await sees(() => expect(below()).not.toBeNull()); await pick("High"); }, holds: worth("Effort"), save: "Save" },
  { what: "how she is in a room", at: "/panel/rooms/room-hikers", row: "Takes in", begin: async () => { await press(line("Takes in").querySelector(".cp-over")); await sees(() => expect(below()).not.toBeNull()); await pick("What is said to her"); }, holds: worth("Takes in"), save: "Save" },
  { what: "how she is in a room, by the switch in its row", at: "/panel/rooms/room-crag-lifts", row: "Writes by herself", begin: () => press(line("Writes by herself").querySelector("[role=switch]")), holds: turned("Writes by herself"), save: "Save" },
  { what: "what somebody may in a place", at: "/panel/people/person-ada", row: "Flat 12", begin: async () => { await press(line("Flat 12").querySelector(".cp-over")); await sees(() => expect(below()).not.toBeNull()); await pick("Talk"); }, holds: worth("Flat 12"), save: "Save" },
  { what: "what somebody looks after", at: "/panel/people/person-theo", row: "Look after groups and rooms", begin: () => press(line("Look after groups and rooms").querySelector("[role=switch]")), holds: turned("Look after groups and rooms"), save: "Give it" },
];
const to = async ({ at, row, begin, save }: (typeof KINDS)[number]) => {
  await go(at);
  await there(row);
  const held = KINDS.find((k) => k.at === at && k.row === row)!.holds();
  await begin();
  await sees(() => expect(button(save)).toBeDefined());
  return held;
};

test.each(KINDS)("back drops what was begun and not saved: $what", async (kind) => {
  const { at, row, holds, save } = kind, held = await to(kind);
  // Behind it the page says what holds, also while something else is meant.
  expect([holds(), !!over()]).toEqual([held, true]);
  await back();
  await sees(() => expect(below()).toBeNull());
  expect([location.pathname, over(), holds()]).toEqual([at, null, held]);
  await press(line(row).querySelector(".cp-over"));
  await sees(() => expect(below()).not.toBeNull());
  // Nothing of it is left to be saved with the next thing.
  expect([button(save), below()!.querySelector("[role=alert], .cp-ask")]).toEqual([undefined, null]);
}, 30_000);

test.each(KINDS)("while it is being saved nothing closes it, and why it wasn't done is told there: $what", async (kind) => {
  const { at, holds, save } = kind, held = await to(kind);
  let answer = (_: "on" | "refused") => {};
  door.shut = new Promise((go) => { answer = go; });
  await press(button(save));
  const open = over();
  await back();
  const ways = ["Close", "Leave it", "Leave it as it is"].map(button).filter(Boolean);
  expect(ways).toHaveLength(2);
  for (const way of ways) await press(way);
  await act(async () => { (below()!.querySelector("form") ?? below()!).dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
  await press(document.querySelector("[data-slot=drawer-overlay]"));
  await back();
  await act(async () => { await new Promise((go) => setTimeout(go, 120)); });
  expect([below() !== null, location.pathname, over(), holds()]).toEqual([true, at, open, held]);
  answer("refused");
  await sees(() => expect(below()!.querySelector(".danger[role=alert]")?.textContent).toBeTruthy());
  await back();
  await sees(() => expect(below()).toBeNull());
  expect([location.pathname, over(), holds()]).toEqual([at, null, held]);
  // It is said until it is left, and not to whoever opens it next.
  await press(line(kind.row).querySelector(".cp-over"));
  await sees(() => expect(below()).not.toBeNull());
  expect(below()!.querySelector(".danger")).toBeNull();
}, 30_000);

test("saved it closes by itself, its row says so, and one step back leaves the page", async () => {
  const kind = KINDS[2]!;
  await to(kind);
  await press(button("Save"));
  await sees(() => expect([below(), over(), kind.holds(), line("Takes in").querySelector("[role=status]")!.textContent]).toEqual([null, null, "What is said to her", "Saved"]));
  await back();
  expect(location.pathname).toBe("/settings");
}, 30_000);

test.each([["the way back", back], ["the cross", () => press(button("Close"))]])("what a list is narrowed by from below stays when it is closed by %s, and one step back then leaves the page", async (_, close) => {
  await go("/panel/audit-log");
  await sees(() => expect(main().querySelector(".cp-lines")).not.toBeNull());
  await press([...main().querySelectorAll("button")].find((b) => b.textContent === "Filters"));
  await sees(() => expect(below()).not.toBeNull());
  await press([...below()!.querySelectorAll("[role=combobox]")].find((c) => c.getAttribute("aria-label") === "Result"));
  await sees(() => expect(document.querySelector("[role=option]")).not.toBeNull());
  await press([...document.querySelectorAll("[role=option]")].find((o) => o.textContent === "Failed"));
  await sees(() => expect(new URLSearchParams(location.search).get("outcome")).toBe("failed"));
  await close();
  await sees(() => expect([below(), new URLSearchParams(location.search).get("outcome"), over(), [...main().querySelectorAll("button")].some((b) => b.textContent === "Filters (1)")]).toEqual([null, "failed", null, true]));
  await back();
  expect(location.pathname).toBe("/settings");
}, 30_000);

test.each([["/panel", "Messages answered", ".cp-tile"], ["/panel/usage", "Tokens", ".cp-tile"], ["/panel/health", "Signal", ".cp-entry"]])("back closes a thing that is only read, and the page stays: %s", async (at, name, of) => {
  await go(at);
  const it = () => [...main().querySelectorAll(`${of} .cp-over`)].find((b) => b.textContent === name);
  await sees(() => expect(it()).toBeDefined());
  await press(it());
  await sees(() => expect(below()?.querySelector("h2")?.textContent).toBe(name));
  await back();
  await sees(() => expect(below()).toBeNull());
  expect(location.pathname).toBe(at);
}, 30_000);

test("back closes a row of a table that opened to all its columns", async () => {
  await go("/panel/usage");
  const fold = () => [...main().querySelectorAll(".cp-fold h2 button")].find((b) => b.textContent!.startsWith("By job"));
  await sees(() => expect(fold()).toBeDefined());
  await press(fold());
  await sees(() => expect(line("Answering people")).toBeDefined());
  await press(line("Answering people").querySelector("button"));
  await sees(() => expect(below()?.querySelector("dt")).toBeTruthy());
  await back();
  await sees(() => expect(below()).toBeNull());
  expect([location.pathname, !!line("Answering people")]).toEqual(["/panel/usage", true]);
}, 30_000);

test("with a room chosen among people, one of them opens with nothing over their page, and the room is still chosen after a place was", async () => {
  await go("/panel/people?show=room-crag-topos");
  await sees(() => expect(line("Ada")?.querySelector("a")).toBeTruthy());
  await press(line("Ada").querySelector("a"));
  await there("Flat 12");
  expect([below(), over()]).toEqual([null, null]);
  await press(line("Flat 12").querySelector(".cp-over"));
  await sees(() => expect(below()).not.toBeNull());
  await press(button("Close"));
  await sees(() => expect([below(), location.search]).toEqual([null, "?show=room-crag-topos"]));
}, 30_000);
