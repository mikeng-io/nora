import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { api, type ThreadDetail } from "../api/client";
import { proposed } from "../api/proposed";
import { ok, page, people } from "../api/sample/common";
import { holding } from "../api/sample/graph";
import { sampleState } from "../api/sample/state";
import { sampleThreads } from "../api/sample/threads";
import { useLiveChanges } from "../shell/live";
import { askAgain, present } from "../shell/session";
import { nowMs } from "../now";
import { calendarDay, onDay } from "../time";
import { zone } from "../zone";
import { Ahead } from "./Ahead";
import { ThreadPage } from "./ThreadPage";
import { ThreadsPage } from "./ThreadsPage";

let box: HTMLElement, root: Root;
async function show(what: () => ReactNode) {
  const Live = () => { useLiveChanges(); return what(); };
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: Live });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const sees = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 5_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => { const b = button(name)!; b.focus(); b.click(); });
const headings = () => [...box.querySelectorAll("h2")].map((h) => h.textContent);
const titles = () => [...box.querySelectorAll(".threads h3")].map((h) => h.textContent);

const sample = (id: string) => sampleThreads().find((th) => th.id === id)!;
/** Nora's own answer in place of the sample's, for the list or for one thread. */
function answers(give: (path: string, query: { cursor?: string }) => object | undefined) {
  const get = api.GET.bind(api) as (...asked: unknown[]) => unknown;
  vi.spyOn(api, "GET").mockImplementation(((path: string, asked: { params?: { query?: object } }) => {
    const data = give(path, asked?.params?.query ?? {});
    return data ? Promise.resolve({ data, response: new Response() }) : get(path, asked);
  }) as never);
}
const LIST = "/v1/graph/threads", ONE = "/v1/graph/threads/{id}";
const one = (thread: ThreadDetail, complete = true) => answers((path) => (path === ONE ? { ...ok(thread), from: { source: "graph", complete, failed: [] } } : undefined));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  sampleState.stopped.clear();
  sampleState.picks.delete(people.you.id);
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("a reminder that is due by itself is told in its row, in what comes next and on its own page", async () => {
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(6));
  const row = [...box.querySelectorAll(".threads .row")].find((r) => r.textContent!.includes("passport"))!;
  expect([row.querySelector(".will-t")!.textContent, row.classList.contains("will")]).toEqual([expect.stringMatching(/09:00$/), true]);
  expect(box.querySelector(".steps")!.textContent).toContain("Remind you to renew your passport before Kyoto");
  expect(box.textContent).not.toContain("Nothing is planned.");
  await act(async () => root.unmount());
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(box.querySelectorAll(".line .will")).toHaveLength(2));
  expect(box.querySelector(".line .will")!.textContent).toMatch(/09:00Nora's next step$/);
});

test("a step's words are said once: on the line of what comes next, or in the row where it has no time", async () => {
  const boiler = sample("thread-boiler"), step = (text: string, next_delivery_at: string | null) => ({ text, people: [], next_delivery_at });
  const dinner = { ...sample("thread-dinner"), next: [step("Ask who is in", new Date(nowMs() + 3_600_000).toISOString())] };
  answers((path) => (path === LIST ? ok(page([dinner, { ...boiler, next_delivery_at: null, next: [step("Call the plumber", null)] }] as never[])) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(2));
  const said = (words: string) => [".steps", ".threads"].map((part) => box.querySelector(part)!.textContent!.split(words).length - 1);
  expect([said("Ask who is in"), said("Call the plumber")]).toEqual([[1, 0], [0, 1]]);
});

test("more threads come at the end of the list, and the keyboard goes on there", async () => {
  const [a, b] = sampleThreads();
  answers((path, { cursor }) => (path === LIST ? ok({ ...page([cursor ? b : a]), next_cursor: cursor ? null : "on" }) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toEqual([a!.text]));
  await press("More threads");
  await sees(() => expect(titles()).toEqual([a!.text, b!.text]));
  expect(document.activeElement!.querySelector("h3")?.textContent).toBe(b!.text);
  expect(box.textContent).not.toContain("Threads have changed.");
});

test("what was read only in part says so, and never that there is nothing", async () => {
  answers((path) => (path === LIST ? ok({ ...page([]), complete: false }) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.textContent).toContain("There is more than could be shown here."));
  expect(box.querySelector(".nothing")).toBeNull();
  await act(async () => root.unmount());
  vi.restoreAllMocks();
  one(sample("thread-boiler"), false);
  await show(() => <ThreadPage id="thread-boiler" />);
  await sees(() => expect(box.textContent).toContain("There is more than could be shown here."));
});

test("a pick says at once what was picked and until when it can change, keeps the keyboard, and takes no second press while it is sent", async () => {
  const pick = vi.spyOn(proposed, "pick");
  await show(() => <ThreadsPage />);
  await sees(() => expect(button("Harbour Lane")).toBeTruthy());
  await press("Harbour Lane");
  await press("Kiln Street");
  await act(async () => button("Harbour Lane")!.focus());
  await sees(() => expect(button("Harbour Lane")!.getAttribute("aria-pressed")).toBe("true"));
  expect(pick.mock.calls).toEqual([["offer-dinner", "harbour"]]);
  expect(document.activeElement).toBe(button("Harbour Lane"));
  expect(box.querySelector(".ans p")!.textContent).toMatch(/^You picked Harbour Lane\./);
});

test("a question that is closed no longer waits on anybody", async () => {
  const offer = (await proposed.offer("offer-dinner")).payload!;
  vi.spyOn(proposed, "offer").mockResolvedValue({ outcome: "ok", when: "2020-01-01T00:00:00Z", payload: { ...offer, open_until: "2020-01-01T00:00:00Z" } });
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.textContent).toContain("This question is closed."));
  const row = [...box.querySelectorAll(".threads .row")].find((r) => r.textContent!.includes("dinner"))!;
  expect(row.textContent).not.toContain("Waits on you");
});

test("stopping says what it does and is pressed once more; the end is said once, and has the keyboard", async () => {
  const stop = vi.spyOn(proposed, "stop");
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  expect([box.textContent!.includes("can't be undone"), document.activeElement]).toEqual([true, button("Keep it")]);
  await press("Keep it");
  expect([document.activeElement, stop.mock.calls]).toEqual([button("Stop this"), []]);
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect(box.querySelector(".meta [role=status]")!.textContent).toMatch(/^Stopped, /));
  expect(document.activeElement).toBe(box.querySelector(".meta [role=status]"));
  expect(box.textContent!.match(/Stopped/g)).toHaveLength(1);
  expect([button("Stop this"), button("Ask Nora about this"), box.textContent!.includes("Settled")]).toEqual([undefined, undefined, false]);
  await sees(() => expect(headings()).toEqual(["What it rests on"]));
});

test("while a thread is being stopped it can no longer be kept", async () => {
  let answer = (_: Awaited<ReturnType<typeof proposed.stop>>) => {};
  vi.spyOn(proposed, "stop").mockReturnValue(new Promise((done) => { answer = done; }));
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect(button("Stopping…")).toBeTruthy());
  await press("Keep it");
  expect([button("Keep it")?.getAttribute("aria-disabled"), !!button("Stopping…")]).toEqual(["true", true]);
  await act(async () => answer({ outcome: "complete" }));
  await sees(() => expect(box.querySelector(".meta [role=status]")!.textContent).toMatch(/^Stopped/));
});

test("a settled thread with nothing left to do has no part for what comes next", async () => {
  one({ ...sample("thread-taipei"), state: "settled", ending: "ceased", ended_at: "2026-12-20T09:00:00Z" });
  await show(() => <ThreadPage id="thread-taipei" />);
  await sees(() => expect(headings()).toEqual(["What it rests on"]));
});

test("what Nora believes says how old it is and how much was said since", async () => {
  await show(() => <ThreadPage id="thread-taipei" />);
  await sees(() => expect(box.querySelector(".meta")?.textContent).toContain("10 days ago, 12 new things since"));
});

test("what a thread rests on and what happened stand in the order of time", async () => {
  const said = (text: string, at: string | null) => ({ id: text, text, at, by: null, part: null, state: null, reasoning: null, items_since: null });
  one({
    ...sample("thread-dinner"), rests_on: [said("second", "2026-12-02T09:00:00Z"), said("undated", null), said("first", "2026-12-01T09:00:00Z")],
    happened: [
      { kind: "closed", id: "c", text: "a step", ending: "achieved", ended_at: "2026-12-05T09:00:00Z", closed_by: null },
      { kind: "deed", text: "a deed", outcome: "answered", at: "2026-12-04T09:00:00Z", incomplete: false },
    ],
  });
  await show(() => <ThreadPage id="thread-dinner" />);
  const lines = (n: number) => [...box.querySelectorAll(".blk")].filter((b) => /rests on|happened/.test(b.querySelector("h2")!.textContent!))[n]!.querySelectorAll("li .ev > div > div:first-child");
  await sees(() => expect([...lines(0)].map((l) => l.textContent!.trim())).toEqual(["first", "second", "undated"]));
  expect([...lines(1)].map((l) => l.textContent)).toEqual(["a deed", "a step"]);
});

test("how a thread came about is told of the row it stands on, and not offered where that row is not named", async () => {
  const way = () => box.querySelector<HTMLAnchorElement>("a[href*=tell]");
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(way()).toBeTruthy());
  const told = new URL(way()!.href).searchParams.get("tell")!;
  expect([holding(told)?.thread, holding("thread-dinner")]).toEqual(["thread-dinner", null]);
  await act(async () => root.unmount());
  const { anchor: _, ...unnamed } = sample("thread-dinner");
  one(unnamed);
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(headings()).toContain("What it rests on"));
  expect(way()).toBeNull();
});

test("a thread whose answers cannot be asked for says nothing about them", async () => {
  vi.spyOn(proposed, "threadExtra").mockResolvedValue({ outcome: "unavailable", when: "2026-12-20T09:00:00Z", payload: null });
  await show(() => <><ThreadsPage /><ThreadPage id="thread-passport" /></>);
  await sees(() => expect([titles().length, headings().includes("What it rests on")]).toEqual([6, true]));
  expect([box.querySelector(".note"), button("Stop this")]).toEqual([null, undefined]);
});

test("what comes next is parted where the group's day ends", async () => {
  const home = zone.get();
  onTestFinished(() => zone.set(home));
  zone.set("America/New_York");
  const midnight = onDay(calendarDay(nowMs()) + 3), step = (id: string, ms: number) => ({ ...sample("thread-dinner"), id, next: [{ text: id, people: [], next_delivery_at: new Date(ms).toISOString() }] });
  await show(() => <Ahead threads={[step("last", midnight - 60_000), step("first", midnight)] as never} />);
  expect([...box.querySelectorAll(".when-day")].map((d) => !!d.textContent)).toEqual([true, true]);
  expect([...box.querySelectorAll(".mono")].map((d) => d.textContent)).toEqual(["23:59", "00:00"]);
});
