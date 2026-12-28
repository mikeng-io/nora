import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { api, type ThreadDetail } from "../api/client";
import { ok, page, people } from "../api/sample/common";
import { holding } from "../api/sample/graph";
import { offerItem } from "../api/sample/offers";
import { sampleState } from "../api/sample/state";
import { sampleThreads } from "../api/sample/threads";
import { useLiveChanges } from "../shell/live";
import { namesOf } from "../shell/people";
import { askAgain, present } from "../shell/session";
import { nowMs } from "../now";
import { calendar, calendarDay, dayLabel, onDay } from "../time";
import { zone } from "../zone";
import { Ahead } from "./Ahead";
import { threadName } from "./called";
import { courseOf } from "./Course";
import { ThreadPage } from "./ThreadPage";
import { ThreadsPage } from "./ThreadsPage";

let box: HTMLElement, root: Root;
async function show(what: () => ReactNode) {
  const Live = () => { useLiveChanges(); return what(); };
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: Live });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const sees = (what: () => void) => vi.waitFor(async () => { await act(async () => {}); what(); }, { timeout: 5_000 });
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
/** What is sent to Nora, answered as given, or else by the sample. */
function acts(give?: () => unknown) {
  const post = api.POST.bind(api) as (...asked: unknown[]) => unknown, sent: Record<string, string>[] = [];
  vi.spyOn(api, "POST").mockImplementation(((path: string, asked: { body: Record<string, string> }) => (sent.push(asked.body), give ? give() : post(path, asked))) as never);
  return sent;
}
const said = (payload: object, outcome = "complete") => ({ data: { outcome, payload }, response: new Response() });
const LIST = "/v1/graph/threads", ONE = "/v1/graph/threads/{id}";
const one = (thread: ThreadDetail, complete = true) => answers((path) => (path === ONE ? { ...ok(thread), from: { source: "graph", complete, failed: [] } } : undefined));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  for (const seen of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(seen, class { observe() {} unobserve() {} disconnect() {} });
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  sampleState.stopped.clear();
  sampleState.picks.delete(`offer-dinner/${people.you.id}`);
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("a reminder that is due by itself is told in its row, in what comes next and on its own page", async () => {
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(8));
  const row = [...box.querySelectorAll(".threads .row")].find((r) => r.textContent!.includes("passport"))!;
  expect([row.querySelector(".will-t")!.textContent, row.classList.contains("will")]).toEqual([expect.stringMatching(/^Next: .*09:00$/), true]);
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
  answers((path) => (path === LIST ? ok(page([dinner, { ...boiler, event: null, summary: null, next_delivery_at: null, next: [step("Call the plumber", null)] }] as never[])) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(2));
  const said = (words: string) => [".steps", ".threads"].map((part) => box.querySelector(part)!.textContent!.split(words).length - 1);
  expect([said("Ask who is in"), said("Call the plumber")]).toEqual([[1, 0], [0, 1]]);
});

test("more threads come at the end of the list, and the keyboard goes on there", async () => {
  const [a, b] = sampleThreads();
  answers((path, { cursor }) => (path === LIST ? ok({ ...page([cursor ? b : a]), next_cursor: cursor ? null : "on" }) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toEqual([threadName(a!)]));
  await press("More threads");
  await sees(() => expect(titles()).toEqual([threadName(a!), threadName(b!)]));
  expect(document.activeElement!.querySelector("h3")?.textContent).toBe(threadName(b!));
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
  let answer = () => {};
  const sent = acts(() => new Promise((done) => { answer = () => { sampleState.picks.set(`offer-dinner/${people.you.id}`, "harbour"); done(said({})); }; }));
  await show(() => <ThreadsPage />);
  await sees(() => expect(button("Harbour Lane")).toBeTruthy());
  await press("Harbour Lane");
  await press("Kiln Street");
  await act(async () => button("Harbour Lane")!.focus());
  expect(button("Harbour Lane")!.getAttribute("aria-pressed")).toBe("false");
  await act(async () => answer());
  await sees(() => expect(button("Harbour Lane")!.getAttribute("aria-pressed")).toBe("true"));
  expect(sent).toMatchObject([{ kind: "pick", subject: "offer-dinner", option: "harbour" }]);
  expect(document.activeElement).toBe(button("Harbour Lane"));
  expect(box.querySelector(".ans p")!.textContent).toMatch(/^You picked Harbour Lane\./);
});

test("a question that is closed no longer waits on anybody", async () => {
  answers((path) => (path === "/v1/graph/offers/{id}" ? ok({ ...offerItem("offer-dinner")!, state: "closed", can_pick: false }) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.textContent).toContain("This question is closed."));
  const row = [...box.querySelectorAll(".threads .row")].find((r) => r.textContent!.includes("dinner"))!;
  expect(row.textContent).not.toContain("Waits on you");
});

test("stopping says what it does and is pressed once more; the end is said once, and has the keyboard", async () => {
  const sent = acts();
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  expect([box.textContent!.includes("can't be undone"), document.activeElement]).toEqual([true, button("Keep it")]);
  await press("Keep it");
  expect([document.activeElement, sent]).toEqual([button("Stop this"), []]);
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect(box.querySelector(".meta [role=status]")!.textContent).toMatch(/^Stopped, /));
  expect(document.activeElement).toBe(box.querySelector(".meta [role=status]"));
  expect(box.textContent!.match(/Stopped/g)).toHaveLength(1);
  expect([button("Stop this"), button("Ask Nora about this"), box.textContent!.includes("Settled")]).toEqual([undefined, undefined, false]);
  await sees(() => expect(headings()).toEqual(["Where this comes from"]));
});

test("while a thread is being stopped it can no longer be kept", async () => {
  let answer = (_: unknown) => {};
  acts(() => new Promise((done) => { answer = done; }));
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect(button("Stopping…")).toBeTruthy());
  await press("Keep it");
  expect([button("Keep it")?.getAttribute("aria-disabled"), !!button("Stopping…")]).toEqual(["true", true]);
  await act(async () => answer(said({})));
  await sees(() => expect(box.querySelector(".meta [role=status]")!.textContent).toMatch(/^Stopped/));
});

test("a settled thread with nothing left to do has no part for what comes next", async () => {
  one({ ...sample("thread-taipei"), state: "settled", ending: "ceased", ended_at: "2026-12-20T09:00:00Z" });
  await show(() => <ThreadPage id="thread-taipei" />);
  await sees(() => expect(headings()).toContain("Where this comes from"));
  expect(headings()).not.toContain("What Nora does next");
});

test("what Nora believes says how old it is and how much was said since", async () => {
  await show(() => <ThreadPage id="thread-taipei" />);
  await sees(() => expect(box.querySelector(".meta")?.textContent).toContain("10 days ago, 12 new things since"));
});

test("what a thread comes from has the newest first and what happened the oldest", async () => {
  const said = (text: string, at: string | null) => ({ id: text, text, at, by: null, part: null, state: null, reasoning: null, items_since: null, title: null, summary: null, form: "message", by_nora: false, room: null, attached: [] });
  one({
    ...sample("thread-dinner"), rests_on: [said("second", "2026-12-02T09:00:00Z"), said("undated", null), said("first", "2026-12-01T09:00:00Z")],
    happened: [
      { kind: "closed", id: "c", text: "a step", ending: "achieved", ended_at: "2026-12-05T09:00:00Z", closed_by: null },
      { kind: "deed", text: "a deed", outcome: "answered", at: "2026-12-04T09:00:00Z", incomplete: false },
    ],
  });
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect([...box.querySelectorAll(".seen .bub")].map((l) => l.textContent)).toEqual(["second", "first", "undated"]));
  const happened = [...box.querySelectorAll(".blk")].find((b) => b.querySelector("h2")?.textContent === "What happened")!;
  expect([...happened.querySelectorAll("li .ev > div > div:first-child")].map((l) => l.textContent)).toEqual(["a deed", "a step"]);
});

test("whose name Nora cannot tell is somebody, in a list, in a sentence and beside what they said", async () => {
  const nameless = { id: "person-x", name: null };
  one({ ...sample("thread-dinner"), rests_on: [{ id: "r", text: "their words", at: "2026-12-02T09:00:00Z", by: nameless, part: null, state: null, reasoning: null, items_since: null, title: null, summary: null, form: "message", by_nora: false, room: null, attached: [] }] });
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(box.querySelector(".seer .from b")?.textContent).toBe("Somebody"));
  expect([namesOf([nameless], undefined), namesOf([people.mei, nameless], undefined, true)]).toEqual(["Somebody", "Mei and somebody"]);
});

test("the list stands in two parts, what is ours and what Nora does for us", async () => {
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(8));
  const parts = [...box.querySelectorAll(".both-lists section")].map((s) => [s.querySelector("h2")!.textContent, s.querySelectorAll(".row").length]);
  expect(parts).toEqual([["Ours", 7], ["Nora's", 1]]);
});

test("a time that has passed is not told in the list as one to come", async () => {
  const past = new Date(nowMs() - 5 * 86_400_000).toISOString(), dinner = sample("thread-print");
  answers((path) => (path === LIST ? ok(page([{ ...dinner, event: { ...dinner.event!, since: past, until: past }, next: [] }])) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.querySelector(".matters")?.textContent).toBe("Still open: Who brings the paper"));
});

test("a plan says its day in its row, and then nothing says that nothing is planned", async () => {
  const day = (ahead: number) => calendar.dateAt(nowMs() + ahead * 86_400_000), dinner = sample("thread-print");
  const plan = (event: object | null) => ({ ...dinner, parts: [], summary: null, next: [], event: event && { since: null, until: null, date: null, part_of_day: null, created_by: null, places: [], ...event } });
  const row = async (event: object | null) => {
    answers((path) => (path === LIST ? ok(page([plan(event)])) : undefined));
    await show(() => <ThreadsPage />);
    await sees(() => expect(titles()).toHaveLength(1));
    const told = [box.querySelector(".matters")?.textContent, box.textContent!.includes("Nothing is planned.")];
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    return told;
  };
  const name = (date: string) => dayLabel(calendar.instant(date));
  expect(await row({ date: day(3), part_of_day: "evening" })).toEqual([`${name(day(3))}, in the evening`, false]);
  expect(await row({ date: day(3) })).toEqual([name(day(3)), false]);
  expect(await row({ date: day(2), until: new Date(calendar.instant(day(5)) - 1).toISOString() })).toEqual([`${name(day(2))} to ${name(day(4))}`, false]);
  // What ends at midnight ends with the day before.
  const at = (date: string, time: string) => new Date(calendar.instant(date, time)).toISOString();
  expect(await row({ since: at(day(3), "20:00"), until: at(day(4), "00:00") })).toEqual([`${name(day(3))}, 20:00 to 00:00`, false]);
  expect(await row({ date: day(2), until: at(day(5), "00:00") })).toEqual([`${name(day(2))} to ${name(day(4))}`, false]);
  expect(await row({ date: day(-4), until: at(day(3), "00:00") })).toEqual([`Until ${name(day(2))}`, false]);
  // What began days ago is not told as one to come; how long it goes on is.
  const last = new Date(calendar.instant(day(3)) - 1).toISOString();
  for (const begun of [{ date: day(-4) }, { since: new Date(calendar.instant(day(-4), "18:11")).toISOString() }]) expect(await row({ ...begun, until: last })).toEqual([`Until ${name(day(2))}`, false]);
  expect((await row({ date: day(-1) }))[1]).toBe(true);
  // What has to be done by a day is told as that, and as overdue when it has passed.
  expect(await row({ date: day(3), due: true })).toEqual([`By ${name(day(3))}`, false]);
  expect(await row({ date: day(0), due: true })).toEqual(["Due today", false]);
  expect(await row({ date: day(-3), due: true, overdue: true })).toEqual([`Overdue, was due ${name(day(-3))}`, false]);
  expect((await row(null))[1]).toBe(true);
  await show(() => null);
});

test("a thread says who owes it to whom, as far as that was said", async () => {
  const guide = sample("thread-guide"), { theo, you } = people;
  const told = async (owed: object | null) => {
    answers((path) => (path === ONE ? ok({ ...guide, owed: owed && { by: null, by_nora: false, to: null, to_nora: false, ...owed } }) : undefined));
    await show(() => <ThreadPage id="thread-guide" />);
    await sees(() => expect(box.querySelector(".acts")).toBeTruthy());
    const said = [...box.querySelectorAll(".thread-top span")].map((e) => e.textContent!).find((line) => /^(owed|up to) /.test(line)) ?? null;
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    return said;
  };
  expect(await told({ by: theo, to: you })).toBe("owed by Theo to you");
  expect(await told({ by_nora: true, to: theo })).toBe("owed by Nora to Theo");
  expect(await told({ by: you })).toBe("up to you");
  expect(await told({ to_nora: true })).toBe("owed to Nora");
  expect(await told(null)).toBeNull();
  // Once it has ended nobody owes it and no day waits for it.
  answers((path) => (path === ONE ? ok({ ...guide, state: "settled", owed: { by: theo, by_nora: false, to: you, to_nora: false } }) : undefined));
  await show(() => <ThreadPage id="thread-guide" />);
  await sees(() => expect(box.querySelector(".thread-top")?.textContent).toContain("Settled"));
  expect(box.querySelector(".thread-top")!.textContent).not.toMatch(/owed|By |Due|Overdue/);
});

test("of many notes of one matter the newest say how it stands, and the others wait behind Earlier", async () => {
  await show(() => <ThreadPage id="thread-print" />);
  await sees(() => expect(headings()).toContain("Who comes to print night"));
  const open = [...box.querySelectorAll(".part")].map((p) => p.textContent);
  expect(open[0]).toMatch(/^Still openWho brings the paper/);
  expect(open).toHaveLength(2);
  expect(box.querySelector(".earlier-parts")!.textContent).toMatch(/^Earlier: 2 notesMonday or Tuesday.*First names for print night/);
});

test("what it comes from shows three, then all of them, and what one person said in a row stands together", async () => {
  await show(() => <ThreadPage id="thread-print" />);
  await sees(() => expect(button("Show all 11")).toBeTruthy());
  const seen = () => [...box.querySelectorAll(".seer")].map((g) => g.querySelectorAll(".piece").length);
  expect(seen()).toEqual([1, 2]);
  await press("Show all 11");
  expect(seen().reduce((a, b) => a + b)).toBe(11);
  // Each link by its site and what its address says of the page, beside words or alone.
  expect([...box.querySelectorAll<HTMLAnchorElement>(".seen .site")].map((a) => [a.textContent, a.href, a.closest(".bub")!.textContent])).toEqual([
    ["example.com · washi", "https://www.example.com/paper/washi", "this one sells it by weight example.com · washi"],
    ["en.wikipedia.org · Relief printing", "https://en.wikipedia.org/wiki/Relief_printing", "en.wikipedia.org · Relief printing"],
  ]);
  // A picture that came without words stands for itself.
  expect([...box.querySelectorAll(".seen .bub[data-sent]")].map((b) => b.textContent)).toEqual(["A voice message"]);
  expect(button("Show fewer")).toBeTruthy();
});

test("how a thread came about is told of the row it stands on", async () => {
  const way = () => box.querySelector<HTMLAnchorElement>("a[href*=tell]");
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(way()).toBeTruthy());
  const told = new URL(way()!.href).searchParams.get("tell")!;
  expect([holding(told)?.thread, holding("thread-dinner")]).toEqual(["thread-dinner", null]);
});

test.each([
  ["being_delivered", "Nora is sending something about this at this moment, so it was not stopped. Try again shortly."],
  ["already_ended", "This had already ended."],
  ["owed_to_no_one_person", "This is not yours alone to stop. Tell Nora what you would like changed."],
])("a stop that is refused as %s says why and is not shown as done, and the next press is a new act", async (reason, why) => {
  const sent = acts(() => said({ reason }, "rejected"));
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe(why));
  expect(box.querySelector(".meta [role=status]")!.textContent).toBe("");
  await press("Stop this");
  await sees(() => expect(sent).toHaveLength(2));
  expect(sent[0]).toMatchObject({ kind: "stop", unit: "unit-sample", subject: "thread-passport" });
  expect(sent[0]!.id).not.toBe(sent[1]!.id);
});

test("why a stop was refused still stands once the thread, read again, can no longer be stopped", async () => {
  let stoppable = true;
  answers((path) => (path === ONE ? ok({ ...sample("thread-passport"), stoppable }) : undefined));
  acts(() => { stoppable = false; return said({ reason: "owed_to_someone_else" }, "rejected"); });
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect(button("Stop this")).toBeTruthy());
  await press("Stop this");
  await press("Stop this");
  await sees(() => expect([button("Stop this"), box.querySelector("[role=alert]")?.textContent]).toEqual([undefined, "This is not yours alone to stop. Tell Nora what you would like changed."]));
});

test("a thread says when and where it takes place, who asked for it and who comes, and takes the viewer's own answer", async () => {
  await show(() => <ThreadPage id="thread-football" />);
  await sees(() => expect(headings()).toContain("Tonight, 20:00 to 22:00"));
  expect(box.querySelector(".side")!.textContent).toMatch(/The park pitchesTonight, 20:00 to 22:00Theo invited youGoingMaybeCan't.*Sunday hikers will see your answer\./);
  await press("Maybe");
  await sees(() => expect([...box.querySelectorAll(".side li .small")].map((l) => l.textContent)).toEqual(["Going", "Going", "Maybe", "Can't"]));
  sampleState.picks.delete(`offer-thread-football/${people.you.id}`);
});

test("where a place is still open, both are named, and one that cannot be told is no single place", async () => {
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(box.querySelector(".side")!.textContent).toContain("Harbour Lane or Kiln Street, not settled yet"));
  await act(async () => root.unmount());
  const { event, ...dinner } = sample("thread-dinner");
  one({ ...dinner, event: { ...event!, places: [{ id: null, name: "Harbour Lane", point: null, words: null }, { id: null, name: null, point: null, words: null }] } });
  await show(() => <ThreadPage id="thread-dinner" />);
  await sees(() => expect(headings()).toContain("Wednesday, 19:30"));
  expect(box.querySelector(".side")!.textContent).not.toContain("Harbour Lane");
});

test("a place that nobody saved has a small map where Nora found it, says whose data that is, and has a way there by its name", async () => {
  const { event, ...dinner } = sample("thread-dinner"), found = { id: null, name: "Cedar Hall", point: { lat: 4, lng: 3 }, words: "Cedar Hall & Yard" }, bare = { ...found, name: "Willow Yard", point: null, words: "Willow Yard" };
  const told = async (places: NonNullable<ThreadDetail["event"]>["places"], more = {}) => {
    const thread = { ...dinner, event: { ...event!, places, ...more } };
    answers((path, query) => (path === ONE ? ok(thread) : path === LIST ? ok(page("since" in query && !thread.event.since ? [] : [thread])) : undefined));
    await show(() => <ThreadPage id="thread-dinner" />);
    await sees(() => expect(box.querySelector(".takes")).toBeTruthy());
    const side = box.querySelector(".side")!, says = side.textContent!;
    const seen = { map: side.querySelector(".scene")?.tagName ?? null, ways: [...side.querySelectorAll<HTMLAnchorElement>("a[target=_blank]")].map((a) => new URL(a.href).searchParams.get("query")), named: /Cedar Hall/.test(says), credit: says.includes("CSDI Portal") };
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    return seen;
  };
  expect(await told([found])).toEqual({ map: "A", ways: ["Cedar Hall & Yard"], named: true, credit: true });
  expect(await told([bare])).toEqual({ map: null, ways: ["Willow Yard"], named: false, credit: false });
  expect((await told([found, bare])).ways).toEqual(["Cedar Hall & Yard", "Willow Yard"]);
  // Without a day it is on no large map, so the small one leads nowhere.
  expect(await told([found], { since: null, until: null, date: null })).toMatchObject({ map: "DIV", credit: true });
  expect(await told([{ ...bare, words: null }])).toMatchObject({ map: null, ways: [] });
});

test("the list says whose data a found place is, and shows neither of two places before the saved ones are read", async () => {
  const { event, ...dinner } = sample("thread-dinner"), found = { id: null, name: "Cedar Hall", point: { lat: 4, lng: 3 }, words: "Cedar Hall" };
  let read: () => void = () => {};
  const waits = new Promise<void>((done) => (read = done)), list = (places: object[]) => page([{ ...dinner, event: { ...event!, places } } as ThreadDetail]);
  answers((path) => (path === LIST ? ok(list([event!.places[0]!, found])) : path === "/v1/presence/places" ? waits.then(() => ok(page([]))) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect([box.querySelectorAll("a.thumb").length, box.querySelectorAll(".thumb.waits").length, box.textContent!.includes("CSDI Portal")]).toEqual([0, 1, true]));
  await act(async () => read());
  await sees(() => expect(box.querySelectorAll("a.thumb")).toHaveLength(1));
});

test("a thread that is open after its event ended leads to the place, for the map has the event no more", async () => {
  const dinner = sample("thread-dinner"), leads = (link: string) => box.querySelector(link)?.getAttribute("href");
  const pages = async (coming: ThreadDetail[]) => {
    answers((path, query) => (path === LIST ? ok(page("since" in query ? coming : [dinner])) : undefined));
    const all = [];
    for (const [what, link] of [[() => <ThreadsPage />, ".thumb"], [() => <ThreadPage id="thread-dinner" />, ".scene"]] as const) {
      await show(what);
      await sees(() => expect(leads(link)).toContain(coming.length ? "event=" : "place="));
      all.push(leads(link));
      await act(async () => root.unmount());
    }
    vi.restoreAllMocks();
    return all;
  };
  expect(await pages([dinner])).toEqual(Array(2).fill("/circle?event=thread-dinner"));
  expect(await pages([])).toEqual(Array(2).fill("/circle?place=place-pier"));
  await show(() => <ThreadsPage />);
});

test("a question put to others does not ask the viewer in the list", async () => {
  answers((path) => (path === LIST ? ok(page([{ ...sample("thread-dinner"), offer: { ...offerItem("offer-dinner")!, can_pick: false } }])) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect(titles()).toHaveLength(1));
  expect([box.querySelector(".ans"), box.textContent!.includes("Waits on you")]).toEqual([null, false]);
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

test("a long list is parted by when its threads last changed, and can be read for one person", async () => {
  const day = 86_400_000, th = (n: number, days: number, who: { id: string; name: string | null }) => ({ ...sample("thread-taipei"), id: `t${n}`, title: `Matter ${n}`, event: null, since: null, until: null, next: [], next_delivery_at: null, people: [who], changed_at: new Date(nowMs() - days * day).toISOString() });
  answers((path) => (path === LIST ? ok(page([0, 0, 2, 3, 9, 10, 40, 50, 60].map((days, i) => th(i, days, i % 3 ? people.mei : people.theo)))) : undefined));
  await show(() => <ThreadsPage />);
  await sees(() => expect([...box.querySelectorAll(".spell")].map((s) => s.textContent)).toEqual(["Today2", "This week2", "This month2", "Quiet for longer3"]));
  expect([...box.querySelectorAll(".facepick button")].map((b) => b.getAttribute("aria-label"))).toEqual(["Only Mei", "Only Theo"]);
  await act(async () => root.unmount());
  await show(() => <ThreadsPage who={people.theo.id} />);
  await sees(() => expect(titles()).toEqual(["Matter 0", "Matter 3", "Matter 6"]));
  expect(box.querySelector(".facepick [aria-pressed=true]")!.getAttribute("aria-label")).toBe("Only Theo");
});

/** Threads of one person each, a page of them for each list of names. */
const pagesOf = (...pages: { id: string; name: string | null }[][]) => answers((path, { cursor }) => {
  const n = Number(cursor ?? 0);
  return path === LIST ? ok({ ...page(pages[n]!.map((who, i) => ({ ...sample("thread-taipei"), id: `t${n}-${i}`, title: `${who.name} ${n}-${i}`, people: [who] }))), next_cursor: pages[n + 1] ? `${n + 1}` : null }) : undefined;
});

test("a list that is read for one person says so however short it is, and leads back to everyone's", async () => {
  pagesOf([people.theo, people.mei, people.mei]);
  await show(() => <ThreadsPage who={people.theo.id} />);
  await sees(() => expect(titles()).toEqual(["Theo 0-0"]));
  expect(box.querySelector(".onlyone")!.textContent).toBe("Only TheoShow everyone's");
});

test("whoever no thread that was read is about is named, and nobody else's threads stand under that name", async () => {
  pagesOf([people.mei], [people.theo]);
  await show(() => <ThreadsPage who={people.theo.id} />);
  await sees(() => expect(box.querySelector(".onlyone")?.textContent).toBe("None of these threads is about Theo.Show everyone's"));
  expect(titles()).toEqual([]);
  await press("More threads");
  await sees(() => expect(titles()).toEqual(["Theo 1-0"]));
});

test("more threads of which none is about the one who is chosen leave the page and the keyboard where they are", async () => {
  pagesOf([people.theo], [people.mei], [people.mei]);
  await show(() => <ThreadsPage who={people.theo.id} />);
  await sees(() => expect(titles()).toEqual(["Theo 0-0"]));
  await press("More threads");
  await sees(() => expect(api.GET).toHaveBeenCalledWith(LIST, expect.objectContaining({ params: { query: expect.objectContaining({ cursor: "1" }) } })));
  await act(async () => { await new Promise((go) => setTimeout(go, 50)); });
  expect([titles(), document.activeElement!.textContent]).toEqual([["Theo 0-0"], "More threads"]);
});

test("the course of a thread runs from the first words to what is next, and each thing with a row leads to its place in the graph", () => {
  const said = (id: string, days: number, more: object) => ({ id, text: id, at: new Date(nowMs() + days * 86_400_000).toISOString(), by: people.mei, part: null, state: null, reasoning: null, items_since: null, title: null, summary: null, form: "message", by_nora: false, room: null, attached: [], ...more });
  const whole = {
    ...sample("thread-taipei"), parts: [], rests_on: [said("noted", -2, { part: "situation", form: "situation" }), said("first", -5, {}), said("undated", 0, { at: null })],
    happened: [{ kind: "deed", text: "did", outcome: "answered", at: new Date(nowMs() - 86_400_000).toISOString(), incomplete: false }],
    next: [{ id: "n", text: "ask again", people: [], next_delivery_at: new Date(nowMs() + 86_400_000).toISOString() }], next_delivery_at: null,
  } as unknown as ThreadDetail;
  expect(courseOf(whole, nowMs()).map((k) => [k.text, k.as, k.row])).toEqual([["first", "said", "first"], ["noted", "noted", "noted"], ["did", "did", null], ["ask again", "next", null]]);
});
