import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { demo } from "../api/demo";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { t } from "../i18n";
import { askAgain, present } from "../shell/session";
import { readingOf, type Reading } from "./address";
// Fetched when it is first wanted, which a test should not wait for.
import "./Deck";
import DocumentPage from "./DocumentPage";

let box: HTMLElement, root: Root;
/** The page at its address, over the sample's own answers. */
async function open(address: string) {
  const top = createRootRoute(), list = createRoute({ getParentRoute: () => top, path: "/documents", component: () => "the list" });
  const page = createRoute({ getParentRoute: () => top, path: "/documents/$id", validateSearch: readingOf, component: () => { const { id } = page.useParams() as { id: string }; return <DocumentPage id={id} {...page.useSearch() as Reading} />; } });
  const router = createRouter({ routeTree: top.addChildren([list, page]), history: createMemoryHistory({ initialEntries: ["/documents", address] }) });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  return { at: () => router.state.location.href };
}
const shows = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 2_000 });
const named = (name: string, tag = "button, a") => [...box.querySelectorAll<HTMLElement>(tag)].find((e) => (e.getAttribute("aria-label") ?? e.textContent) === name)!;
const press = (el: HTMLElement) => act(async () => { el.focus(); el.click(); });
const key = (name: string) => act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true })));
const title = () => box.querySelector(".docsheet h1")?.textContent;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  // Nobody comes near anything here.
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("scrollTo", () => {});
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close(this: HTMLElement) { this.removeAttribute("open"); } });
  localStorage.clear();
  // Nothing is read or kept until it is sure who is here.
  askAgain();
  present({ person: people.you, may_manage: false, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.offline.set(false); });
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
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
  await shows(() => expect(box.querySelector(".note.bad")?.textContent).toBe(t("read.cantRead", { what: t("read.document") })));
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
