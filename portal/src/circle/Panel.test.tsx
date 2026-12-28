import { focusManager, QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi, onTestFinished } from "vitest";
import { people } from "../api/sample/common";
import { onceDone } from "../testWait";

// The clock of the sample runs twenty times as fast as ours, so on a slow machine it would be another hour for the later tests. Here it runs as ours,
// and what goes by its pace does not slow down once its first minutes are over.
vi.mock("../api/sample/clock", async (real) => {
  const clock = await real<typeof import("../api/sample/clock")>(), opened = Date.now(), start = clock.sampleNow(), pace = clock.samplePace();
  return { samplePace: () => pace, sampleNow: () => start + Date.now() - opened };
});

let box: HTMLElement, root: Root, client: QueryClient;
const scrolled = vi.fn();
type Page = Awaited<ReturnType<typeof load>>;
/** The page and what it shares, all from one loading of its modules. */
async function load() {
  const [{ Panel }, { TimeBar }, { CityMap }, { useSignalRead }, moment, session, { newCache }, { demo }, { sampleState }, fetched, { zone }] = await Promise.all([
    import("./Panel"), import("./TimeBar"), import("./CityMap"), import("./signal"), import("./moment"), import("../shell/session"), import("../api/cache"), import("../api/demo"), import("../api/sample/state"), import("../api/sample/fetch"), import("../zone"),
  ]);
  return { Panel, TimeBar, CityMap, useSignalRead, moment, session, newCache, demo, sampleState, zone, ...fetched };
}
async function show({ Panel, TimeBar, CityMap, useSignalRead, session, moment, newCache }: Page, start: Parameters<Page["moment"]["change"]>[0] = {}, beside?: ReactNode) {
  session.askAgain();
  session.present({ person: people.you, operator: true });
  moment.change(start);
  const Read = () => (useSignalRead(), null);
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: () => <><Read />{beside}<div className="deck"><CityMap /><TimeBar /><Panel /></div></> });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  client = newCache();
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const words = () => box.querySelector(".panel")!.textContent!.replace(/\u200c/g, "");
const says = (what: string) => vi.waitFor(() => onceDone(() => expect(words()).toContain(what)));
const button = (name: string) => [...box.querySelectorAll<HTMLButtonElement>(":is(.panel, .time, .mtop) button")].find((b) => b.textContent!.includes(name) || b.ariaLabel === name)!;
const press = (el: HTMLElement) => act(async () => { el.focus(); el.click(); });
const type = (field: string, text: string) => act(async () => { const el = box.querySelector<HTMLInputElement>(field)!; Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, text); el.dispatchEvent(new Event("input", { bubbles: true })); });
const settled = () => vi.waitFor(() => onceDone(() => expect(client.isFetching()).toBe(0)));
type Positions = { from: { failed?: string[] }; payload: { complete: boolean; items: { person: { id: string; name: string | null }; sharing: string; position: { coordinate: object; taken_at: string; driving: boolean } | null; place: object | null; since: string | null }[] } };
/** What was read of where people are, changed as if Nora had answered so. The page reads it anew every 1.5 s while it is looked at, so from then on nobody looks. */
const positions = (to: (read: Positions["payload"], all: Positions) => void) => act(async () => { focusManager.setFocused(false); await client.cancelQueries({ queryKey: ["positions"] }); client.setQueryData(["positions"], (was: Positions | undefined) => { const now = structuredClone(was!); to(now.payload, now); return now; }); });
/** Takes somebody out of what was read of a day. */
const nothingOf = (id: string, date: string) => act(async () => { for (const what of ["stays", "trips"]) client.setQueryData(["map", "days", date, what], (was: { payload: { items: { person: { id: string } }[] } } | undefined) => ({ ...was!, payload: { ...was!.payload, items: was!.payload.items.filter((s) => s.person.id !== id) } })); });
/** Somebody is at a point, or at a place as Nora says, in no stay that she has made out yet. */
const standsAt = (id: string, [longitude, latitude]: readonly [number, number], place: { id: string; name: string } | null = null) => positions((read) => { const them = read.items.find((p) => p.person.id === id)!; Object.assign(them, { place: place && { id: place.id, name: place.name, kind: null }, since: null, position: { ...them.position!, coordinate: { latitude, longitude }, driving: false } }); });
/** Answers one of the routes in a way of its own, until that is taken back. */
function answering({ routes }: Page, path: RegExp, answer: (url: URL, request: Request) => Promise<Response> | Response) {
  const mine: Page["routes"][number] = ["GET", path, (_m, request, url) => answer(url, request)];
  routes.unshift(mine);
  return () => void routes.splice(routes.indexOf(mine), 1);
}
const PLACES = /\/presence\/places$/;
const listOf = (items: object[], complete = true) => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items, complete, next_cursor: null, order: "id" } }));
const cannot = () => new Response(JSON.stringify({ outcome: "unavailable", when: new Date().toISOString(), payload: null }), { status: 503 });
/** The proposed reads, with one of them failing or changed. */
const sample = async () => ({ ...(await import("../api/sample/proposed")), ...(await import("../api/sample/days")), ...(await import("../api/client")) });
/** Keeps what is said to Nora, each once, as she takes it. */
const hearing = async (said: string[]) => {
  const { api } = await import("../api/client");
  vi.spyOn(api, "POST").mockImplementation((async (_: string, { body }: { body: { kind: string; text: string } }) => (expect(body.kind).toBe("message"), said.push(body.text), { data: { outcome: "complete", payload: null }, response: new Response() })) as never);
};
/** A spot where Nora knows no place, some way from Mei's studio. */
const nowhere = async (): Promise<[number, number]> => { const [x, y] = (await sample()).samplePlace("studio").at; return [x - 0.01, y - 0.01]; };
/** Begins to add something with the pin at a spot, as if the city were drawn, which no test can. */
async function pinned({ moment }: Page, kind: "event" | "place", at: [number, number] | null) {
  await vi.waitFor(() => onceDone(() => expect(moment.undrawn.get()).toBe(true)));
  await act(async () => { moment.undrawn.set(false); moment.startAdding(kind); moment.spot.set(at); });
}
const quiet = (page: Page, to: Parameters<Page["moment"]["change"]>[0]) => act(async () => page.moment.change(to));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  scrolled.mockClear();
  Object.assign(HTMLElement.prototype, { scrollTo(this: HTMLElement) { if (this.className === "deck") scrolled(); } });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  focusManager.setFocused(undefined);
  const { demo } = await import("../api/demo"), { view, startView } = await import("./moment");
  demo.answers.set("now");
  view.set(startView);
  document.body.replaceChildren();
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

test("with only what Nora serves today, the page shows people, Nora, the rooms, the places and what is planned", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  // A city that goes on opening: one that cannot be opened takes its pins away again.
  vi.doMock("../map/city", () => ({ City: { open: () => new Promise(() => {}) } }));
  onTestFinished(() => void vi.doUnmock("../map/city"));
  vi.resetModules();
  const page = await load();
  vi.stubGlobal("fetch", (r: Request) => page.sampleFetch(r));
  await show(page);
  await says("Sunday hikers");
  await says("Theo");
  expect(words()).toMatch(/Theo(At .+ · \d|Seen|Driving)/);
  expect(words()).toContain("RaviNot sharing where they are");
  expect(box.querySelector('.panel a[href="/nora"]')!.textContent).toContain("Nora");
  await says("Lucky Noodles");
  await says("Football at the park pitches tonight");
  expect(words()).not.toContain("can't be shown here yet");
  // The map draws its pins a moment after the words stand beside it.
  await vi.waitFor(() => onceDone(() => expect([".note", ".kinds", ".time", ".flag", ".plc"].map((c) => box.querySelectorAll(c).length)).toEqual([0, 1, 1, 5, 9])));
  expect([!!button("Add"), !!button("Play this day"), box.querySelectorAll(".day").length]).toEqual([true, true, 7]);
  await act(async () => page.moment.showDay(-1));
  await says("At Flat 12");
  // A link of hers may still name a moment long gone.
  await act(async () => page.moment.seek(Date.now() - 40 * 86_400_000));
  await says("Nora keeps nothing of this day.");
  expect([box.querySelector("[data-row=person-theo]"), /right now|Try again/.test(words()), !!button("Back to now")]).toEqual([null, false, true]);
});

test("an event at a place that Nora found has its flag there, and its card says whose data that is and has a way there", async () => {
  // A city that draws nothing: one that cannot be opened takes the flags away again.
  const credited = vi.fn(), own = { credited, free: { left: 0, top: 0, right: 0, bottom: 0 }, project: () => [0, 0], toward: () => null };
  vi.doMock("../map/city", () => ({ City: { open: async () => new Proxy(own, { get: (all, name) => (name === "then" ? undefined : all[name as keyof typeof all] ?? (() => undefined)) }) } }));
  onTestFinished(() => void vi.doUnmock("../map/city"));
  vi.resetModules();
  const page = await load();
  await show(page, { event: "thread-football" });
  await says("The park pitches");
  const flags = () => [...box.querySelectorAll<HTMLElement>(".flag[aria-pressed=true]")].map((f) => f.dataset.at), ways = () => box.querySelectorAll(".panel a[target=_blank]").length;
  await vi.waitFor(() => onceDone(() => expect([flags().length, ways(), words().includes("CSDI Portal")]).toEqual([1, 0, false])));
  const at = (places: object[]) => act(async () => void client.setQueriesData({ queryKey: ["map", "events"] }, (was: { payload: { items: { id: string; event: object }[] } } | undefined) => {
    const now = structuredClone(was!), it = now.payload.items.find((th) => th.id === "thread-football")!;
    it.event = { ...it.event, places };
    return now;
  }));
  const hall = { id: null, name: "Cedar Hall", point: { lat: 4, lng: 3 }, words: "Cedar Hall" };
  await at([hall]);
  await says("Cedar Hall");
  await vi.waitFor(() => onceDone(() => expect([flags(), ways(), words().includes("CSDI Portal")]).toEqual([["[3,4]"], 1, true])));
  await vi.waitFor(() => expect(credited.mock.lastCall![0]).toContain("CSDI Portal"));
  await at([{ ...hall, point: null }]);
  await vi.waitFor(() => onceDone(() => expect([flags(), ways(), words().includes("CSDI Portal")]).toEqual([[], 1, false])));
});

test("the menu says who is where from the live positions alone, beside every page", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const page = await load(), { NowMap } = await import("./Now");
  vi.stubGlobal("fetch", (r: Request) => page.sampleFetch(r));
  await show(page, {}, <nav><NowMap /></nav>);
  const menu = () => box.querySelector("nav")!.textContent!;
  await vi.waitFor(() => onceDone(() => expect(menu()).toMatch(/Theo(Just now|\d+ min ago)?(At .+ · \d|Seen|Driving)/)));
  expect(menu()).toContain("RaviNot sharing where they are");
  expect([menu().includes("can't be read"), box.querySelectorAll("nav .note").length]).toEqual([false, 0]);
  // A position says how old it is, here as on the map.
  await positions((read) => { const { position } = read.items.find((p) => p.person.id === people.theo.id)!; position!.driving = true; position!.taken_at = new Date(Date.now() - 40.5 * 60_000).toISOString(); });
  await vi.waitFor(() => onceDone(() => expect(menu()).toContain("Theo40 min agoDriving")));
  // Nora may not be able to tell a name.
  await positions((read) => { for (const { person } of read.items) if (person.id !== people.you.id) person.name = null; });
  await vi.waitFor(() => onceDone(() => expect([menu().match(/Somebody/g)?.length, words().match(/Somebody/g)?.length]).toEqual([3, 3])));
  expect(/Theo|null|person-|\[object/.test(menu() + [...box.querySelectorAll(".panel [data-row^=person-]")].map((row) => row.textContent).join())).toBe(false);
  // Large at the start of a line, and not within one. Where the sample has somebody goes by the hour, so she is put there.
  await positions((read) => {
    const mei = read.items.find((p) => p.person.id === people.mei.id)!;
    Object.assign(mei, { place: { id: "place-studio", kind: "saved", name: "Mei's studio" }, since: new Date(Date.now() - 60_000).toISOString() });
    mei.position!.driving = false;
  });
  await act(async () => page.moment.pickPlace("place-studio"));
  await says("Here now: somebody");
});

test("an answer to an invitation keeps the keyboard where it was, with the answer on it", async () => {
  const page = await load();
  await show(page);
  await says("Football");
  const [going] = [...box.querySelectorAll<HTMLButtonElement>(".ans .chip")];
  await press(going!);
  await vi.waitFor(() => onceDone(() => expect(going!.ariaPressed ?? going!.getAttribute("aria-pressed")).toBe("true")));
  expect([document.activeElement === going, going!.isConnected, going!.disabled]).toEqual([true, true, false]);
});

test("what cannot be read is said once, and what appears because of it does not ask again", async () => {
  const page = await load();
  let asked = 0;
  page.demo.answers.set("unread");
  // Were it asked for again and again, the page would never come to rest: after a few times it hears nothing more.
  answering(page, PLACES, () => (++asked > 5 ? new Promise<Response>(() => {}) : cannot()));
  await show(page);
  await says("The map can't be read right now.");
  await act(async () => new Promise((r) => setTimeout(r, 300)));
  expect([[...box.querySelectorAll(".panel .note")].map((n) => n.firstChild!.textContent), asked]).toEqual([["The map can't be read right now."], 1]);
});

test("what a link leads to is waited for, and nothing else is shown in its place", async () => {
  const page = await load();
  await show(page);
  for (const [read, to] of [[["map", "places"], { place: "place-peak" }], [["map", "events"], { place: null, event: "thread-print" }], [["positions"], { event: null, who: people.theo.id }]] as const) {
    page.demo.answers.set("now");
    await act(async () => void client.resetQueries());
    await vi.waitFor(() => onceDone(() => expect(client.isFetching()).toBe(0)));
    page.demo.answers.set("late");
    await act(async () => void client.resetQueries({ queryKey: [...read] }));
    await quiet(page, to);
    expect([read, words()]).toEqual([read, "Still loading: The map"]);
  }
});

test("a link to what is not there says so above everyone else, the same for each kind", async () => {
  const page = await load();
  await show(page, { place: "gone" });
  for (const to of [{}, { place: null, who: "gone" }, { who: people.ravi.id }, { who: null, event: "gone" }]) {
    await quiet(page, to);
    await says("This is not on your map.");
    expect([box.querySelectorAll(".panel .nothing").length, words().includes("Theo")]).toEqual([1, true]);
  }
  await quiet(page, { event: null });
  expect(words()).not.toContain("This is not on your map.");
});

test("of places that were read only in part, none is said to be missing", async () => {
  const page = await load(), { samplePlaces } = await sample();
  answering(page, PLACES, () => listOf(samplePlaces(), false));
  await show(page, { place: "gone" });
  await says("Theo");
  await settled();
  expect([words().includes("This is not on your map."), words().match(/There is more than could be shown here\./g)?.length]).toEqual([false, 1]);
});

test("while the places are not read an event says where it is by the name Nora gave it, and never by a place's id", async () => {
  const page = await load();
  answering(page, PLACES, cannot);
  await show(page);
  await says("The park pitches");
  await says("Your places can't be read right now.");
  expect(words()).not.toContain("place-");
  await quiet(page, { event: "thread-print" });
  await says("Mei's studio");
  await says("Your places can't be read right now.");
  expect(words()).not.toContain("place-");
});

test("where Nora has set up no event yet, the page says how one comes, and never that something is wrong", async () => {
  const page = await load(), back = answering(page, /^\/v1\/graph\/threads$/, () => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: [], complete: true, next_cursor: null } })));
  await show(page);
  await says("Events stand here once Nora sets one up. Tell her what, when and where.");
  await quiet(page, { day: 1, live: false });
  await says("Events stand here once Nora sets one up.");
  expect(box.querySelector(".note")).toBeNull();
  back();
});

test("events that are hidden are left out of a day ahead and of a place, and can be shown from there", async () => {
  const page = await load();
  await show(page);
  await says("Print night");
  await quiet(page, { place: "place-pitch" });
  expect(words()).toContain("Football");
  await quiet(page, { hidden: ["events"] });
  expect(words()).not.toContain("Football");
  await quiet(page, { place: null, day: 1, live: false });
  expect([words().includes("Events are hidden."), words().includes("Print night")]).toEqual([true, false]);
  await press(button("Show them"));
  expect(words()).toContain("Print night");
  expect(document.activeElement!.tagName).toBe("H2");
});

test("the focus goes to the heading of what is chosen and back to its row, and leaves alone whoever is elsewhere", async () => {
  const page = await load();
  await show(page, {}, <input id="talk" />);
  await says("Theo");
  await press(box.querySelector<HTMLElement>("[data-row=person-theo]")!);
  expect([document.activeElement!.tagName, document.activeElement!.textContent, scrolled.mock.calls.length]).toEqual(["H2", "Theo", 1]);
  await press(box.querySelector<HTMLElement>(".who .ib")!);
  expect((document.activeElement as HTMLElement).dataset.row).toBe("person-theo");
  box.querySelector<HTMLElement>("#talk")!.focus();
  await quiet(page, { place: "place-flat" });
  expect(document.activeElement!.id).toBe("talk");
});

test("a row that turns the map brings it back into sight", async () => {
  const page = await load();
  await show(page, { who: people.theo.id });
  await says("The Peak");
  scrolled.mockClear();
  await press(button("The Peak"));
  expect([page.moment.view.get().live, scrolled.mock.calls.length]).toEqual([false, 1]);
});

test("a place that Nora cannot be asked about is told all the same, and offers no question", async () => {
  const page = await load();
  await show(page, { place: "place-peak" });
  await vi.waitFor(() => onceDone(() => expect(button("Ask Nora about this")).toBeTruthy()));
  await act(async () => void client.setQueryData(["map", "places"], (was: { payload: { items: { id: string }[] } } | undefined) => ({ ...was!, payload: { ...was!.payload, items: was!.payload.items.map((p) => ({ ...p, unit_primary: p.id !== "place-peak" })) } })));
  await vi.waitFor(() => onceDone(() => expect(button("Ask Nora about this")).toBeUndefined()));
  await says("Nobody is here now");
});

test("a place says who was there at the moment shown, and who is there only now", async () => {
  const page = await load();
  await show(page, { place: "place-peak" });
  await says("Nobody is here now");
  await act(async () => page.moment.seek(page.moment.startOf(0) + 12 * 60 * page.moment.MINUTE));
  expect(words()).toMatch(/Here at 12:00: you, Theo,? and Mei/);
  await act(async () => page.moment.seek(page.moment.startOf(0) + 7 * 60 * page.moment.MINUTE));
  expect(words()).toContain("Nobody was here at 07:00");
  await act(async () => page.moment.showDay(2));
  await quiet(page, { place: "place-peak" });
  expect(words()).not.toMatch(/was here|is here|Here at/);
});

test("that nobody was at a place is said only when the day of everyone who shares is known", async () => {
  const page = await load();
  await show(page, { place: "place-peak" });
  await says("Nobody is here now");
  await act(async () => page.moment.showDay(-1));
  await says("Nobody was here at 12:00");
  // Someone of whom it cannot be told whether they share might have been.
  await positions((read) => { read.items.find((p) => p.person.id === people.ravi.id)!.sharing = "unavailable"; });
  await says("Can't tell who was here at 12:00");
  await positions((read) => { read.items.find((p) => p.person.id === people.ravi.id)!.sharing = "not_sharing"; });
  await says("Nobody was here at 12:00");
  // And someone who shares, of whom the day has nothing at all.
  await nothingOf(people.theo.id, page.moment.dateOf(-1));
  await says("Can't tell who was here at 12:00");
});

test("who has just come to a place is told, and not that no visit was seen", async () => {
  const page = await load(), { samplePlace } = await sample();
  await show(page, { place: "place-pitch" });
  await says("No visit was seen in the last few days.");
  await standsAt(people.you.id, samplePlace("pitch").at, samplePlace("pitch"));
  await says("Here now: you");
  expect(words()).not.toContain("No visit was seen");
});

test("of a place that somebody saved for their group it is said who is there now, and never that nobody came, for no day names it", async () => {
  const page = await load(), { samplePlace } = await sample();
  await show(page, { place: "place-coffee" });
  await says("Nobody is here now");
  await settled();
  expect([words().includes("This week"), words().includes("No visit was seen")]).toEqual([false, false]);
  await standsAt(people.you.id, samplePlace("coffee").at, samplePlace("coffee"));
  await says("Here now: you");
  await act(async () => page.moment.showDay(-1));
  await says("Everybody in your group");
  expect(words()).not.toMatch(/was here|Here at/);
});

test("a part of a day that fails is told once, as a part", async () => {
  const page = await load();
  const [trips, together] = [/\/trips$/, /\/times-together$/].map((path) => answering(page, path, cannot));
  await show(page);
  for (const [heal, others] of [[together, 1], [trips, 0]] as const) {
    await says("Part of this day can't be read right now.");
    expect([box.querySelectorAll(".panel .note").length, /This day can't|Part of this day can't be read\./.test(words()), others]).toEqual([1, false, others]);
    heal!();
    await press(button("Try again"));
    await settled();
  }
  await vi.waitFor(() => onceDone(() => expect(box.querySelectorAll(".panel .note").length).toBe(0)));
});

test("somebody whose name cannot be told has a word for it everywhere, the day bar included", async () => {
  const page = await load();
  await show(page);
  await says("Theo");
  await settled();
  // Known by their position alone, as everyone is where no day is served.
  await nothingOf(people.theo.id, page.moment.dateOf(0));
  await positions((read) => { read.items.find((p) => p.person.id === people.theo.id)!.person.name = null; });
  await says("Somebody");
  expect([...box.querySelectorAll<HTMLElement>(".lane .av")].map((face) => face.title)).toEqual([people.you.name, "somebody", people.mei.name]);
});

test("a stay goes on by the newest position alone, and has ended once that is in it no more, in the day and at the place", async () => {
  const page = await load(), { samplePlace } = await sample();
  await show(page, { who: people.you.id });
  await vi.waitFor(() => onceDone(() => expect(words()).toMatch(/At Flat 12 · 1 h \d\d min/)));
  await says("Flat 12Since 12:50");
  await standsAt(people.you.id, samplePlace("coffee").at, samplePlace("coffee"));
  await says("Tide Coffee");
  expect(words()).toMatch(/Flat 1212:50 to 14:\d\d/);
  await quiet(page, { who: null, place: "place-flat" });
  await says("12:50 to 14:");
  expect(words()).not.toContain("Since 12:50");
});

test("where it cannot be told whether somebody is still there, the page says when they were last seen, and since when of nobody", async () => {
  const page = await load();
  await show(page, { who: people.you.id });
  await says("Flat 12Since 12:50");
  await positions((read, all) => { all.from.failed = ["presence.stays"]; Object.assign(read.items.find((p) => p.person.id === people.you.id)!, { place: null, since: null }); });
  await says("From 12:50, last seen 14:");
  expect(/[Ss]ince 12:50|12:50 to/.test(words())).toBe(false);
});

test("a day that cannot be read, or only in part, says so and is not told as an empty one", async () => {
  const page = await load();
  await show(page);
  await says("Theo");
  await act(async () => page.moment.showDay(-6));
  await says("This day can't be read right now.");
  expect(words()).not.toContain("There is nothing to show");
  await act(async () => page.moment.showDay(-5));
  await says("Part of this day is not known.");
  expect(words()).toContain("Theo's office");
  await quiet(page, { place: "place-peak" });
  await says("Can't tell who was here at 12:00");
});

test("who saved a place renames it or removes it for everyone, and nobody else is offered to", async () => {
  const page = await load();
  await show(page, { place: "place-noodles" });
  await says("Lucky Noodles");
  expect([button("Rename"), button("Remove")]).toEqual([undefined, undefined]);
  await quiet(page, { place: "place-coffee" });
  await press(button("Rename"));
  await press(button("Cancel"));
  expect(document.activeElement!.textContent).toBe("Rename");
  await press(button("Rename"));
  await type("#place-name", "Tide Tea");
  await press(button("Save"));
  await vi.waitFor(() => onceDone(() => expect(box.querySelector(".who h2")!.textContent).toBe("Tide Tea")));
  expect(document.activeElement!.textContent).toBe("Rename");
  await press(button("Remove"));
  expect(document.getElementById(box.querySelector(".leave")!.getAttribute("aria-labelledby")!)!.textContent).toMatch(/^Remove Tide Tea for everybody/);
  await press(button("Keep it"));
  expect(document.activeElement!.textContent).toBe("Remove");
  // Somebody changed it meanwhile: what was seen is not what would be removed.
  page.sampleState.places.set("place-coffee", { ...page.sampleState.places.get("place-coffee")!, revision: 9 });
  await press(button("Remove"));
  expect(words()).toContain("Remove Tide Tea for everybody in your group? Nora stops using it too.");
  await press([...box.querySelectorAll<HTMLButtonElement>(".leave button")].find((b) => b.textContent === "Remove")!);
  await vi.waitFor(() => onceDone(() => expect(box.querySelector(".leave [role=alert]")?.textContent).toMatch(/^This place was changed meanwhile/)));
  await vi.waitFor(() => onceDone(() => expect(client.getQueryData<{ payload: { items: { id: string; revision: number }[] } }>(["map", "places"])!.payload.items.find((p) => p.id === "place-coffee")!.revision).toBe(9)));
  // It is read, and drawn a turn later.
  await act(async () => void (await new Promise((go) => setTimeout(go, 20))));
  await press([...box.querySelectorAll<HTMLButtonElement>(".leave button")].find((b) => b.textContent === "Remove")!);
  await vi.waitFor(() => onceDone(() => expect([page.moment.view.get().place, words().includes("Tide Tea")]).toEqual([null, false])));
});

/** Every operation that is sent, answered in turn: lost on the way, or by the sample. */
function sending(page: Page, ...lost: boolean[]) {
  const sent: Record<string, unknown>[] = [], at = page.routes.findIndex(([method, path]) => method === "POST" && path.test("/v1/intake/operations")), [method, path, real] = page.routes[at]!;
  page.routes[at] = [method, path, async (m, request, url) => { sent.push(await request.clone().json() as Record<string, unknown>); if (lost.shift()) throw new TypeError("no way to Nora"); return real(m, request, url); }];
  return sent;
}

test("opened from a mark on the map the form takes the keyboard to its heading, also when its code comes late", async () => {
  const page = await load();
  vi.stubGlobal("fetch", (r: Request) => page.sampleFetch(r));
  await show(page);
  await says("Sunday hikers");
  const mark = Object.assign(document.createElement("div"), { className: "marks", innerHTML: "<button>Mei</button>" });
  document.body.append(mark);
  mark.querySelector("button")!.focus();
  await act(async () => page.moment.startAdding("event"));
  await vi.waitFor(async () => { await act(async () => {}); expect(document.activeElement?.textContent).toBe("Add to the map"); });
  mark.remove();
});

test("a place is saved for everybody in the group, who are told of before; asked again after no answer it is the same one", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const page = await load(), { samplePlace } = await sample(), sent = sending(page, true);
  vi.stubGlobal("fetch", (r: Request) => page.sampleFetch(r));
  await show(page);
  await says("Lucky Noodles");
  await pinned(page, "place", [...samplePlace("pitch").at]);
  await says("Everybody in your group will see this place: its name, your note, where it is, and that you saved it.");
  expect([box.querySelector("#add-room"), box.querySelector("#add-day"), button("Tell Nora")]).toEqual([null, null, undefined]);
  await type("#add-name", " Court\u200b two ");
  await press(button("Save the place"));
  await says("Nora did not answer. Try again.");
  await press(button("Save the place"));
  await vi.waitFor(() => onceDone(() => expect(box.querySelector(".who h2")?.textContent).toBe("Court two")));
  expect(words()).toContain("Saved by you");
  const { id, ...asked } = sent[0]!, [longitude, latitude] = samplePlace("pitch").at;
  expect([sent.length, sent[1]!.id]).toEqual([2, id]);
  expect(asked).toEqual({ kind: "save_place", unit: "unit-sample", name: "Court two", note: null, radius_m: null, coordinate: { latitude, longitude } });
  // A name that the group has already is refused in words, and what was typed stays.
  await act(async () => page.moment.startAdding("place"));
  await type("#add-name", "tide coffee");
  await press(button("Save the place"));
  await says("Your group already has a place with this name. Choose another one.");
  expect(box.querySelector<HTMLInputElement>("#add-name")!.value).toBe("tide coffee");
});

test("whoever is in no group is told that a place needs one, and is given nothing to press", async () => {
  const page = await load();
  answering(page, /\/management\/rooms$/, () => listOf([]));
  await show(page);
  await act(async () => page.moment.startAdding("place"));
  await says("A place is saved for a group, and you are in none here yet.");
  expect([button("Save the place"), !!button("Cancel")]).toEqual([undefined, true]);
});

test("a place whose saver has left can be removed by anybody in the group, and renamed by nobody", async () => {
  const page = await load(), { samplePlaces } = await sample();
  answering(page, PLACES, () => listOf(samplePlaces().map((p) => (p.id === "place-noodles" ? { ...p, saved_by: null, revision: 1 } : p))));
  await show(page, { place: "place-noodles" });
  await says("Saved by somebody who has left");
  expect([button("Rename"), !!button("Remove")]).toEqual([undefined, true]);
});

test("a place saved by somebody whose name cannot be told is saved by somebody, and never by an id", async () => {
  const page = await load(), { samplePlaces } = await sample();
  answering(page, PLACES, () => listOf(samplePlaces().map((p) => (p.id === "place-noodles" ? { ...p, saved_by: { id: "person-ravi", name: null } } : p))));
  await show(page, { place: "place-noodles" });
  await says("Saved by somebody");
  expect(words()).not.toMatch(/person-|null|without a name|has left/);
});

/** The form for a place with a name typed, over rooms of two groups: `mine` are those that list the viewer, and the open one shows itself to anyone. */
async function forGroup() {
  const page = await load(), { samplePlace } = await sample(), sent = sending(page);
  const all = [["hikers", "a"], ["climbers", "b"], ["the open one", "c"]].map(([name, unit]) => ({ id: `room-${unit}`, platform: "signal", unit: `unit-${unit}`, unit_name: `The ${name}`, name: name! }));
  const now = { mine: all.slice(0, 2), held: null as Promise<void> | null };
  answering(page, /\/management\/rooms$/, async (url) => { await now.held; return listOf(url.searchParams.has("person") ? now.mine : all); });
  await show(page);
  await pinned(page, "place", samplePlace("pitch").at);
  await says("Everybody in The hikers will see this place");
  await type("#add-name", "Court two");
  const choice = () => box.querySelector<HTMLSelectElement>("#add-group");
  return { page, sent, all, now, choice, save: () => button("Save the place"), choose: (unit: string) => act(async () => { choice()!.value = unit; choice()!.dispatchEvent(new Event("change", { bubbles: true })); }) };
}

test("only groups that list the viewer are offered, and one that goes while the form is open is never changed for another by itself", async () => {
  const { sent, all, now, choice, save, choose } = await forGroup();
  expect([...choice()!.options].map((o) => o.text)).toEqual(["The hikers", "The climbers"]);
  now.mine = all.slice(1, 2);
  await act(async () => void client.resetQueries({ queryKey: ["rooms"] }));
  await says("The group you chose is not there for you any more. Choose who this place is for.");
  expect([save().disabled, words().includes("will see this place"), choice()!.selectedOptions[0]!.text, box.querySelector<HTMLInputElement>("#add-name")!.value]).toEqual([true, false, "Choose a group", "Court two"]);
  await act(async () => box.querySelector<HTMLFormElement>("form.addf")!.requestSubmit());
  expect(sent).toEqual([]);
  await choose("unit-b");
  await says("Everybody in your group will see this place");
  await press(save());
  await vi.waitFor(() => onceDone(() => expect(sent.map((s) => s.unit)).toEqual(["unit-b"])));
});

test("while the rooms are read again nothing can be saved, and no group is named meanwhile", async () => {
  const { now, save, choose } = await forGroup();
  await choose("unit-b");
  let go!: () => void;
  now.held = new Promise((done) => { go = done; });
  await act(async () => void client.resetQueries({ queryKey: ["rooms"] }));
  await says("Still loading: Your rooms");
  expect([save().disabled, /The (hikers|climbers)|your group/.test(words()), box.querySelector<HTMLInputElement>("#add-name")!.value]).toEqual([true, false, "Court two"]);
  await act(async () => go());
  await says("Everybody in The climbers will see this place");
  expect(save().disabled).toBe(false);
});

test("where the city cannot be drawn the form says that the map is needed, and takes no spot from before", async () => {
  const page = await load(), { samplePlace } = await sample();
  await show(page);
  await vi.waitFor(() => onceDone(() => expect(page.moment.undrawn.get()).toBe(true)));
  await act(async () => { page.moment.spot.set(samplePlace("pitch").at); page.moment.startAdding("place"); });
  await says("Choosing the spot needs the map, which can't be shown here.");
  await says("Everybody in your group");
  expect([button("Save the place").disabled, words().includes("Move the map")]).toEqual([true, false]);
});

test("an event at a spot with no name asks what it is called, and Nora is told that and how far it is from a place she knows", async () => {
  const page = await load();
  const said: string[] = [];
  await show(page);
  await says("Theo");
  await pinned(page, "event", await nowhere());
  await says("Where is it?");
  await vi.waitFor(() => onceDone(() => expect(words()).toContain("Mei")));
  expect(["name", "where"].map((id) => box.querySelector<HTMLInputElement>(`#add-${id}`)!.maxLength)).toEqual([80, 80]);
  await type("#add-name", "Picnic");
  await type("#add-where", "the old reservoir");
  await hearing(said);
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect(said).toHaveLength(1);
  expect(said[0]).toMatch(/at the old reservoir, about [\d.]+ km from Mei's studio, for Sunday hikers/);
  expect(said[0]).toMatch(/on \w+ \d+ \w+ from 19:00/);
  expect(words()).not.toMatch(/on the map|asks everyone/);
  expect(button("Open the conversation").tagName).toBe("BUTTON");
});

test("while no saved place is known, an event asks for no pin, and Nora is told it in the person's own words", async () => {
  const page = await load(), said: string[] = [];
  await hearing(said);
  await show(page);
  await says("Theo");
  await pinned(page, "event", null);
  await says("Move the map until the pin");
  expect([!!box.querySelector(".map[data-adding]"), button("Tell Nora").disabled]).toEqual([true, true]);
  await settled();
  await act(async () => void client.setQueryData(["map", "places"], (was: { payload: { items: object[] } } | undefined) => ({ ...was!, payload: { ...was!.payload, items: [] } })));
  await vi.waitFor(() => onceDone(() => expect([words().includes("pin"), box.querySelector(".map[data-adding]")]).toEqual([false, null])));
  await type("#add-name", "Picnic");
  await type("#add-where", "the old reservoir");
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect(said).toEqual([expect.stringMatching(/at the old reservoir, for Sunday hikers/)]);
});

test("what is asked for in a room names no place that only another circle keeps", async () => {
  const page = await load(), { samplePlace } = await sample();
  const said: string[] = [];
  await hearing(said);
  await show(page);
  await says("Flat 12");
  await pinned(page, "event", [...samplePlace("flat").at]);
  await says("Where is it?");
  expect(words()).toMatch(/from Lucky Noodles/);
  await type("#add-name", "Picnic");
  await type("#add-where", "by the steps");
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect([said.length, said[0]!.includes("Flat 12"), said[0]!.includes("Lucky Noodles")]).toEqual([1, false, true]);
});

/** Nora's rooms as somebody else would have them. */
const roomsAre = async (page: Page, to: (rooms: Room[]) => Room[]) => {
  const { roomList } = await import("../api/sample/circle"), all = roomList();
  return answering(page, /^\/v1\/management\/rooms$/, () => new Response(JSON.stringify({ ...all, payload: { ...all.payload!, items: to(all.payload!.items) } })));
};
type Room = { id: string; unit: string; name: string | null };

test("where the room an event was for goes, it is never asked in another by itself, and what was typed stays", async () => {
  const page = await load(), said: string[] = [];
  await hearing(said);
  await show(page);
  await says("Theo");
  await pinned(page, "event", await nowhere());
  await says("Where is it?");
  await settled();
  const room = () => box.querySelector<HTMLSelectElement>("#add-room")!, shown = room().value;
  await type("#add-name", "Picnic");
  await type("#add-where", "the old reservoir");
  await roomsAre(page, (all) => all.filter((r) => r.id !== shown));
  await act(async () => void client.invalidateQueries({ queryKey: ["rooms"] }));
  await says("The room you chose is not there for you any more.");
  expect([room().value, button("Tell Nora").disabled, box.querySelector<HTMLInputElement>("#add-name")!.value, box.querySelector("[aria-labelledby=add-who]")]).toEqual(["", true, "Picnic", null]);
  await act(async () => box.querySelector<HTMLFormElement>(".addf")!.requestSubmit());
  expect(said).toEqual([]);
  await act(async () => { room().value = [...room().options].at(-1)!.value; room().dispatchEvent(new Event("change", { bubbles: true })); });
  expect(words()).not.toContain("not there for you any more");
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect([said.length, said[0]!.includes("#general in Crag club")]).toEqual([1, true]);
});

test("rooms of one name are told apart by server, platform or group, in the choice and in what Nora is told", async () => {
  const page = await load(), said: string[] = [];
  await hearing(said);
  await roomsAre(page, ([first]) => [["r1", "u1", "Trips", "discord", "Crag club"], ["r2", "u1", "Trips", "discord", "Book club"], ["r3", "u2", "Trips", "signal"], ["r4", "u3", "Trips", "discord"], ["r5", "u3", "Cooks", "discord"], ["r6", "u4", "Trips", "discord"], ["r7", "u4", "Runners", "discord"]]
    .map(([id, unit, name, platform, server = null]) => ({ ...first!, id: id!, unit: unit!, unit_name: `Group ${unit}`, name: name!, platform, server })));
  await show(page);
  await says("Theo");
  await pinned(page, "event", await nowhere());
  const room = () => box.querySelector<HTMLSelectElement>("#add-room")!;
  await vi.waitFor(() => onceDone(() => expect([...room().options].map((o) => o.text)).toEqual(["Trips in Crag club", "Trips in Book club", "Trips in Signal", "Trips in Group u3", "Cooks", "Trips in Group u4", "Runners"])));
  await type("#add-name", "Picnic");
  await act(async () => { room().value = "r2"; room().dispatchEvent(new Event("change", { bubbles: true })); });
  if (box.querySelector("#add-where")) await type("#add-where", "the old reservoir");
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect(said[0]).toContain(", for Trips in Book club.");
});

test("two rooms of one name share no place that only one of them keeps", async () => {
  const page = await load(), { samplePlace } = await sample();
  await roomsAre(page, (all) => all.map((r) => ({ ...r, name: "Flat 12" })));
  await show(page);
  await says("Flat 12");
  await pinned(page, "event", [...samplePlace("flat").at]);
  await says("from Lucky Noodles");
  expect(words()).not.toContain("At Flat 12.");
});

test("the map draws a pin only while the form asks for one: not for a room that knows none of the places", async () => {
  const page = await load(), on = () => [words().includes("until the pin"), !!box.querySelector(".map[data-adding]")];
  await roomsAre(page, (all) => [...all, { ...all[0]!, id: "elsewhere", unit: "elsewhere", name: "Elsewhere" }]);
  await show(page);
  await says("Theo");
  await pinned(page, "event", await nowhere());
  await says("until the pin");
  expect(on()).toEqual([true, true]);
  const room = box.querySelector<HTMLSelectElement>("#add-room")!;
  await act(async () => { room.value = "elsewhere"; room.dispatchEvent(new Event("change", { bubbles: true })); });
  expect(on()).toEqual([false, false]);
  await quiet(page, { adding: "place" });
  expect(on()).toEqual([true, true]);
  await quiet(page, { adding: null });
  expect(on()).toEqual([false, false]);
});

test("on a device elsewhere the days of the bar and an hour that is picked are the group's own", async () => {
  const page = await load(), { zone } = await import("../zone"), { writtenDay } = await import("../time"), { dateOf } = page.moment;
  zone.set("Pacific/Kiritimati");
  const said: string[] = [];
  await hearing(said);
  await show(page);
  await says("Theo");
  await press(button("Earlier days"));
  const days = [...box.querySelectorAll<HTMLElement>(".day")].filter((d) => /\d/.test(d.textContent!));
  expect([days.length, days.filter((d) => d.textContent!.match(/\d+/)![0] !== d.ariaLabel!.match(/\d+/)![0]).map((d) => d.ariaLabel)]).toEqual([7, []]);
  await pinned(page, "event", await nowhere());
  await says("Where is it?");
  await type("#add-name", "Picnic");
  await type("#add-where", "the old reservoir");
  await press(button("Tell Nora"));
  await says("Nora has it");
  expect(said[0]).toContain(`on ${writtenDay(dateOf(1), true)} from 19:00 to 21:00`);
});

test("days older than the week are reached by an arrow, and are read only once one is opened", async () => {
  const page = await load();
  await show(page);
  await says("Theo");
  const days = () => [...box.querySelectorAll<HTMLElement>(".day")].map((d) => d.ariaLabel);
  const [first] = days();
  await press(button("Earlier days"));
  expect([days().length, days().includes(first!), button("Later days").tagName]).toEqual([7, false, "BUTTON"]);
  const read = () => client.getQueryCache().findAll({ queryKey: ["map", "days"] }).length / 3;
  expect(read()).toBe(1);
  await press(box.querySelectorAll<HTMLElement>(".day")[5]!);
  expect([read(), box.querySelector(".when")!.textContent!.includes(box.querySelectorAll<HTMLElement>(".day")[5]!.ariaLabel!)]).toEqual([2, true]);
  await press(button("Back to now"));
  expect(days()[0]).toBe(first);
  await press(button("Earlier days"));
  await press(button("Later days"));
  expect([days()[0], document.activeElement!.ariaLabel]).toEqual([first, "Earlier days"]);
});

const reaching = (page: Page, map_seconds: number | null) => answering(page, /\/installations$/, () => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: [{ id: "installation", timezone: page.zone.get(), map_seconds }], complete: true, next_cursor: null } })));

test("the bar goes back to the earliest day that is still kept whole, and the keyboard stays with it", async () => {
  const page = await load(), { dayWords } = await import("./words");
  reaching(page, 10 * 86_400);
  await show(page);
  await says("Theo");
  await vi.waitFor(() => onceDone(() => expect(button("Earlier days")).toBeTruthy()));
  await press(button("Earlier days"));
  expect([...box.querySelectorAll<HTMLElement>(".day")].map((d) => d.ariaLabel)).toEqual([-9, -8, -7, -6, -5, -4, -3].map((d) => dayWords(page.moment.startOf(d))));
  expect([button("Earlier days"), document.activeElement!.ariaLabel]).toEqual([undefined, "Later days"]);
});

test("while nothing is read of where people are no day gone by is offered", async () => {
  const page = await load();
  reaching(page, null);
  await show(page);
  await says("Theo");
  await vi.waitFor(() => onceDone(() => expect(box.querySelectorAll(".day").length).toBe(4)));
  expect([button("Earlier days"), button("Play this day"), box.querySelectorAll(".range").length]).toEqual([undefined, undefined, 0]);
});

/** The days as they are asked for, each answered by its own date once `go` is called for it. */
function byDate(page: Page) {
  const asked: { date: string; request: Request; go: () => void }[] = [];
  const back = answering(page, /\/presence\/(stays|trips|times-together)$/, (url, request) => new Promise((go) => {
    const date = url.searchParams.get("date")!, list = url.pathname.split("/").pop()!, noon = Date.parse(`${date}T04:00:00Z`);
    const items = list !== "stays" ? [] : [{ id: date, person: people.theo, place: { id: null, name: `Street ${date}.`, kind: null }, point: { latitude: 0, longitude: 0, accuracy_m: null }, since: new Date(noon).toISOString(), until: new Date(noon + 3_600_000).toISOString() }];
    asked.push({ date, request, go: () => go(new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items, complete: true, next_cursor: null, order: "" } }))) });
  }));
  return { asked, back };
}

test("a place reads who came there in the last days, and nobody's way", async () => {
  const page = await load(), date = page.moment.dateOf, { asked } = byDate(page);
  await show(page, { place: "place-flat" });
  await vi.waitFor(() => onceDone(() => expect(asked.length).toBe(6)));
  await act(async () => new Promise((r) => setTimeout(r, 100)));
  expect(asked.map((a) => [a.date, new URL(a.request.url).pathname.split("/").pop()]).sort()).toEqual([
    ...[-3, -2, -1].map((d) => [date(d), "stays"]), ...["stays", "times-together", "trips"].map((list) => [date(0), list]),
  ]);
});

test("quick steps through five days show the last of them alone, in whatever order they are answered", async () => {
  const page = await load(), days = [-1, -2, -3, -4, -5], date = page.moment.dateOf;
  await show(page, { who: people.theo.id });
  await says("Theo");
  const { asked } = byDate(page);
  for (const day of days) await act(async () => page.moment.showDay(day));
  expect(days.map((day) => asked.filter((a) => a.date === date(day)).map((a) => a.request.signal.aborted))).toEqual([...Array(4).fill([true, true, true]), [false, false, false]]);
  expect([words().includes("Still loading: This day"), words().includes("Street")]).toEqual([true, false]);
  for (const day of [-5, -1, -3, -2, -4]) {
    await act(async () => { for (const a of asked.filter((a) => a.date === date(day))) a.go(); });
    await says(`Street ${date(-5)}`);
    expect(new Set(words().match(/Street [\d-]+/g))).toEqual(new Set([`Street ${date(-5)}`]));
  }
});

test("today is read again once somebody is heard anew, a day gone by only when somebody begins or ends sharing", async () => {
  const page = await load();
  await show(page);
  await says("Theo");
  await act(async () => page.moment.showDay(-1));
  await says("At Harbour Lane");
  await settled();
  const { asked } = byDate(page);
  const read = async (many: number) => {
    await act(async () => new Promise((r) => setTimeout(r, 100)));
    await vi.waitFor(() => onceDone(() => expect(asked).toHaveLength(many)));
    return asked.splice(0).map((a) => (a.go(), a.date)).sort();
  };
  const [yesterday, today] = [-1, 0].map((d) => Array(3).fill(page.moment.dateOf(d)));
  await positions(() => {});
  expect(await read(0)).toEqual([]);
  await positions((now) => { now.items[0]!.position!.taken_at = new Date().toISOString(); });
  expect(await read(3)).toEqual(today);
  await settled();
  await positions((now) => { Object.assign(now.items.find((p) => p.person.id === people.mei.id)!, { sharing: "not_sharing", position: null, place: null, since: null }); });
  expect(await read(6)).toEqual([...yesterday!, ...today!]);
});

test("a day with nothing in it is told from one that cannot be read, and what has no name is not given one", async () => {
  const page = await load();
  const days: Record<string, object[]> = {}, list = (of: string) => answering(page, new RegExp(`/${of}$`), (url) => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: { items: url.searchParams.get("date") === page.moment.dateOf(0) ? [] : days[of] ?? [], complete: true, next_cursor: null, order: "" } })));
  for (const of of ["stays", "trips", "times-together"]) list(of);
  await show(page);
  await says("Theo");
  await act(async () => page.moment.showDay(-1));
  await says("There is nothing to show for this day.");
  expect(/can't be read|Not seen/.test(words())).toBe(false);
  const iso = (hour: number) => new Date(page.moment.startOf(-2) + hour * 3_600_000).toISOString(), point = { latitude: 0, longitude: 0, accuracy_m: null };
  days.stays = [{ id: "s", person: { id: people.theo.id, name: null }, place: null, point, since: iso(8), until: iso(9) }];
  days.trips = [{ id: "t", person: { id: people.theo.id, name: null }, from_place: null, to_place: { id: null, name: "Tide Street", kind: null }, since: iso(9), until: iso(10), kind: "unknown", line: [{ ...point, taken_at: iso(9) }, { ...point, taken_at: iso(10) }] }];
  await act(async () => page.moment.showDay(-2));
  await quiet(page, { who: people.theo.id });
  await says("Somewhere to Tide Street09:00 to 10:00");
  expect([words().includes("Somewhere08:00 to 09:00"), /driving|train|by |probably/i.test(words())]).toEqual([true, false]);
  const stop = (name: string) => ({ latitude: 0, longitude: 0, name: { en: name } });
  Object.assign(days.trips[0]!, { guesses: [{ kind: "rail", since: iso(9), until: iso(10), rides: [{ line: { en: "Harbour Line" }, colour: "#112233", stops: [stop("Quay"), stop("Hill")], path: [stop("Quay"), stop("Hill")] }] }] });
  await act(async () => void client.invalidateQueries());
  await says("09:00 to 10:00Probably on the Harbour Line, Quay to Hill");
  Object.assign(days.trips[0]!, { guesses: [{ kind: "rail", since: iso(9), until: iso(10), rides: [{ line: { en: "Harbour Line" }, colour: "#112233", stops: [{ ...stop("Quay"), name: { "zh-Hant": "碼頭" } }, stop("Hill")], path: [stop("Quay"), stop("Hill")] }] }] });
  await act(async () => void client.invalidateQueries());
  await vi.waitFor(() => onceDone(() => expect(words()).toMatch(/Probably on the Harbour Line(?!,)/)));
});

test("a day plays where no map can be drawn", async () => {
  const page = await load();
  await show(page);
  await says("Theo");
  await press(button("Play this day"));
  const from = page.moment.instant();
  await act(async () => new Promise((r) => setTimeout(r, 250)));
  expect(page.moment.instant()).toBeGreaterThan(from);
});
