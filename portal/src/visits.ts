// How long a page took until it was usable, and each request it made for that, told to Nora once the page has come to
// rest. Only patterns, numbers and ids made up here are said, so no address, record or person can be in it. The same ids go
// with each request as its `traceparent`, so that Nora can lay her own part of the work under it.
import type { AnyRouter } from "@tanstack/react-router";
import { api, type Schemas } from "./api/client";
import { sampled } from "./api/demo";
import { patternOf, tell } from "./reports";

declare const __RELEASE__: string;

type Told = Schemas["page_visits.report"];
type Asked = Told["requests"][number] & { url: string };
type Visit = Pick<Told, "page" | "span" | "load" | "drawn_seconds" | "more"> & {
  trace: string; began: number; requests: Asked[];
  /** Requests without an answer so far. */
  waiting: number;
  /** When it could be used, as far as is known: the first frame after the last answer. */
  usable: number | null;
  rest?: ReturnType<typeof setTimeout>; end?: ReturnType<typeof setTimeout>;
};

/** How long nothing more may be asked for before a page counts as come to rest, and how long it is waited for, in ms. */
const REST = 500, PATIENCE = 30_000;
/** How many requests of a visit are followed, as the contract has it, and how many visits are told of for each time the app is opened. */
const REQUESTS = 40, VISITS = 100;

/** The app's script begins to run here. */
const ran = performance.now();
const id = (bytes: number) => Array.from(crypto.getRandomValues(new Uint8Array(bytes)), (b) => b.toString(16).padStart(2, "0")).join("");
const parent = (visit: Visit, span: string) => `00-${visit.trace}-${span}-01`;

let open: Visit | undefined, told = 0;
/** Whether Nora last answered as to somebody signed in. She takes no report from anybody else. */
let inside = false;
let seeing: PerformanceObserver | undefined;

/** Told in seconds, to the millisecond. */
const seconds = (ms: number) => Math.max(0, Math.round(ms) / 1000);
const since = (visit: Visit, at = performance.now()) => seconds(at - visit.began);

function begin(page: string, began: number, load: Told["load"]) {
  if (open) finish(open, "left");
  // What nobody looks at is drawn when the browser likes, so its times mean nothing.
  if (document.hidden) return;
  const visit: Visit = { trace: id(16), span: id(8), page, began, load, drawn_seconds: null, more: 0, requests: [], waiting: 0, usable: null };
  visit.end = setTimeout(finish, PATIENCE, visit, "late");
  open = visit;
}

/** Looks whether the page has come to rest: drawn, with nothing asked for that is not answered, and so for a while. */
function calm(visit: Visit) {
  clearTimeout(visit.rest);
  visit.usable = null;
  requestAnimationFrame(() => {
    if (visit !== open || visit.waiting || visit.drawn_seconds === null) return;
    clearTimeout(visit.rest);
    visit.usable = since(visit);
    visit.rest = setTimeout(finish, REST, visit, "settled");
  });
}

/** The browser's own times of the requests that it has finished, which are finer than ours and know when the last of an answer came. */
function saw(entries: PerformanceEntryList) {
  const visit = open;
  if (!visit) return;
  for (const entry of entries as PerformanceResourceTiming[]) {
    const start = since(visit, entry.startTime), off = (r: Asked) => Math.abs(r.start_seconds - start);
    const [asked] = visit.requests.filter((r) => r.end_seconds === null && r.url === entry.name).sort((a, b) => off(a) - off(b));
    if (!asked || entry.startTime < visit.began) continue;
    asked.start_seconds = start;
    if (entry.responseStart) asked.answered_seconds = since(visit, entry.responseStart);
    asked.end_seconds = since(visit, entry.responseEnd);
    calm(visit);
  }
}

function finish(visit: Visit, ended: Told["ended"]) {
  if (visit !== open) return;
  // A report must never be what breaks a page.
  try {
    const { usable } = visit;
    saw(seeing?.takeRecords() ?? []);
    clearTimeout(visit.rest);
    clearTimeout(visit.end);
    open = undefined;
    if (!inside || !visit.page || told >= VISITS) return;
    told++;
    const { page, span, drawn_seconds, more, load } = visit, sent_seconds = since(visit);
    const paint = performance.getEntriesByName("first-contentful-paint")[0];
    const said: Told = {
      page, span, drawn_seconds, more, ended, sent_seconds, length_seconds: ended === "settled" && usable !== null ? usable : sent_seconds, release: __RELEASE__,
      load: load && { ...load, paint_seconds: paint ? seconds(paint.startTime) : null }, requests: visit.requests.map(({ url: _, ...r }) => r),
    };
    tell("page-visits", said, parent(visit, span));
  } catch { /* dropped */ }
}

/** Follows each page from when it is asked for. Call it before the first page is drawn. */
export function timed(router: Pick<AnyRouter, "getMatchedRoutes" | "subscribe">) {
  if (sampled) return;
  const asked = new Map<string, [Visit, Asked?]>();
  const over = (of: string, ended: Asked["ended"], status: number | null) => {
    const [visit, request] = asked.get(of) ?? [];
    asked.delete(of);
    if (!visit) return;
    if (request) Object.assign(request, { ended, status });
    if (request && status !== null) request.answered_seconds ??= since(visit);
    visit.waiting--;
    if (visit === open) calm(visit);
  };
  api.use({
    onRequest({ request, schemaPath, id: of }) {
      const visit = open;
      if (!visit) return;
      clearTimeout(visit.rest);
      visit.usable = null;
      visit.waiting++;
      // One too many is not listed, but the page waits for it all the same.
      if (visit.requests.length >= REQUESTS) { visit.more++; asked.set(of, [visit]); return; }
      const one: Asked = { url: request.url, span: id(8), method: request.method as Asked["method"], route: schemaPath, start_seconds: since(visit), answered_seconds: null, end_seconds: null, ended: "open", status: null };
      visit.requests.push(one);
      asked.set(of, [visit, one]);
      request.headers.set("traceparent", parent(visit, one.span));
    },
    onResponse({ response, schemaPath, id: of }) {
      if (response.status === 401) inside = false;
      // A step of signing in answers anybody.
      else if (response.ok && !schemaPath.startsWith("/v1/sign-in/")) inside = true;
      over(of, "answered", response.status);
    },
    // A page that needs an answer no more, as when its reader goes on, breaks the request off itself.
    onError({ id: of, error }) { over(of, (error as Error | null)?.name === "AbortError" ? "dropped" : "failed", null); },
  });
  seeing = new PerformanceObserver((list) => saw(list.getEntries()));
  seeing.observe({ type: "resource" });
  addEventListener("visibilitychange", () => { if (document.hidden && open) finish(open, "left"); });

  const page = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
  begin(patternOf(router, location.pathname), 0, { html_seconds: seconds(page?.responseEnd ?? 0), script_seconds: seconds(ran), paint_seconds: null });
  router.subscribe("onBeforeLoad", ({ fromLocation, toLocation, pathChanged }) => {
    if (fromLocation && pathChanged) begin(patternOf(router, toLocation.pathname), performance.now(), null);
  });
  router.subscribe("onRendered", ({ toLocation }) => {
    if (!open || open.drawn_seconds !== null) return;
    // An old address leads on to another one before anything is drawn.
    open.page = patternOf(router, toLocation.pathname);
    open.drawn_seconds = since(open);
    calm(open);
  });
}
