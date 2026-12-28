// What a table of the panel does to the address and the browser's steps: with the app's own router, for a stand-in for it would keep none of them as they are.
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { router } from "../router";
import { onPhone } from "../shell/phone";
import { onceDone } from "../testWait";

vi.mock("./Usage", async () => {
  const { DataTable } = await import("./DataTable");
  type File = { id: string; size: number };
  const files = Array.from({ length: 60 }, (_, i): File => ({ id: `f${i + 1}`, size: i }));
  return { UsagePage: () => <><h1>Files</h1><DataTable<File> alone label="Newest" rows={[]} columns={[{ id: "name", name: "File", cell: (f) => f.id }]} id={(f) => f.id} short={() => ({})} /><DataTable<File> label="Files" rows={files} columns={[{ id: "name", name: "File", cell: (f) => f.id }, { id: "size", name: "KB", cell: (f) => f.size, number: true, by: (f) => f.size }]} id={(f) => f.id} to={(f) => `/panel/prices/${f.id}`} short={(f) => ({ value: f.size })} /></> };
});

let box: HTMLElement, root: Root;
const scrolled = vi.fn(), sees = (is: () => void) => vi.waitFor(() => onceDone(is), { timeout: 10_000 });
const press = (el: Element | null | undefined) => act(async () => (el as HTMLElement).click());
const go = (to: string) => act(async () => void (await router.navigate({ to: to as never })));
const back = () => act(async () => { const came = new Promise((went) => addEventListener("popstate", went, { once: true })); history.back(); await came; await new Promise((went) => setTimeout(went, 60)); });
const main = () => box.querySelector("main")!, first = () => main().querySelector("tbody th, .cp-entry [data-slot=item-title]")?.textContent, turn = (name: string) => press([...main().querySelectorAll("nav button")].find((b) => b.textContent === name));
const here = () => location.pathname + location.search;

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", scrolled);
  Element.prototype.scrollIntoView = function () { scrolled(this.querySelector("caption")?.textContent); };
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  onPhone.set(false);
  document.body.append((box = document.createElement("div")));
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await go("/settings");
  await sees(() => expect(main().querySelector("h1")?.textContent).toBe("Settings"));
});
afterEach(async () => { await act(async () => root.unmount()); document.body.replaceChildren(); vi.unstubAllGlobals(); });

test("a page that is turned to is a step, so the way back leads to the page before it and only then out of the list; an order is none", async () => {
  await go("/panel/usage");
  await sees(() => expect(first()).toBe("f1"));
  await press(main().querySelector("thead button"));
  await sees(() => expect([first(), here()]).toEqual(["f60", "/panel/usage?sort=-size"]));
  await turn("Next");
  await sees(() => expect([first(), here()]).toEqual(["f35", "/panel/usage?sort=-size&page=2"]));
  await back();
  await sees(() => expect([first(), here()]).toEqual(["f60", "/panel/usage?sort=-size"]));
  await back();
  expect(here()).toBe("/settings");
}, 30_000);

test("a page that is turned to begins at the top of its table each time, however much stands above that, and the way back leads to where one was", async () => {
  await go("/panel/usage");
  await sees(() => expect(first()).toBe("f1"));
  const at = async (y: number, does: () => Promise<unknown>, shows: string) => { vi.stubGlobal("scrollY", y); scrolled.mockClear(); await does(); await sees(() => expect(first()).toBe(shows)); return scrolled.mock.calls.at(-1); };
  expect(await at(1_800, () => turn("Next"), "f26")).toEqual(["Files"]);
  expect(await at(1_500, back, "f1")).toEqual([0, 1_800]);
  expect(await at(1_800, () => turn("Next"), "f26")).toEqual(["Files"]);
}, 30_000);

test.each([[false, "th a"], [true, ".cp-over"]])("the address of a row is its own, and the way back leads to the list as it was (on a phone: %s)", async (phone, link) => {
  onPhone.set(phone);
  await go("/panel/usage?sort=-size&page=2");
  await sees(() => expect(first()).toBe("f35"));
  expect(main().querySelector(link)!.getAttribute("href")).toBe("/panel/prices/f35");
  await press(phone ? main().querySelector(link) : main().querySelector("tbody td"));
  await sees(() => expect(here()).toBe("/panel/prices/f35"));
  if (phone) {
    const way = () => box.querySelector(".cp-bar a");
    await sees(() => expect(way()?.getAttribute("href")).toBe("/panel/usage?sort=-size&page=2"));
    await press(way());
  } else {
    const way = main().querySelector(".cp-back-to")!;
    expect(way.getAttribute("href")).toBe("/panel/usage?sort=-size&page=2");
    await press(way);
  }
  await sees(() => expect([first(), here()]).toEqual(["f35", "/panel/usage?sort=-size&page=2"]));
}, 30_000);

test.each([["/panel/rooms?platform=telegram", "Kyoto in March"], ["/panel/connections?sort=-since", "Discord"]])("the page of a thing leads back to its list as that was chosen: %s", async (list, name) => {
  await go(list);
  const row = () => [...main().querySelectorAll("tbody th a")].find((a) => a.textContent === name);
  await sees(() => expect(row()).toBeDefined());
  await press(row());
  await sees(() => expect(here()).not.toBe(list));
  await press(main().querySelector(".cp-back-to"));
  await sees(() => expect(here()).toBe(list));
}, 30_000);

test.each(["kind=change", "outcome=failed"])("one thing of the audit log has an address of its own too, and its way back keeps what was chosen (%s)", async (chosen) => {
  await go(`/panel/audit-log?${chosen}`);
  await sees(() => expect(main().querySelector("tbody th a")).not.toBeNull());
  await press(main().querySelector("tbody th a"));
  await sees(() => expect(main().querySelector(".cp-back-to")).not.toBeNull());
  expect([location.pathname, location.search]).toEqual([expect.stringMatching(/^\/panel\/audit-log\/(pass|change)-/), ""]);
  await press(main().querySelector(".cp-back-to"));
  await sees(() => expect(here()).toBe(`/panel/audit-log?${chosen}`));
}, 30_000);

test("what was kept of the old address leads on, with what was chosen there and for one thing too", async () => {
  await go("/panel/activity?outcome=failed");
  await sees(() => expect([here(), main().querySelector("h1")?.textContent]).toEqual(["/panel/audit-log?outcome=failed", "Audit log"]));
  const seventh = `change-${"7".padStart(32, "0")}`;
  await go(`/panel/activity/${seventh}`);
  await sees(() => expect([here(), main().querySelector("h1")?.textContent]).toEqual([`/panel/audit-log/${seventh}`, "Replaced the key for Google Maps."]));
}, 30_000);

test.each(["place-friends", "new-group", "new"])("the way back from what the head of the rooms leads to keeps the list as it was chosen: %s", async (to) => {
  const list = "/panel/rooms?platform=telegram", link = () => main().querySelector(`.cp-lead a[href="/panel/rooms/${to}"]`);
  await go(list);
  await sees(() => expect(link()).not.toBeNull());
  await press(link());
  await sees(() => expect(here()).toBe(`/panel/rooms/${to}`));
  await press(main().querySelector(".cp-back-to"));
  await sees(() => expect(here()).toBe(list));
}, 30_000);


test.each([["google_maps", "google-maps", "Google Maps"], ["models.openrouter", "openrouter", "OpenRouter"], ["google-maps", "google-maps", "Google Maps"]])("a connection's address, the old one too, leads to its page: %s", async (old, short, name) => {
  await go(`/panel/connections/${old}?sort=name`);
  await sees(() => expect([main().querySelector("h1")?.textContent, here()]).toEqual([name, `/panel/connections/${short}?sort=name`]));
  // The old address is no step of its own.
  await back();
  expect(here()).toBe("/settings");
}, 30_000);
