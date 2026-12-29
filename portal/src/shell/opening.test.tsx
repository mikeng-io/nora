// What the portal asks for first, in which order: the page that somebody opened, and only then what stands beside it.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { waitEnds } from "../testWait";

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
  at = "/"; failing = {};
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const THREADS = "/v1/graph/threads", ROOMS = "/v1/management/rooms", WHERE = "/v1/presence/positions", ME = "/v1/management/identities?limit=1";

let at = "/";
/** What is answered with this status in place of the sample. */
let failing: Record<string, number> = {};
/** The portal at an address, where each answer of `held` waits until it is let go. */
async function open(...held: string[]) {
  history.pushState(null, "", at);
  const [{ router }, { newCache }, { QueryClient, QueryClientProvider }, { RouterProvider }, { sampleFetch }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("../api/sample/fetch")]);
  const asked: string[] = [], gates = new Map(held.map((path) => { let go = () => {}; const gone = new Promise<void>((r) => { go = r; }); return [path, { go, gone }]; }));
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, search } = new URL(request.url);
    asked.push(pathname + search);
    await gates.get(pathname)?.gone;
    return failing[pathname] ? new Response("{}", { status: failing[pathname], headers: { "Content-Type": "application/json" } }) : sampleFetch(request);
  });
  // Whoever is signed in has a cache of their own, which begins after the first.
  const begun = vi.spyOn(QueryClient.prototype, "mount");
  // The sign-in page comes by itself, which here takes longer than the test may wait.
  await import("../gate/SignIn");
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  return { cache: () => begun.mock.contexts.at(-1) as InstanceType<typeof QueryClient>, all: asked, asked: (what: string) => asked.filter((a) => a === what || a.split("?")[0] === what).length, letGo: (path: string) => act(async () => gates.get(path)!.go()) };
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); });

test("where people are, beside the page, is asked for once the page has what it shows, and who is asking only once", async () => {
  // The page has as long as it takes here: how long the frame waits for it at most is not looked at.
  waitEnds((ms) => ms === 1_500);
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

test.each(["/", "/threads/thread-dinner", "/circle", "/you", "/rooms/room-hikers", "/people/person-theo", "/people/person-ines"])("at %s the page takes every answer that was asked for before the app was there, and asks none of it again", async (address) => {
  at = address;
  const { sampleFetch } = await import("../api/sample/fetch"), { people } = await import("../api/sample/common");
  localStorage.setItem("nora/last", people.you.id);
  localStorage.setItem(`nora/${people.you.id}/units`, "unit-sample");
  history.replaceState(null, "", at);
  vi.stubGlobal("fetch", (path: string) => sampleFetch(new Request(location.origin + path)));
  new Function(readFileSync(join(import.meta.dirname, "../../asker.js"), "utf8"))();
  const { answers } = (globalThis as unknown as { noraAsked: { answers: object } }).noraAsked, early = Object.keys(answers);
  expect(early.length).toBeGreaterThan(2);
  const { all, cache } = await open(), { readOf } = await import("../api/early");
  await sees(() => expect(Object.keys(answers)).toEqual([]));
  // Each is known by the read that took it, so that this one can be read again where it is too old.
  await sees(() => expect(early.filter((path) => path !== ME && !cache().getQueryData(readOf(path)))).toEqual([]));
  expect(early.filter((path) => all.includes(path))).toEqual([]);
});

test.each([
  ["somebody new", undefined, "is somebody she knows", 0, "/", "main h1"],
  ["somebody new", undefined, "is nobody", 401, "/sign-in", ".gate.split"],
  ["somebody new", undefined, "cannot be told", 503, "/", ".asking .b"],
  ["who was last here", "list", "is somebody she knows", 0, "/", "main h1"],
  ["who was last here", "map", "is nobody", 401, "/sign-in", ".gate.split"],
  ["who was last here", "list", "cannot be told", 503, "/", ".asking .b"],
])("%s (%s) is told that she may be waking up until she says that it %s", async (_who, shape, _end, status, leads, drawn) => {
  if (shape) document.documentElement.dataset.opening = shape;
  if (status) failing[ME.split("?")[0]!] = status;
  const { letGo } = await open(ME.split("?")[0]!), waking = "she may need a few seconds to wake up, seldom more than ten";
  const lines = () => [...box.querySelectorAll("[role=status]")].filter((line) => line.textContent?.includes(waking));
  expect(lines()).toHaveLength(0);
  await vi.waitFor(async () => { await act(async () => {}); expect(lines()).toHaveLength(1); });
  // Over the shape of a page only what is laid over it can be seen.
  expect([lines()[0]!.className, "opening" in document.documentElement.dataset]).toEqual(shape ? ["waking small", true] : ["small soft", false]);
  await letGo(ME.split("?")[0]!);
  // A page whose code comes by itself is not drawn while the test keeps the drawing to itself.
  await vi.waitFor(() => expect(box.querySelector(drawn)).not.toBeNull());
  await sees(() => expect([lines().length, location.pathname, box.querySelector(drawn) !== null]).toEqual([0, leads, true]));
});

test("the shape that stood before the app was here stays until the page is drawn, and goes where Nora cannot say who is here", async () => {
  const of = document.documentElement.dataset, stands = () => "opening" in of;
  of.opening = "list";
  const { letGo } = await open("/v1/management/identities");
  await act(async () => new Promise((go) => setTimeout(go, 50)));
  expect([stands(), box.querySelector(".asking"), box.querySelector("[role=status]")?.textContent]).toEqual([true, null, "Checking who you are"]);
  await letGo("/v1/management/identities");
  await sees(() => expect([stands(), box.querySelector("main h1") !== null]).toEqual([false, true]));
  await act(async () => root!.unmount());
  vi.resetModules();
  of.opening = "list";
  await open();
  vi.stubGlobal("fetch", async () => new Response("{}", { status: 503 }));
  await sees(() => expect(stands()).toBe(false));
});
