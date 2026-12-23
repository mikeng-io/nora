import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { demo } from "../api/demo";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { setLanguage, t } from "../i18n";
import { askAgain, present } from "../shell/session";
import { useTab } from "../shell/tab";
import { readingOf, type Reading } from "./address";
// Fetched when it is first wanted, which a test should not wait for.
import "./Deck";
import DocumentPage from "./DocumentPage";

let box: HTMLElement, root: Root;
/** The page at its address, over the sample's own answers. */
async function open(address: string) {
  const called = "nav.documents", top = createRootRoute({ staticData: { called: "lost.title" }, component: function All() { useTab(); return <Outlet />; } });
  const list = createRoute({ getParentRoute: () => top, path: "/documents", staticData: { called }, component: () => "the list" });
  const page = createRoute({ getParentRoute: () => top, path: "/documents/$id", staticData: { called }, validateSearch: readingOf, component: () => { const { id } = page.useParams() as { id: string }; return <DocumentPage key={id} id={id} {...page.useSearch() as Reading} />; } });
  const router = createRouter({ routeTree: top.addChildren([list, page]), history: createMemoryHistory({ initialEntries: ["/documents", address] }) });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  let moves = 0;
  router.subscribe("onBeforeNavigate", () => { moves++; });
  return { client, at: () => router.state.location.href, moves: () => moves, go: (to: string) => act(async () => { router.history.push(to); }) };
}
const shows = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 2_000 });
const named = (name: string, tag = "button, a") => [...box.querySelectorAll<HTMLElement>(tag)].find((e) => (e.getAttribute("aria-label") ?? e.textContent) === name)!;
const press = (el: HTMLElement) => act(async () => { el.focus(); el.click(); });
const key = (name: string) => act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true })));
const title = () => box.querySelector(".docsheet h1")?.textContent;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  // Nobody comes near anything here.
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("scrollTo", () => {});
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close(this: HTMLElement) { this.removeAttribute("open"); } });
  localStorage.clear();
  // Nothing is read or kept until it is sure who is here.
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.offline.set(false); setLanguage("en"); });
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("the tab is called by the document that is read, and by the place of any other page", async () => {
  const { go } = await open("/documents/doc-hill");
  await shows(() => expect(document.title).toBe("The Peak on Sunday · Nora"));
  await go("/documents");
  expect([box.textContent, document.title]).toEqual(["the list", "Documents · Nora"]);
  await act(async () => setLanguage("zh-Hant-HK"));
  expect(document.title).toBe("文件 · Nora");
  await act(async () => setLanguage("en"));
  // It has been read before, so it is there at once.
  await go("/documents/doc-hill");
  await shows(() => expect(document.title).toBe("The Peak on Sunday · Nora"));
  // Nothing of it stays for one that is not there.
  await go("/documents/none");
  await shows(() => expect(title()).toBeUndefined());
  expect(document.title).toBe("Documents · Nora");
});

test("the tab keeps a document's name for as long as that document shows, and no longer", async () => {
  const { client, go } = await open("/documents/doc-hill"), item = merged.documentItem("doc-hill")!;
  await shows(() => expect(document.title).toBe("The Peak on Sunday · Nora"));
  await act(async () => setLanguage("zh-Hant-HK"));
  expect(document.title).toBe("The Peak on Sunday · Nora");
  await act(async () => setLanguage("en"));
  const answers = vi.spyOn(merged, "documentItem").mockReturnValue(null);
  await act(async () => void client.invalidateQueries());
  await shows(() => expect(box.textContent).toContain("This document is not there for you."));
  expect(document.title).toBe("Documents · Nora");
  answers.mockReturnValue(item);
  await act(async () => void client.invalidateQueries());
  await shows(() => expect(document.title).toBe("The Peak on Sunday · Nora"));
  await go("/documents/doc-hill?version=9");
  await shows(() => expect(box.textContent).toContain("This version is not there for you."));
  expect(document.title).toBe("Documents · Nora");
});

test("an older version says that it is one, and leads to the one that holds now", async () => {
  const { at } = await open("/documents/doc-hill?version=1");
  await shows(() => expect(box.querySelector(".note.old")?.textContent).toContain("version 1"));
  expect(box.querySelector(".docsheet")!.textContent).not.toContain("Who and what");
  await press(named("Go to the current one"));
  await shows(() => expect(box.querySelector(".docsheet")?.textContent).toContain("Who and what"));
  expect([at(), box.querySelector(".note.old")]).toEqual(["/documents/doc-hill", null]);
});

test("what is not there, cannot be read or is refused is said, each in its own words", async () => {
  await open("/documents/doc-none");
  await shows(() => expect(box.textContent).toContain("This document is not there for you."));
  await act(async () => root.unmount());
  await open("/documents/doc-hill?version=9");
  await shows(() => expect(box.textContent).toContain("This version is not there for you."));
  expect(named("Go to the current one")).toBeDefined();
  await act(async () => root.unmount());
  demo.offline.set(true);
  await open("/documents/doc-hill");
  await shows(() => expect(box.querySelector(".note.bad span")?.textContent).toBe(t("read.cantRead", { what: t("read.document") })));
  await act(async () => { root.unmount(); demo.offline.set(false); });
  const item = merged.documentItem("doc-hill")!;
  vi.spyOn(merged, "documentItem").mockReturnValue({ ...item, payload: { ...item.payload!, spec: { version: 1, root: { type: "Script" } } } } as never);
  await open("/documents/doc-hill");
  await shows(() => expect(box.querySelector(".docsheet [role=alert]")).not.toBeNull());
  expect([named("Slides"), named("Print")]).toEqual([undefined, undefined]);
});

test("a tick stays on this device, with its own document only", async () => {
  await open("/documents/doc-hill");
  const ticks = () => [...box.querySelectorAll<HTMLInputElement>(".docsheet input[type=checkbox]")].map((i) => i.checked);
  await shows(() => expect(ticks()).toEqual([false, false, false]));
  await press(box.querySelectorAll<HTMLElement>(".docsheet input")[1]!);
  await act(async () => root.unmount());
  await open("/documents/doc-hill");
  await shows(() => expect(ticks()).toEqual([false, true, false]));
  await act(async () => root.unmount());
  vi.spyOn(merged, "documentItem").mockReturnValue({ ...merged.documentItem("doc-hill")! });
  await open("/documents/doc-other");
  await shows(() => expect(ticks()).toEqual([false, false, false]));
});

test("paper gets what nobody came near and what is closed, and the page is as it was afterwards", async () => {
  await open("/documents/doc-hill");
  await shows(() => expect(title()).toBe("The Peak on Sunday"));
  const sheet = () => [...box.querySelectorAll<HTMLDetailsElement>(".docsheet details")].map((d) => d.open);
  const held = () => [...box.querySelectorAll(".docsheet .bk-near")].filter((n) => !n.childElementCount).length;
  await act(async () => box.querySelector(".docsheet details")!.setAttribute("open", ""));
  const was = sheet();
  expect([was.filter(Boolean).length, held()]).toEqual([1, box.querySelectorAll(".docsheet .bk-near").length]);
  await act(async () => void dispatchEvent(new Event("beforeprint")));
  expect([sheet().every(Boolean), held(), box.querySelector(".docsheet")!.hasAttribute("data-paper")]).toEqual([true, 0, true]);
  expect(box.querySelector(".docsheet a[href^=https]")!.getAttribute("data-print-href")).toContain("https://");
  await act(async () => void dispatchEvent(new Event("afterprint")));
  expect([sheet(), box.querySelector(".docsheet")!.hasAttribute("data-paper")]).toEqual([was, false]);
});

test("the button says that the page is made ready for paper, and once somebody leaves nothing is printed", async () => {
  const printed = vi.fn();
  vi.stubGlobal("print", printed);
  await open("/documents/doc-hill");
  await shows(() => expect(named("Print")).toBeDefined());
  await press(named("Print"));
  expect([!!named("Getting it ready…"), named("Print"), box.querySelector(".tools [role=status]")!.textContent]).toEqual([true, undefined, "Getting it ready…"]);
  await press(named("Documents"));
  await shows(() => expect(box.textContent).toBe("the list"));
  await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
  expect(printed).not.toHaveBeenCalled();
});

test.each([
  ["another version", () => box.querySelector<HTMLElement>("a[href*='version=1']")!, () => box.querySelector(".note.old")],
  ["the slides", () => named("Slides"), () => box.querySelector(".slides, .slide")],
])("whoever goes on to %s while the page is made ready has neither printed", async (_, way, there) => {
  const printed = vi.fn();
  vi.stubGlobal("print", printed);
  await open("/documents/doc-hill");
  await shows(() => expect([!!named("Print"), !!way()]).toEqual([true, true]));
  await press(named("Print"));
  await press(way());
  await shows(() => expect(there()).not.toBeNull());
  await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
  expect(printed).not.toHaveBeenCalled();
});

test("slides are walked by the keyboard, are where the address says, and give the page back", async () => {
  const { at } = await open("/documents/doc-hill");
  await shows(() => expect(named("Slides")).toBeDefined());
  await press(named("Slides"));
  await shows(() => expect(box.querySelector("dialog.slides h1")?.textContent).toBe("The Peak on Sunday"));
  await key("ArrowRight");
  await key("ArrowRight");
  await shows(() => expect(box.querySelector("dialog.slides h2")?.textContent).toBe("Who and what"));
  expect([at(), document.activeElement!.closest("dialog")]).toEqual(["/documents/doc-hill?slide=3", box.querySelector("dialog.slides")]);
  await act(async () => void box.querySelector("dialog.slides")!.dispatchEvent(new Event("cancel", { cancelable: true })));
  await shows(() => expect(box.querySelector("dialog.slides")).toBeNull());
  expect([at(), document.activeElement]).toEqual(["/documents/doc-hill", named("Slides")]);
});

test("a finger that taps in the slides opens nothing anew, and one that moves across goes to the next", async () => {
  const { at, moves } = await open("/documents/doc-hill?slide=2");
  await shows(() => expect(box.querySelector("dialog.slides h2")).not.toBeNull());
  const slide = box.querySelector("dialog.slides .slide")!, was = moves();
  const finger = (from: number, to: number) => act(async () => {
    slide.dispatchEvent(Object.assign(new Event("touchstart", { bubbles: true }), { touches: [{ clientX: from, clientY: 200 }] }));
    slide.dispatchEvent(Object.assign(new Event("touchend", { bubbles: true }), { changedTouches: [{ clientX: to, clientY: 202 }] }));
  });
  await finger(200, 200);
  await finger(200, 180);
  expect([moves() - was, at()]).toEqual([0, "/documents/doc-hill?slide=2"]);
  await finger(300, 180);
  await shows(() => expect(at()).toBe("/documents/doc-hill?slide=3"));
});

test("at either end of the slides and of the pictures the keys go on working, for the focus stays on its button", async () => {
  await open("/documents/doc-hill");
  await shows(() => expect(named("Slides")).toBeDefined());
  await press(named("Slides"));
  await shows(() => expect(named("Next slide")).toBeDefined());
  const heading = () => box.querySelector("dialog.slides :is(h1, h2)")?.textContent;
  for (let i = 0; i < 6; i++) await press(named("Next slide"));
  await shows(() => expect(heading()).toBe("People and sources"));
  // A button that is switched off loses the focus, and with it every key.
  expect([named("Next slide").hasAttribute("disabled"), named("Next slide").getAttribute("aria-disabled")]).toEqual([false, "true"]);
  await key("ArrowLeft");
  await shows(() => expect(heading()).toBe("If things change"));
  await act(async () => void box.querySelector("dialog.slides")!.dispatchEvent(new Event("cancel", { cancelable: true })));
  await press(box.querySelector<HTMLElement>(".docsheet .bk-gallery button")!);
  await press(named("Next picture"));
  await press(named("Next picture"));
  expect([named("Next picture").hasAttribute("disabled"), named("Next picture").getAttribute("aria-disabled")]).toEqual([false, "true"]);
  await key("ArrowLeft");
  expect(box.querySelector("dialog.bk-large")!.getAttribute("aria-label")).toBe("Blue ridges in the morning");
});

test("a key that has a use where the focus is does not also change the slide", async () => {
  await open("/documents/doc-hill?slide=3");
  await shows(() => expect(box.querySelector("dialog.slides .bk-table")).not.toBeNull());
  const heading = () => box.querySelector("dialog.slides h2")!.textContent;
  const goes = async (from: HTMLElement, name: string) => { await act(async () => from.focus()); const e = new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true }); await act(async () => void from.dispatchEvent(e)); return [e.defaultPrevented, heading()]; };
  const table = box.querySelector<HTMLElement>("dialog.slides .bk-table")!;
  // Space presses the button, and an arrow moves a table that is wider than its place.
  expect(await goes(named("Previous slide"), " ")).toEqual([false, "Who and what"]);
  Object.defineProperty(table, "scrollWidth", { value: 900, configurable: true });
  expect(await goes(table, "ArrowRight")).toEqual([false, "Who and what"]);
  Object.defineProperty(table, "scrollWidth", { value: 0 });
  expect(await goes(table, "ArrowRight")).toEqual([true, "If things change"]);
});
