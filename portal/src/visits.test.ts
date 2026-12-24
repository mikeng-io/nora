import { createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { z } from "zod";
import contract from "../contract/v1.json";

/** The contract's own word on the body, which the route holds every report to. */
const { "page_visits.report": report, PageVisitRequest: request, PageVisitLoad: load } = contract.components.schemas;
const taken = z.fromJSONSchema({ ...report, properties: { ...report.properties, load: { anyOf: [load, { type: "null" }] }, requests: { ...report.properties.requests, items: request } } } as never);

type Said = { url: string; init: RequestInit; body: any };
let sent: Said[], asked: Request[], status: number, hold: Promise<void> | undefined, breaks = false, undo: (() => void)[], entries: (of: object[]) => void;
let router: any, api: typeof import("./api/client").api;

const answers = async (to: string | Request, init?: RequestInit) => {
  if (!(to instanceof Request)) {
    sent.push({ url: to, init: init!, body: JSON.parse(String(init!.body)) });
    return new Response(null, { status: 204 });
  }
  asked.push(to);
  init?.signal?.throwIfAborted();
  if (breaks) throw new TypeError("Failed to fetch");
  await hold;
  return Response.json({}, { status });
};

/** The app opened at a thread, followed from its start. */
async function open(data = "api") {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", data);
  ({ api } = await import("./api/client"));
  const { timed } = await import("./visits");
  const top = createRootRoute({ staticData: { called: "lost.title" } });
  const at = (path: string) => createRoute({ getParentRoute: () => top, path, staticData: { called: "lost.title" } });
  router = createRouter({ routeTree: top.addChildren([at("/threads/$id"), at("/people/$id"), at("/$")]), history: createMemoryHistory({ initialEntries: [location.pathname] }) });
  const listen = vi.spyOn(window, "addEventListener");
  timed(router);
  for (const [type, on] of listen.mock.calls) undo.push(() => window.removeEventListener(type, on as EventListener));
  listen.mockRestore();
}
/** As the router says it once a page was drawn, or is gone to. */
const drawn = (pathname = location.pathname) => router.emit({ type: "onRendered", toLocation: { pathname, state: {} } });
const go = (pathname: string) => router.emit({ type: "onBeforeLoad", fromLocation: { pathname: "/", state: {} }, toLocation: { pathname, state: {} }, pathChanged: true });
const claims = () => api.GET("/v1/graph/claims", { params: { query: { unit: "u-astrid-9" } as never } });
const thread = (signal?: AbortSignal) => api.GET("/v1/graph/threads/{id}", { params: { path: { id: "t-dinner-at-eight" } }, ...(signal && { signal }) });
const rest = () => vi.advanceTimersByTimeAsync(700);

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  Object.assign(performance, { getEntriesByType: () => [{ responseEnd: 41.6 }], getEntriesByName: () => [{ startTime: 88.2 }] });
  vi.stubGlobal("fetch", answers);
  vi.stubGlobal("PerformanceObserver", class {
    constructor(on: (list: { getEntries: () => object[] }) => void) { entries = (of) => on({ getEntries: () => of }); }
    observe() {}
    takeRecords() { return []; }
  });
  history.replaceState(null, "", "/threads/t-dinner-at-eight?unit=u-astrid-9");
  [sent, asked, undo, status, hold] = [[], [], [], 200, undefined];
  await open();
});
afterEach(() => {
  undo.forEach((off) => off());
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("a page that came to rest is told of once, in patterns, numbers and the ids its requests were sent with", async () => {
  drawn();
  await vi.advanceTimersByTimeAsync(100);
  await thread();
  await claims();
  expect(sent).toEqual([]);
  await rest();

  expect(sent).toHaveLength(1);
  const { url, init: { body: _, headers, ...how }, body } = sent[0]!;
  const ids = asked.map((r) => r.headers.get("traceparent")!.split("-"));
  expect([url, how]).toEqual(["/v1/system/page-visits", { method: "POST", credentials: "same-origin", keepalive: true, referrerPolicy: "origin" }]);
  // One trace for all of it, the report among it.
  expect(new Set([...ids.map(([, trace]) => trace), (headers as Record<string, string>).traceparent!.split("-")[1]]).size).toBe(1);
  expect((headers as Record<string, string>).traceparent).toMatch(new RegExp(`^00-[0-9a-f]{32}-${body.span}-01$`));
  const time = expect.any(Number);
  expect(body).toStrictEqual({
    page: "/threads/$id", span: expect.stringMatching(/^[0-9a-f]{16}$/), release: expect.stringMatching(/^\d+\.\d+\.\d+$/), ended: "settled", more: 0,
    drawn_seconds: time, length_seconds: time, sent_seconds: time, load: { html_seconds: 0.042, script_seconds: time, paint_seconds: 0.088 },
    requests: [
      { span: ids[0]![2], method: "GET", route: "/v1/graph/threads/{id}", start_seconds: time, answered_seconds: time, end_seconds: null, ended: "answered", status: 200 },
      { span: ids[1]![2], method: "GET", route: "/v1/graph/claims", start_seconds: time, answered_seconds: time, end_seconds: null, ended: "answered", status: 200 },
    ],
  });
  expect(body.sent_seconds - body.length_seconds).toBeGreaterThanOrEqual(0.5);
  expect(taken.safeParse(body).error).toBeUndefined();
  for (const wrong of [{ page: "/threads/t-7" }, { words: "x" }, { requests: [{ ...body.requests[0], route: asked[0]!.url }] }]) expect(taken.safeParse({ ...body, ...wrong }).success).toBe(false);

  // What is asked for afterwards is no part of the visit.
  await claims();
  await rest();
  expect([asked.at(-1)!.headers.has("traceparent"), sent.length]).toEqual([false, 1]);
});

test("the browser's own times of a request count, and the page is usable a frame after the last of an answer", async () => {
  drawn();
  await thread();
  const began = performance.now();
  await vi.advanceTimersByTimeAsync(300);
  entries([{ name: `${location.origin}/assets/x.js`, startTime: 1, responseStart: 2, responseEnd: 3 }, { name: asked[0]!.url, startTime: began, responseStart: began + 20.4, responseEnd: began + 290 }]);
  await rest();
  const [{ body }] = sent as [Said], [one] = body.requests, at = (ms: number) => Math.round(began + ms) / 1000;
  expect([one.start_seconds, one.answered_seconds, one.end_seconds]).toEqual([at(0), at(20.4), at(290)]);
  expect(body.length_seconds).toBeGreaterThanOrEqual(one.end_seconds);
  expect(body.length_seconds).toBeLessThan(one.end_seconds + 0.1);
});

test("a page that is left before it rests is told of as left, and the next one is another visit", async () => {
  drawn();
  await claims();
  const stop = new AbortController(), given = thread(stop.signal).catch(() => {});
  stop.abort();
  await given;
  breaks = true;
  await thread().catch(() => {});
  breaks = false;
  hold = new Promise(() => {});
  void thread();
  await vi.advanceTimersByTimeAsync(200);
  go("/people/p-astrid-7");
  hold = undefined;
  await claims();
  drawn("/people/p-astrid-7");
  await rest();
  expect(sent.map(({ body: { page, ended, load, requests } }) => [page, ended, load === null, requests.map((r: { ended: string }) => r.ended)])).toEqual([
    ["/threads/$id", "left", false, ["answered", "dropped", "failed", "open"]], ["/people/$id", "settled", true, ["answered"]],
  ]);
  expect(new Set(asked.map((r) => r.headers.get("traceparent")!.split("-")[1])).size).toBe(2);
});

test("a page that never rests is told of after half a minute, with forty requests and how many more", async () => {
  drawn();
  for (let i = 0; i < 75; i++) { await claims(); await vi.advanceTimersByTimeAsync(400); }
  await rest();
  const [{ body, init }] = sent as [Said];
  expect([body.ended, body.requests.length, sent.length]).toEqual(["late", 40, 1]);
  expect(body.more).toBeGreaterThan(20);
  expect(asked.filter((r) => r.headers.has("traceparent"))).toHaveLength(40);
  expect(String(init.body).length).toBeLessThan(16_384);
  expect(taken.safeParse(body).error).toBeUndefined();
});

test("nothing is told of who is not signed in, of an address that is no page, or of what nobody looks at", async () => {
  drawn();
  status = 401;
  await claims();
  await rest();
  expect(sent).toEqual([]);

  status = 200;
  go("/no/such/page");
  await claims();
  drawn("/no/such/page");
  await rest();
  expect(sent).toEqual([]);

  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  go("/people/p-astrid-7");
  drawn("/people/p-astrid-7");
  await rest();
  expect(sent).toEqual([]);

  // The same is told where somebody is signed in, the page is one and it is looked at.
  hidden.mockRestore();
  go("/people/p-astrid-7");
  drawn("/people/p-astrid-7");
  await rest();
  expect(sent.map(({ body }) => body.page)).toEqual(["/people/$id"]);
});

test("a report that cannot be sent or made harms nothing, and a hundred are the most", async () => {
  await claims();
  vi.stubGlobal("fetch", () => { throw new Error("refused"); });
  drawn();
  await rest();
  vi.stubGlobal("fetch", answers);
  for (let i = 0; i < 120; i++) { go("/people/p-astrid-7"); drawn("/people/p-astrid-7"); await rest(); }
  expect(sent).toHaveLength(99);
});

test("the sample marks no request and tells nothing", async () => {
  undo.forEach((off) => off());
  await open("");
  drawn();
  await claims();
  await rest();
  expect([sent, asked.filter((r) => r.headers.has("traceparent"))]).toEqual([[], []]);
});
