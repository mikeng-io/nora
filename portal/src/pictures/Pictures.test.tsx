import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { demo } from "../api/demo";
import { people } from "../api/sample/common";
import { mediaList } from "../api/sample/photos";
import { askAgain, present } from "../shell/session";
import { byMonth, choosingOf, monthsBack, ratioOf, type Choosing, type Item } from "./data";
import PicturesPage from "./PicturesPage";
import { Strip } from "./Strip";
import { lasts } from "./Tile";

const some = vi.hoisted(() => ({ atOnce: 30 }));
vi.mock("../api/sample/photos", async (real) => { const its = await real<typeof import("../api/sample/photos")>(); return { ...its, mediaList: vi.fn((asked: Parameters<typeof its.mediaList>[0]) => its.mediaList({ ...asked, limit: Math.min(asked.limit ?? 25, some.atOnce), ...(asked.unit === "unit-two" && { unit: "unit-sample", cursor: "3" }) })) }; });

let box: HTMLElement, root: Root, client: QueryClient, router: ReturnType<typeof createRouter>;
async function open(...addresses: string[]) {
  const top = createRootRoute({ staticData: { called: "Nora" } });
  const wall = createRoute({ getParentRoute: () => top, path: "/pictures", staticData: { called: "Nora" }, validateSearch: choosingOf, component: function Wall() { return <PicturesPage search={wall.useSearch() as Choosing} />; } });
  const strip = createRoute({ getParentRoute: () => top, path: "/ravi", staticData: { called: "Nora" }, component: () => <Strip person={people.ravi.id} /> });
  const all = createRoute({ getParentRoute: () => top, path: "/circle", staticData: { called: "Nora" }, component: () => <Strip /> });
  router = createRouter({ routeTree: top.addChildren([wall, strip, all]), history: createMemoryHistory({ initialEntries: addresses }) }) as never;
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

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("scrollTo", () => {});
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close() {} });
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.answers.set("now"); demo.copies.set(true); });
  some.atOnce = 30;
  vi.mocked(mediaList).mockClear();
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
  await key("ArrowRight");
  expect(at()).toBe("/pictures?open=photo-1-1");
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
  expect([box.querySelector("dialog .nothing, dialog .nocopy, dialog [role=status]")?.textContent ?? box.querySelector(".known")!.textContent]).toEqual([expect.stringContaining("This picture is not there for you.")]);
  await press(named("Close the picture"));
  expect([at(), all("dialog").length]).toEqual(["/pictures?month=2026-10", 0]);
});

test("the arrows belong to a film while it is being watched", async () => {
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
  const held = client.getQueryData<{ payload: { items: { unit: string }[] } }>(["rooms"])!;
  some.atOnce = 3;
  await act(async () => { client.setQueryData(["rooms"], { ...held, payload: { ...held.payload, items: [...held.payload.items, { ...held.payload.items[0]!, id: "room-two", unit: "unit-two" }] } }); void client.resetQueries({ queryKey: ["pictures"] }); });
  await read();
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
