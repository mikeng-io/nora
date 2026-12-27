import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { demo } from "../api/demo";
import { people } from "../api/sample/common";
import { routes } from "../api/sample/fetch";
import { mediaItem, mediaList } from "../api/sample/photos";
import { sampleState } from "../api/sample/state";
import { pickPlace, showEveryone } from "../circle/moment";
import { Panel } from "../circle/Panel";
import { t } from "../i18n";
import { askAgain, present } from "../shell/session";
import { byMonth, choosingOf, monthsBack, ratioOf, type Choosing, type Item } from "./data";
import PicturesPage from "./PicturesPage";
import { Strip } from "./Strip";
import { lasts } from "./Tile";

type List = ReturnType<typeof mediaList>;
/** How many come at once, and what becomes of an answer of the list before it is given. */
const some = vi.hoisted(() => ({ atOnce: 30, told: (list: unknown, _cursor: string | null | undefined): unknown => list }));
vi.mock("../api/sample/photos", async (real) => { const its = await real<typeof import("../api/sample/photos")>(); return { ...its, mediaItem: vi.fn(its.mediaItem), mediaList: vi.fn((asked: Parameters<typeof its.mediaList>[0]) => some.told(its.mediaList({ ...asked, limit: Math.min(asked.limit ?? 25, some.atOnce), ...(asked.unit === "unit-two" && { unit: "unit-sample", cursor: "3" }) }), asked.cursor)) }; });

let box: HTMLElement, root: Root, client: QueryClient, router: ReturnType<typeof createRouter>;
async function open(...addresses: string[]) {
  const top = createRootRoute({ staticData: { called: "Nora" } });
  const wall = createRoute({ getParentRoute: () => top, path: "/pictures", staticData: { called: "Nora" }, validateSearch: choosingOf, component: function Wall() { return <PicturesPage search={wall.useSearch() as Choosing} />; } });
  const strip = createRoute({ getParentRoute: () => top, path: "/ravi", staticData: { called: "Nora" }, component: () => <Strip person={people.ravi.id} /> });
  const all = createRoute({ getParentRoute: () => top, path: "/circle", staticData: { called: "Nora" }, component: () => <Strip /> });
  const map = createRoute({ getParentRoute: () => top, path: "/map", staticData: { called: "Nora" }, component: () => <Panel /> });
  router = createRouter({ routeTree: top.addChildren([wall, strip, all, map]), history: createMemoryHistory({ initialEntries: addresses }) }) as never;
  client = newCache();
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
  await read();
}
/** One read leads to the next, so all is there only once nothing was asked for a while. */
const read = async () => { for (let quiet = 0; quiet < 4;) { await act(async () => { await new Promise((r) => setTimeout(r)); }); quiet = client.isFetching() ? 0 : quiet + 1; } };
const all = (what: string) => [...box.querySelectorAll<HTMLElement>(what)];
const press = async (el: HTMLElement | null | undefined) => { await act(async () => el!.click()); await read(); };
const key = async (name: string, on: Element = box.querySelector("dialog")!) => { await act(async () => void on.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }))); await read(); };
const named = (name: string) => box.querySelector<HTMLElement>(`[aria-label="${name}"]`);
const at = () => router.history.location.href;
const whose = () => all(".picking .chip").map((b) => [b.textContent, b.getAttribute("aria-pressed")]);
async function look(words: string) {
  const field = box.querySelector<HTMLInputElement>(".picking input")!;
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new Event("input", { bubbles: true })); });
  await read();
}

/** The sample has no film to play, so a test that watches one is given it. */
const withFilm = async () => { const real = (await vi.importActual<typeof import("../api/sample/photos")>("../api/sample/photos")).mediaItem; vi.mocked(mediaItem).mockImplementation((id) => { const one = real(id); return { ...one, payload: { ...one.payload!, full: { key: `${id}/whole`, hash: "c", media_type: "video/mp4", size: 1, width: 640, height: 800 } } } as never; }); };

/** Whether the end of the wall is within reach. */
const seen = (near: boolean) => vi.stubGlobal("IntersectionObserver", class { constructor(readonly told: (all: { isIntersecting: boolean }[]) => void) {} observe() { this.told([{ isIntersecting: near }]); } disconnect() {} });
const link = (name: string) => all(".shot a").find((a) => a.getAttribute("aria-label")!.includes(name));
/** The second unit of somebody who is in two. */
const alsoIn = async (unit: string) => {
  const held = client.getQueryData<{ payload: { items: { unit: string }[] } }>(["rooms"])!;
  await act(async () => { client.setQueryData(["rooms"], { ...held, payload: { ...held.payload, items: [...held.payload.items, { ...held.payload.items[0]!, id: "room-two", name: "The other room", unit }] } }); void client.resetQueries({ queryKey: ["pictures"] }); });
  await read();
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  seen(false);
  vi.stubGlobal("scrollTo", () => {});
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close() {} });
  sampleState.recognition = { state: "on", since: null };
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.answers.set("now"); demo.copies.set(true); });
  some.atOnce = 30;
  some.told = (list) => list;
  vi.mocked(mediaList).mockClear();
  vi.mocked(mediaItem).mockReset();
  vi.mocked(mediaItem).mockImplementation((await vi.importActual<typeof import("../api/sample/photos")>("../api/sample/photos")).mediaItem);
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("the pictures hang by month, newest first, each in its own shape and with the names of those in it", async () => {
  await open("/pictures");
  expect(all(".month h2").map((h) => h.textContent)).toEqual(["December 2026", "November 2026", "October 2026", "September 2026", "August 2026"]);
  const first = all(".shot").slice(0, 3);
  expect(first.map((s) => [s.style.getPropertyValue("--r"), s.querySelector(".those")?.textContent])).toEqual([["0.8", undefined], ["0.8", "Theo, Mei, and Ravi"], [String(800 / 600), "Mei"]]);
  expect(first[1]!.querySelector("a")!.getAttribute("aria-label")).toBe("Picture, Theo on Instagram, 18 December, with Theo, Mei, and Ravi");
  expect(all(".film")[0]!.textContent).toBe("0:04");
});

test("without small copies a picture lies face down with what is known of it, and nothing is loaded for it", async () => {
  demo.copies.set(false);
  await open("/pictures");
  const backs = all(".shot[data-back]");
  expect([backs.length, all(".wall img").length]).toEqual([all(".shot").length, 0]);
  expect(backs[1]!.textContent).toContain("Theo");
  expect(new Set(backs.map((b) => b.style.getPropertyValue("--r")))).toEqual(new Set(["0.8"]));
  // Whoever posted it can no longer be named.
  expect(backs.map((b) => b.querySelector("a")!.getAttribute("aria-label"))).toContain("Picture, On Instagram, 21 September");
});

test("one person, one month and words narrow the wall; the address holds no words, and everybody stays to be picked", async () => {
  await open("/pictures");
  const everybody = whose();
  expect(everybody).toEqual([["Theo", "false"], ["Mei", "false"], ["Ravi", "false"], ["You", "false"]]);
  await press(all(".picking .chip")[1]);
  expect([at(), whose()]).toEqual([`/pictures?person=${people.mei.id}`, everybody.map(([n]) => [n, String(n === "Mei")])]);
  expect(all(".shot").every((s) => s.querySelector("a")!.getAttribute("aria-label")!.includes("Mei"))).toBe(true);
  const month = box.querySelector<HTMLSelectElement>("select")!;
  await act(async () => { month.value = "2026-10"; month.dispatchEvent(new Event("change", { bubbles: true })); });
  await read();
  expect([at(), all(".month h2").map((h) => h.textContent)]).toEqual([`/pictures?person=${people.mei.id}&month=2026-10`, ["October 2026"]]);
  await look("umbrella");
  expect([at(), all(".shot").length]).toEqual([`/pictures?person=${people.mei.id}&month=2026-10`, 1]);
  await look("umbrella zebra");
  expect([all(".shot").length, box.querySelector(".nothing")!.textContent]).toEqual([0, "Nothing matches."]);
  await look("");
  await press(all(".picking .chip")[1]);
  expect([at(), whose()]).toEqual(["/pictures?month=2026-10", everybody]);
});

test("more of them come after the first, and a month that goes on stays one month", async () => {
  some.atOnce = 6;
  await open("/pictures");
  expect(all(".shot").length).toBe(6);
  await press(all("button").find((b) => b.textContent === "Show more"));
  expect([all(".shot").length, all(".month h2").map((h) => h.textContent)]).toEqual([12, ["December 2026", "November 2026"]]);
  expect(new Set(all(".shot a").map((a) => a.getAttribute("href"))).size).toBe(12);
});

test("one opens over the wall with what is known of it, the arrows go on to the next, and it closes to where it was opened", async () => {
  await open("/circle", "/pictures");
  await press(all(".shot a")[1]);
  expect(at()).toBe("/pictures?open=photo-1-0");
  expect(all(".known .says, .known section p").map((p) => p.textContent)).toEqual(["The Peak on Sunday. Nobody complained once. Almost.", "Three people in front of rows of blue hills, with a low orange sun."]);
  expect(all(".known .chip").map((a) => [a.textContent, a.getAttribute("href")])).toEqual([["Theo", people.theo.id], ["Mei", people.mei.id], ["Ravi", people.ravi.id]].map(([n, id]) => [n, `/pictures?person=${id}`]));
  const dialog = box.querySelector("dialog");
  expect(document.activeElement).toBe(named("Close the picture"));
  const told = () => dialog!.querySelector("[role=status]")!.textContent;
  expect(told()).toBe("Picture, Theo on Instagram, 18 December, with Theo, Mei, and Ravi");
  await key("ArrowRight");
  expect([at(), told()]).toEqual(["/pictures?open=photo-1-1", "Picture, Theo on Instagram, 18 December, with Mei"]);
  await key("ArrowLeft");
  await key("ArrowLeft");
  // The first has none before it.
  await key("ArrowLeft");
  expect([at(), named("Newer picture")!.getAttribute("aria-disabled")]).toEqual(["/pictures?open=photo-0-0", "true"]);
  // It is one box all the while, so whoever presses a button in it can press it again.
  expect(box.querySelector("dialog")).toBe(dialog);
  await act(async () => void dialog!.dispatchEvent(new Event("cancel", { cancelable: true })));
  await read();
  expect([at(), all("dialog").length]).toEqual(["/pictures", 0]);
  // Looking at pictures leaves nothing to go back through.
  await act(async () => router.history.back());
  await read();
  expect(at()).toBe("/circle");
});

test("an address that was opened by itself closes to the wall, and one that is not there says so", async () => {
  await open("/pictures?open=photo-99-0&month=2026-10");
  expect([box.querySelector(".known .nothing")!.textContent, all("figure[data-none]").length]).toEqual([expect.stringContaining("This picture is not there for you."), 1]);
  await press(named("Close the picture"));
  expect([at(), all("dialog").length]).toEqual(["/pictures?month=2026-10", 0]);
});

test("the arrows belong to a film while it is being watched", async () => {
  await withFilm();
  await open("/pictures?open=photo-2-0");
  const film = box.querySelector("video")!;
  await key("ArrowRight", film);
  expect(at()).toBe("/pictures?open=photo-2-0");
  await key("ArrowRight");
  expect(at()).toBe("/pictures?open=photo-3-0");
});

test("the end of what was read reads on, so that the next is there", async () => {
  some.atOnce = 6;
  await open("/pictures?open=photo-0-0");
  for (const _ of [1, 2, 3]) await key("ArrowRight");
  expect(all(".shot").length).toBe(12);
});

test("a strip holds the newest four of everybody or of one, and nothing where there are none", async () => {
  await open("/circle");
  const hrefs = () => all(".strip a").map((a) => a.getAttribute("href"));
  expect(hrefs()).toEqual(["0-0", "1-0", "1-1", "1-2"].map((n) => `/pictures?open=photo-${n}`));
  // Of two units it is the newest four of both, and each opens on the wall of its own.
  some.atOnce = 3;
  await alsoIn("unit-two");
  expect(hrefs()).toEqual([["sample", "0-0"], ["sample", "1-0"], ["sample", "1-1"], ["two", "1-2"]].map(([u, n]) => `/pictures?unit=unit-${u}&open=photo-${n}`));
  some.atOnce = 30;
  await act(async () => root.unmount());
  await open("/ravi");
  const his = all(".strip a").map((a) => a.getAttribute("aria-label")!);
  expect([his.length, his.every((n) => /Ravi$/.test(n) || /Ravi/.test(n.split("with")[1] ?? ""))]).toEqual([4, true]);
  expect(all(".blk > a").map((a) => a.getAttribute("href"))).toEqual([`/pictures?person=${people.ravi.id}`]);
  await act(async () => root.unmount());
  demo.answers.set("nothing");
  await open("/circle");
  expect(box.textContent).toBe("");
});

test("an address holds only what the page knows, a month is the viewer's own, and a length is never no time at all", () => {
  expect(choosingOf({ unit: "u", person: 3, month: "2026-13", open: "x", words: "secret" })).toEqual({ unit: "u", open: "x" });
  expect(choosingOf({ month: "2026-02" })).toEqual({ month: "2026-02" });
  expect(monthsBack(13).at(0)! > monthsBack(13).at(-1)!).toBe(true);
  const on = (y: number, m: number, d: number, id = "a") => ({ id, shared_at: new Date(y, m - 1, d, 0, 5).toISOString() }) as Item;
  expect(byMonth([on(2026, 2, 1, "a"), on(2026, 1, 31, "b"), on(2026, 1, 1, "c")]).map(([m, i]) => [m, i.map((x) => x.id)])).toEqual([["2026-02", ["a"]], ["2026-01", ["b", "c"]]]);
  expect([[4000, 100], [100, 4000], [640, 640], [null, 10]].map(([width, height]) => ratioOf({ width: width!, height: height! }))).toEqual([2.2, 0.6, 1, 0.8]);
  expect([0.2, 59.6, 61, 600].map(lasts)).toEqual(["0:01", "1:00", "1:01", "10:00"]);
});

test("more come by themselves at the end, and one page that cannot be read is not asked for again until somebody asks", async () => {
  some.atOnce = 6;
  seen(true);
  some.told = (list, cursor) => (cursor ? { outcome: "unavailable", when: "w", payload: null } : list);
  await open("/pictures");
  const asked = () => vi.mocked(mediaList).mock.calls.length, then = asked();
  for (let i = 0; i < 5; i++) await read();
  expect([asked(), all(".shot").length, box.querySelector(".note.bad")?.textContent]).toEqual([then, 6, expect.stringContaining("Pictures can't be read right now.")]);
  expect(then).toBeLessThan(8);
  some.told = (list) => list;
  await press(box.querySelector<HTMLElement>(".note.bad button"));
  expect([all(".shot").length, all(".note.bad").length]).toEqual([24, 0]);
});

test("what was found for other words is no answer to these, and one letter is a word", async () => {
  await open("/pictures");
  await look("zebra");
  expect(all(".nothing").length).toBe(1);
  demo.answers.set("late");
  const field = box.querySelector<HTMLInputElement>(".picking input")!, type = (words: string) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new Event("input", { bubbles: true })); });
  await type("umbrella");
  expect([all(".nothing").length, all(".shot").length, all(".tacked").length]).toEqual([0, 0, 1]);
  await type("");
  // What was found stays while somebody types on, as what it is, and for nobody else.
  const wall = () => [all(".shot").length > 0, all(".hangs[aria-busy=true]").length, all(".tacked").length];
  expect(wall()).toEqual([true, 0, 0]);
  await type("umbrellas");
  expect([wall(), all("[role=status].sr").map((s) => s.textContent)]).toEqual([[true, 1, 0], ["Still loading: Pictures"]]);
  await act(async () => all(".picking .chip")[1]!.click());
  expect(wall()).toEqual([false, 0, 1]);
  await act(async () => all(".picking .chip")[1]!.click());
  await type("");
  demo.answers.set("now");
  await look("5");
  expect(vi.mocked(mediaList).mock.calls.map(([asked]) => asked.words)).toContain("5");
});

test("a search that has found nothing yet and may go on is not one that found nothing", async () => {
  some.atOnce = 6;
  some.told = (list, cursor) => (cursor ? list : { ...(list as List), payload: { ...(list as List).payload!, items: [], next_cursor: "0" } });
  await open("/pictures");
  await look("umbrella");
  expect([all(".nothing").length, all(".tacked").length]).toEqual([0, 1]);
  await press(all("button").find((b) => b.textContent === "Show more"));
  expect([all(".tacked").length, link("23 October") !== undefined]).toEqual([0, true]);
  expect(vi.mocked(mediaList).mock.lastCall![0]).toMatchObject({ words: "umbrella", cursor: "0" });
});

test("somebody who was picked can always be put back, and whoever is no longer named is not offered", async () => {
  await open(`/pictures?person=${people.mei.id}&month=2025-01`);
  expect([whose().find(([n]) => n === "Mei"), all(".shot").length]).toEqual([["Mei", "true"], 0]);
  await act(async () => root.unmount());
  await open("/pictures?person=person-gone");
  await press(all(".picking .chip").find((c) => c.textContent === "One person"));
  expect([at(), whose().map(([n]) => n)]).toEqual(["/pictures", ["Theo", "Mei", "Ravi", "You"]]);
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, items: (list as List).payload!.items.map((i) => ({ ...i, people: i.people.filter((p) => p.id !== people.theo.id) })) } });
  await act(async () => void client.invalidateQueries({ queryKey: ["pictures"] }));
  await read();
  expect(whose().map(([n]) => n)).toEqual(["Mei", "Ravi", "You"]);
});

test("one that is no longer there is not shown from what the wall had of it", async () => {
  await open("/pictures");
  vi.mocked(mediaItem).mockReturnValue({ outcome: "nothing_found", when: "w", payload: null } as never);
  await press(all(".shot a")[1]);
  expect([all(".look .shown").length, box.querySelector("dialog")!.getAttribute("aria-label"), box.querySelector(".known")!.textContent]).toEqual([0, "Picture", expect.stringContaining("This picture is not there for you.")]);
  expect(box.querySelector("dialog")!.textContent).not.toContain("Theo");
  vi.mocked(mediaItem).mockReset();
  vi.mocked(mediaItem).mockImplementation((await vi.importActual<typeof import("../api/sample/photos")>("../api/sample/photos")).mediaItem);
});

test("the small copy or the back stands in until all of a picture has come, and stays where a browser is not sent it", async () => {
  await open("/pictures?open=photo-1-0");
  const [small, whole] = all(".look .shown img");
  expect([small!.getAttribute("alt"), whole!.dataset.whole]).toEqual(["Three people in front of rows of blue hills, with a low orange sun.", ""]);
  await act(async () => void whole!.dispatchEvent(new Event("load")));
  expect([small!.getAttribute("alt"), whole!.dataset.whole]).toEqual(["", "there"]);
  await act(async () => root.unmount());
  demo.copies.set(false);
  const real = (await vi.importActual<typeof import("../api/sample/photos")>("../api/sample/photos")).mediaItem;
  vi.mocked(mediaItem).mockImplementation((id) => { const one = real(id); return { ...one, payload: { ...one.payload!, full: null } } as never; });
  await open("/pictures?open=photo-1-0");
  expect([all(".look .shown[data-back] .back-of").length, all(".look img").length, box.querySelector(".known")!.textContent]).toEqual([1, 0, expect.stringContaining("The original can't be shown here.")]);
  // One that may say where it was taken says that this is why.
  await act(async () => root.unmount());
  vi.mocked(mediaItem).mockImplementation((id) => { const one = real(id); return { ...one, payload: { ...one.payload!, full: null, withheld: "may_tell_where" } } as never; });
  await open("/pictures?open=photo-1-0");
  expect(box.querySelector(".known")!.textContent).toContain("because it may say where it was taken");
  vi.mocked(mediaItem).mockImplementation(real);
});

test("a name on an opened picture leads to all of theirs, without the words that were looked for", async () => {
  await open("/pictures");
  await look("umbrella");
  await press(all(".shot a")[0]);
  await press(all(".known .chip").find((c) => c.textContent === "Mei"));
  expect([at(), box.querySelector<HTMLInputElement>(".picking input")!.value, all(".shot").length > 1]).toEqual([`/pictures?person=${people.mei.id}`, "", true]);
});

test("a strip puts the later of two pictures of one second first, however each time is written", async () => {
  const at: Record<string, string> = { "photo-0-0": "2030-01-01T00:00:41Z", "photo-1-0": "2030-01-01T00:00:41.500000Z" };
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, items: (list as List).payload!.items.map((i) => ({ ...i, shared_at: at[i.id] ?? i.shared_at })) } });
  await open("/circle");
  expect(all(".strip a").slice(0, 2).map((a) => a.getAttribute("href"))).toEqual(["1-0", "0-0"].map((n) => `/pictures?open=photo-${n}`));
});

test("whoever comes back to a strip goes on from the picture they opened", async () => {
  await open("/circle");
  const second = () => all(".strip a")[1]!;
  await press(second());
  expect(at()).toBe("/pictures?open=photo-1-0");
  await press(named("Close the picture"));
  expect([at(), document.activeElement === second()]).toEqual(["/circle", true]);
  // Somebody who comes there another way is not moved.
  await press(second());
  await act(async () => void (await router.navigate({ to: "/circle" as never })));
  await read();
  expect(document.activeElement).toBe(document.body);
});

test("beside the map what somebody comes back to is left where it is, and another subject begins at its top", async () => {
  const top = vi.fn();
  Object.assign(HTMLElement.prototype, { scrollTo: top });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  await open("/map");
  expect([all(".strip a").length, top.mock.calls.length]).toEqual([4, 0]);
  await act(async () => pickPlace("place-flat"));
  expect(top).toHaveBeenCalledWith({ top: 0 });
  await act(async () => showEveryone());
});

test("one that hangs further on is read up to, and no further than its own time", async () => {
  some.atOnce = 3;
  await open("/pictures?open=photo-9-0");
  expect([named("Newer picture"), named("Older picture")].map((b) => b!.getAttribute("aria-disabled"))).toEqual(["false", "false"]);
  await act(async () => root.unmount());
  // Nobody is in this one, so it is not on the wall of one person.
  await open(`/pictures?person=${people.mei.id}&open=photo-2-0`);
  expect(all(".shot").length).toBeLessThan(5);
});

test("keys that belong to the browser are left to it, and a finger drawn across goes on", async () => {
  await open("/pictures?open=photo-1-0");
  const dialog = box.querySelector("dialog")!;
  for (const held of ["metaKey", "altKey", "ctrlKey", "shiftKey"]) await act(async () => void dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, [held]: true })));
  expect(at()).toBe("/pictures?open=photo-1-0");
  const drawn = async (by: number, fingers = 1) => {
    const touch = (type: string, x: number) => Object.assign(new Event(type, { bubbles: true }), { touches: Array(fingers).fill({ clientX: x, clientY: 200 }), changedTouches: [{ clientX: x, clientY: 200 }] });
    await act(async () => { dialog.dispatchEvent(touch("touchstart", 200)); dialog.dispatchEvent(touch("touchend", 200 + by)); });
    await read();
    return at();
  };
  expect([await drawn(-120), await drawn(120), await drawn(-120, 2)]).toEqual(["1-1", "1-0", "1-0"].map((n) => `/pictures?open=photo-${n}`));
});

test("nothing is said of a source this page does not know", async () => {
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, items: (list as List).payload!.items.map((i) => ({ ...i, source: { kind: "elsewhere" } })) } });
  await open("/pictures");
  expect(all(".shot a")[1]!.getAttribute("aria-label")).toBe("Picture, 18 December, with Theo, Mei, and Ravi");
});

test("a picture sent in a chat says which one, and one sent to Nora that it was theirs", async () => {
  const sources = [{ kind: "room", room: { id: "room:a", name: "Weekend hikes" } }, { kind: "room", room: { id: "room:b", name: null } }, { kind: "direct" }];
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, items: (list as List).payload!.items.slice(0, 3).map((i, n) => ({ ...i, people: [], small: null, source: sources[n] })) } });
  await open("/pictures");
  const said = all(".shot a").map((a) => a.getAttribute("aria-label")!);
  expect(["Sent in Weekend hikes", "Sent in a chat", "Sent to Nora by you"].map((from, n) => said[n]!.includes(from))).toEqual([true, true, true]);
  expect(all(".shot .from")[0]!.textContent).toBe("Sent in Weekend hikes");
});

test("an opened picture is over a page that stands still, and a film has its small copy until it plays", async () => {
  await withFilm();
  const over = vi.spyOn(HTMLDialogElement.prototype, "showModal");
  await open("/pictures?open=photo-2-0");
  expect([over.mock.calls.length, document.documentElement.style.overflow, box.querySelector("video")!.poster.startsWith("data:image")]).toEqual([1, "hidden", true]);
  await press(named("Close the picture"));
  expect(document.documentElement.style.overflow).toBe("");
});

test("each unit has a wall of its own, on which nothing of the other is still asked for", async () => {
  await open("/pictures");
  await alsoIn("unit-two");
  const units = () => all(".groups a").map((a) => [a.getAttribute("href"), a.getAttribute("aria-current") && "page"]);
  expect(units()).toEqual([["/pictures?unit=unit-sample", "page"], ["/pictures?unit=unit-two", null]]);
  await look("umbrella");
  await press(all(".groups a")[1]);
  expect([units()[1]![1], box.querySelector<HTMLInputElement>(".picking input")!.value, all(".shot a")[0]!.getAttribute("href")]).toEqual(["page", "", "/pictures?unit=unit-two&open=photo-1-2"]);
});

test("what an input method is still putting together is not looked for until it is a word", async () => {
  await open("/pictures");
  const field = box.querySelector<HTMLInputElement>(".picking input")!, asked = () => vi.mocked(mediaList).mock.calls.flatMap(([a]) => a.words ?? []);
  const put = (words: string, isComposing: boolean) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new InputEvent("input", { bubbles: true, isComposing })); });
  await put("maau", true);
  await read();
  expect([field.value, asked()]).toEqual(["maau", []]);
  await put("\u8c93", true);
  await act(async () => void field.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true })));
  await read();
  expect(asked()).toEqual(["\u8c93"]);
});

test("a month from long ago can be picked once one of its pictures was read", async () => {
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, items: (list as List).payload!.items.map((i, n, { length }) => (n === length - 1 ? { ...i, shared_at: "2019-06-15T08:00:00Z" } : i)) } });
  await open("/pictures");
  expect([...box.querySelector("select")!.options].at(-1)!.value).toBe("2019-06");
});

test("while names cannot be read the pictures stay, and that nobody or nothing is there is not said", async () => {
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, complete: false, items: (list as List).payload!.items.map((i) => ({ ...i, people: [] })) } });
  await open("/pictures");
  const partly = "Not every name can be read right now, so some may be missing.";
  expect([all(".shot").length, box.textContent!.split(partly).length - 1]).toEqual([24, 1]);
  await act(async () => root.unmount());
  some.told = (list) => ({ ...(list as List), payload: { ...(list as List).payload!, complete: false, items: [], next_cursor: null } });
  await open(`/pictures?person=${people.mei.id}`);
  expect([all(".nothing").length, box.textContent!.includes(partly)]).toEqual([0, true]);
});

test("more words than Nora looks for are cut to the first twelve and that is said; a refused search is no fault to try again", async () => {
  await open("/pictures");
  const twelve = Array.from({ length: 12 }, () => "food").join(" "), says = (key: "pictures.firstWords" | "pictures.refused") => box.textContent!.includes(t(key, { n: 12 }));
  await look(twelve);
  const found = all(".shot").length;
  expect([found > 0, says("pictures.firstWords")]).toEqual([true, false]);
  await look(`${twelve} nowhere`);
  expect([all(".shot").length, says("pictures.firstWords"), all(".note.bad").length]).toEqual([found, true, 0]);
  const old = routes.find(([m, p]) => m === "POST" && p.test("/v1/files/queries"))!;
  // The sample refuses what the route refuses.
  const ask = (words: string) => old[2](["/v1/files/queries"] as never, new Request("http://nora/v1/files/queries", { method: "POST", body: JSON.stringify({ collection: "media", unit: "unit-sample", words }) }), new URL("http://nora/v1/files/queries"));
  expect([(await ask(twelve)).status, (await ask(`${twelve} more`)).status]).toEqual([200, 400]);
  routes.unshift(["POST", old[1], async () => new Response("{}", { status: 400 })]);
  await look("lantern");
  routes.shift();
  expect([says("pictures.refused"), all(".note.bad").length, box.textContent!.includes(t("lost.again"))]).toEqual([true, 0, false]);
});
