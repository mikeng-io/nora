// A page that breaks says so to Nora, who passes it on if whoever runs her has switched that on. What is
// said is put together here from words of our own, numbers and the names of our own files. No text is ever
// copied from an error, an address or a record, because any of them can quote what somebody wrote.
import type { AnyRouter } from "@tanstack/react-router";
import type { Schemas } from "./api/client";
import { sampled } from "./api/demo";
import { language } from "./i18n";

/** The version of Nora that this app was built from. */
declare const __RELEASE__: string;

/** All that is ever said, as Nora's contract has it. `code` is a file of the app that did not arrive. */
type Fault = Schemas["page_faults.report"];
type Place = Fault["frames"][number];

/** Anything else is an `Error`. */
const KINDS = new Set<unknown>([
  "TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError", "AggregateError",
  "AbortError", "DataCloneError", "HierarchyRequestError", "InvalidStateError", "NetworkError", "NotAllowedError",
  "NotFoundError", "NotSupportedError", "OperationError", "QuotaExceededError", "SecurityError", "TimeoutError",
] satisfies Fault["kind"][]);
/** Several name others besides themselves, so the first that fits counts. */
const BROWSERS: [Fault["browser"], RegExp][] = [
  ["edge", / Edg\w*\/(\d{1,3})\b/], ["opera", / OPR\/(\d{1,3})\b/], ["samsung_internet", / SamsungBrowser\/(\d{1,3})\b/],
  ["firefox", / (?:Firefox|FxiOS)\/(\d{1,3})\b/], ["chrome", / (?:Chrome|CriOS)\/(\d{1,3})\b/], ["safari", / Version\/(\d{1,3})\b.* Safari\//],
];
/** For each time the app is opened, so that a page breaking without end says so a few times. */
const MOST = 10;

const told = new Set<string>();
/** The app's own files that this page asked for. A name that an error only claims is not among them. */
const loaded = new Set<string>();
let seeing: PerformanceObserver | undefined, page = () => "";
const saw = (entries: PerformanceEntryList) => entries.forEach(({ name }) => { if (name.startsWith(`${location.origin}/assets/`)) loaded.add(name.slice(location.origin.length)); });

/** Where in our own files it happened, outermost first. A function's name is left out: it can be made from a record's id, and the source map knows it. */
function placesIn(trace: string): Place[] {
  saw(seeing?.takeRecords() ?? []);
  return trace.split("\n").flatMap((line) => {
    const [before, after] = line.split(location.origin);
    const [, file, row, column] = (/^\s+at |@$/.test(before!) && /^(\/assets\/[\w.-]{1,80}\.js):(\d{1,6}):(\d{1,7})\)?$/.exec(after ?? "")) || [];
    return file && loaded.has(file) ? [{ file, line: Number(row), column: Number(column) }] : [];
  }).slice(0, 30).reverse();
}

function browser(): Pick<Fault, "browser" | "browser_version"> {
  for (const [name, mark] of BROWSERS) {
    const version = Number(mark.exec(navigator.userAgent)?.[1]);
    if (version) return { browser: name, browser_version: version };
  }
  return { browser: "another", browser_version: null };
}

function report(how: Fault["caught_by"], thrown: unknown) {
  if (told.size >= MOST) return;
  // A report must never be what breaks a page.
  try {
    const { name, message, stack } = (thrown ?? {}) as Record<string, unknown>;
    const words = typeof message === "string" ? message : "", whole = typeof stack === "string" ? stack : "";
    // Chrome writes the message above the places, and a message may look like one.
    const at = whole.indexOf(words), trace = /^[^\n@]*: $/.test(whole.slice(0, Math.max(at, 0))) ? whole.slice(at + words.length) : whole;
    const frames = placesIn(trace);
    // It happened somewhere, and nowhere in our files: an extension of the browser.
    if (how !== "drawing" && !frames.length && /:\d+:\d+\)?$/m.test(trace)) return;
    const missing = /dynamically imported module|importing a module script failed|unable to preload css/i.test(words);
    const kind = KINDS.has(name) ? name as Fault["kind"] : "Error", caught_by = missing ? "code" : how;
    const same = JSON.stringify([kind, caught_by, frames]);
    if (told.has(same)) return;
    told.add(same);
    const fault: Fault = { kind, caught_by, page: page(), release: __RELEASE__, ...browser(), language: language.get(), online: navigator.onLine, frames };
    // The router first loads the app once more, which would say it again; what waits here goes with the old page.
    if (missing) setTimeout(send, 1_000, fault);
    else send(fault);
  } catch { /* dropped */ }
}

/** A change of pages that the browser did not animate, as when the next one came at once. The page itself changed. Every browser has its own words for it. */
const unmoved = (why: unknown) => why instanceof DOMException && (why.name === "AbortError" || why.name === "InvalidStateError") && /transition/i.test(why.message);

/** The only way out. Whatever is answered, or nothing, is no matter. By hand and not through the client, which may be what broke. */
export function tell(what: "page-faults" | "page-visits", said: object, traceparent?: string) {
  if (sampled) return;
  void fetch(`/v1/system/${what}`, {
    method: "POST", credentials: "same-origin", keepalive: true,
    // The page's own address, which names a record, stays out of the header too.
    referrerPolicy: "origin",
    headers: { "Content-Type": "application/json", ...(traceparent && { traceparent }) }, body: JSON.stringify(said),
  }).catch(() => {});
}
const send = (fault: Fault) => tell("page-faults", fault);

/** An address as the pattern of its page, which names no record. One that is no page of the app has the pattern "/$", which says nothing. */
export const patternOf = (router: Pick<AnyRouter, "getMatchedRoutes">, path: string): string => (router.getMatchedRoutes(path)[2]?.fullPath ?? "").replace(/^\/\$$/, "");

/** Watches from before the first page is drawn. What it gives is for React's root, whose boundaries keep what they caught to themselves. */
export function watched(router: Pick<AnyRouter, "getMatchedRoutes">) {
  page = () => patternOf(router, location.pathname);
  // Without an error there is only a text: a script that is not ours, or a notice of the browser's.
  addEventListener("error", (e) => { if (e.error) report("error", e.error); });
  addEventListener("unhandledrejection", (e) => { if (!unmoved(e.reason)) report("promise", e.reason); });
  // Not the browser's own list of files: that ends at 250, which one map can fill.
  seeing = new PerformanceObserver((list) => saw(list.getEntries()));
  seeing.observe({ type: "resource", buffered: true });
  return {
    onCaughtError(error: unknown) {
      console.error(error);
      report("drawing", error);
    },
  };
}
