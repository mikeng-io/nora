import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "./api/cache";
import { router } from "./router";

let box: HTMLElement, root: Root;
/** Drawing a page can take a busy machine more than the second that is waited by itself. */
const SLOW = { timeout: 10_000 };
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("the tab follows the portal's own addresses, and an unknown one is not called after a place", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const lost = "There is no page here · Nora";
  for (const [to, name] of [["/privacy", "Privacy · Nora"], ["/nowhere", lost], ["/settings", "Settings · Nora"], ["/documents/a/b", lost], ["/nora", "Nora"], ["/status", "Status · Nora"], ["/settings/more", lost], ["/terms", "Terms · Nora"]]) {
    await act(async () => void (await router.navigate({ to: to as never })));
    await vi.waitFor(() => act(async () => expect([to, document.title]).toEqual([to, name])), SLOW);
  }
  // Whatever page is open, the menu marks what is wrong with her, and only where that is told.
  await act(async () => void (await router.navigate({ to: "/nora" })));
  await vi.waitFor(() => act(async () => expect([...document.querySelectorAll(".lamp")].map((m) => m.parentElement!.getAttribute("href"))).toEqual(["/status"])), SLOW);
}, 60_000);

test("what a page does not take from its address never reaches it", async () => {
  for (const [to, name] of [["/?unit=5", "unit"], ["/music?unit=5", "unit"], ["/circle?at=5", "at"], ["/graph?row=5", "row"], ["/documents?tab=x", "tab"], ["/documents/doc-hill?version=x", "version"], ["/documents/doc-hill?slide=x", "slide"], ["/manage?view=x", "view"]] as const) {
    const matches = router.matchRoutes(router.parseLocation({ href: to, pathname: to.split("?")[0]!, search: `?${to.split("?")[1]}`, hash: "", state: {} as never }));
    expect([to, (matches.at(-1)!.search as Record<string, unknown>)[name]]).toEqual([to, undefined]);
  }
});

test("the side of You that is open is in its address, and one that does not exist is what she believes", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const at = () => [router.state.location.searchStr, box.querySelector(".sides [role=radio][aria-checked=true]")?.textContent];
  for (const [view, side] of [["control", "Yours to control"], ["else", "What she believes"]]) {
    await act(async () => void (await router.navigate({ to: "/you", search: { view } as never })));
    await vi.waitFor(() => act(async () => expect(at()).toEqual([`?view=${view}`, side])));
  }
  await act(async () => [...box.querySelectorAll<HTMLElement>(".sides [role=radio]")].find((r) => r.textContent === "Yours to control")!.click());
  await vi.waitFor(() => act(async () => expect(at()).toEqual(["?view=control", "Yours to control"])));
});

// Last, for the second copy of the page that it opens takes over what tells whether anything may be read.
test("a request that nobody made is never put to anybody: without the sample its address is one there is no page at", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const [real, { newCache: cache }] = await Promise.all([import("./router"), import("./api/cache")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={cache()}><RouterProvider router={real.router} /></QueryClientProvider>));
  await act(async () => void (await real.router.navigate({ to: "/approve" })));
  await vi.waitFor(() => act(async () => expect(box.querySelector("h1")?.textContent).toBe("There is no page here")), SLOW);
  expect([box.textContent!.includes("command line"), document.title]).toEqual([false, "There is no page here · Nora"]);
  vi.unstubAllEnvs();
  vi.resetModules();
}, 60_000);
