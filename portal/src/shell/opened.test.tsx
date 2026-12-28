// The shape of a page that stands before the app is here: for whom, on which pages, and until when.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Waiting } from "./states";

const at = (name: string) => readFileSync(join(import.meta.dirname, "../..", name), "utf8");
const of = document.documentElement.dataset;
/** What stands on a page that is opened at an address, on a window of this width. */
function opens(address: string, width = 390) {
  delete of.opening; delete of.dock;
  history.replaceState(null, "", address);
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: width >= Number(/min-width: (\d+)px/.exec(query)?.[1] ?? Infinity), addEventListener() {}, removeEventListener() {} }));
  new Function(at("opening.js"))();
  return [of.opening, "dock" in of];
}
beforeEach(() => localStorage.setItem("nora/last", "person-you"));
afterEach(() => { localStorage.clear(); vi.unstubAllGlobals(); });

test("the shape is shown to whoever was last here, on every page that needs signing in, and to nobody else", () => {
  expect(["/", "/threads/a", "/you", "/circle", "/graph", "/sign-in", "/set-up", "/privacy"].map((to) => opens(to)[0])).toEqual(["list", "list", "list", "map", "map", undefined, undefined, undefined]);
  localStorage.clear();
  expect(opens("/")).toEqual([undefined, false]);
});

test("it is given up where the app never comes, and stands on where the app only waits for Nora", () => {
  vi.useFakeTimers();
  const root = Object.assign(document.createElement("div"), { id: "root" });
  document.body.append(root);
  const after = (drawn: boolean) => { root.replaceChildren(...(drawn ? [document.createElement("p")] : [])); opens("/"); vi.advanceTimersByTime(21_000); return of.opening; };
  expect([after(false), after(true)]).toEqual([undefined, "list"]);
  root.remove();
  vi.useRealTimers();
});

test("it leaves room for the conversation where that will stand beside the page", () => {
  const left = (kept: string | null, width: number, to = "/") => { if (kept) localStorage.setItem("nora/person-you/talk", kept); else localStorage.removeItem("nora/person-you/talk"); return opens(to, width)[1]; };
  expect([left(null, 1500), left(null, 1200), left("open", 1200), left("shut", 1500), left("open", 900), left("open", 1500, "/circle")]).toEqual([true, false, true, false, false, false]);
});

test("its rows are the ones that the app draws while it reads, so nothing changes when the app takes over", () => {
  const rows = (page: string) => [...new DOMParser().parseFromString(page, "text/html").querySelectorAll("[data-like=rows] > div")].map((row) => row.innerHTML);
  const apps = rows(renderToStaticMarkup(<Waiting like="rows" />));
  expect(apps).toHaveLength(3);
  expect(rows(at("index.html"))).toEqual(apps);
});

test("nothing in it has a name that the app looks for in the page, or the app would measure the shape instead", () => {
  const shape = new DOMParser().parseFromString(at("index.html"), "text/html").querySelector("#opening")!;
  const names = new Set([...shape.querySelectorAll("[class]")].flatMap((e) => [...e.classList]));
  expect([...names].filter((name) => !name.startsWith("o-")).sort()).toEqual(["fc", "ln", "react-loading-skeleton", "tacked"]);
});

test("it goes on every page outside the frame too, whichever address led there", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  for (const to of ["/en/privacy", "/login", "/Privacy"]) {
    vi.resetModules();
    // The page where one signs in forgets who was here.
    localStorage.setItem("nora/last", "person-you");
    opens(to);
    expect(of.opening).toBe("list");
    const [{ router }, { RouterProvider }, { QueryClient, QueryClientProvider }] = await Promise.all([import("../router"), import("@tanstack/react-router"), import("@tanstack/react-query")]);
    const box = document.createElement("div"), root = createRoot(box);
    await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><RouterProvider router={router} /></QueryClientProvider>));
    await vi.waitFor(async () => { await act(async () => {}); expect([to, of.opening]).toEqual([to, undefined]); }, { timeout: 4_000 });
    await act(async () => root.unmount());
  }
});
