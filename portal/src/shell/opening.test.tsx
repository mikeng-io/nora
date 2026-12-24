// What the portal asks for first, in which order: the page that somebody opened, and only then what stands beside it.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

let box: HTMLElement, root: Root | undefined;
beforeEach(() => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("EventSource", class { close() {} });
  for (const seen of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(seen, class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: /min-width/.test(query), addEventListener() {}, removeEventListener() {} }));
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  localStorage.clear();
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const THREADS = "/v1/graph/threads", ROOMS = "/v1/management/rooms", WHERE = "/v1/presence/positions", ME = "/v1/management/identities?limit=1";

/** The portal at its first page, where each answer of `held` waits until it is let go. */
async function open(...held: string[]) {
  history.pushState(null, "", "/");
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }, { sampleFetch }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("../api/sample/fetch")]);
  const asked: string[] = [], gates = new Map(held.map((path) => { let go = () => {}; const gone = new Promise<void>((r) => { go = r; }); return [path, { go, gone }]; }));
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, search } = new URL(request.url);
    asked.push(pathname + search);
    await gates.get(pathname)?.gone;
    return sampleFetch(request);
  });
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  return { asked: (what: string) => asked.filter((a) => a === what || a.split("?")[0] === what).length, letGo: (path: string) => act(async () => gates.get(path)!.go()) };
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 8_000 });

test("where people are, beside the page, is asked for once the page has what it shows, and who is asking only once", async () => {
  const { asked, letGo } = await open(THREADS);
  await sees(() => expect(asked(THREADS)).toBeGreaterThan(0));
  expect(asked(WHERE)).toBe(0);
  await letGo(THREADS);
  await sees(() => expect([asked(WHERE) > 0, box.querySelectorAll("ol.threads li").length > 0]).toEqual([true, true]));
  expect(asked(ME)).toBe(1);
});

test("the threads of a unit that is known from before are asked for beside the rooms, and nothing of what Nora holds was kept to know it", async () => {
  const first = await open();
  await sees(() => expect(box.querySelectorAll("ol.threads li").length).toBeGreaterThan(0));
  await act(async () => root!.unmount());
  expect(Object.keys(localStorage).filter((key) => key.endsWith("/units")).map((key) => localStorage.getItem(key))).toEqual(["unit-sample"]);
  expect(first.asked(ROOMS)).toBeGreaterThan(0);
  vi.resetModules();
  const { asked } = await open(ROOMS);
  await sees(() => expect(asked(THREADS)).toBeGreaterThan(0));
});
