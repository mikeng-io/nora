// A page that breaks says so to Sentry, once whoever runs Nora has switched it on. What is sent is put
// together here from words of our own, numbers and the names of our own files. No text is ever copied from
// an error, an address or a record, because any of them can quote what somebody wrote.
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useEffect } from "react";
import { q } from "./api/queries";
import { language } from "./i18n";

/** The version of Nora that this app was built from. */
declare const __RELEASE__: string;

const SAYS = {
  error: "An error nobody caught",
  promise: "A promise nobody caught",
  drawing: "A part of the page could not be drawn",
  code: "Code of the app did not arrive",
};
const KINDS = new Set([
  "TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError", "AggregateError",
  "AbortError", "DataCloneError", "HierarchyRequestError", "InvalidStateError", "NetworkError", "NotAllowedError",
  "NotFoundError", "NotSupportedError", "OperationError", "QuotaExceededError", "SecurityError", "TimeoutError",
]);
/** Several name others besides themselves, so the first that fits counts. */
const BROWSERS: [string, RegExp][] = [
  ["Edge", / Edg\w*\/(\d{1,3})/], ["Opera", / OPR\/(\d{1,3})/], ["Samsung Internet", / SamsungBrowser\/(\d{1,3})/],
  ["Firefox", / (?:Firefox|FxiOS)\/(\d{1,3})/], ["Chrome", / (?:Chrome|CriOS)\/(\d{1,3})/], ["Safari", / Version\/(\d{1,3}).* Safari\//],
];
/** For each time the app is opened, so that a page breaking without end sends a few. */
const MOST = 10;

/** Where reports go, or null while they are off, and which page is open, as its pattern. */
let to: string | null = null, page = () => "";
const told = new Set<string>();

/** Where in our own files it happened, outermost first. A function's name is left out: it can be made from a record's id, and the source map knows it. */
function placesIn(trace: string) {
  return trace.split("\n").flatMap((line) => {
    const [before, after] = line.split(`${location.origin}/assets/`);
    const [, file, row, column] = (/^\s+at |@$/.test(before!) && /^([\w.-]+\.js):(\d{1,6}):(\d{1,7})\)?$/.exec(after ?? "")) || [];
    return file ? [{ filename: `/assets/${file}`, abs_path: `app:///assets/${file}`, lineno: Number(row), colno: Number(column), in_app: true }] : [];
  }).slice(0, 30).reverse();
}

function browser() {
  for (const [name, mark] of BROWSERS) {
    const version = mark.exec(navigator.userAgent)?.[1];
    if (version) return { name, version };
  }
  return { name: "Another" };
}

function report(how: keyof typeof SAYS, thrown: unknown) {
  if (!to || told.size >= MOST) return;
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
    const type = typeof name === "string" && KINDS.has(name) ? name : "Error", value = SAYS[missing ? "code" : how];
    const same = JSON.stringify([type, value, frames]);
    if (told.has(same)) return;
    told.add(same);
    const event_id = crypto.randomUUID().replaceAll("-", "");
    const event = {
      event_id,
      timestamp: new Date().toISOString(),
      platform: "javascript",
      level: "error",
      release: __RELEASE__,
      transaction: page(),
      exception: { values: [{ type, value, ...(frames.length && { stacktrace: { frames } }) }] },
      contexts: { browser: { type: "browser", ...browser() } },
      tags: { language: language.get(), online: navigator.onLine ? "yes" : "no" },
      // Without this Sentry takes the caller's network address from the connection.
      sdk: { name: "nora.portal", version: "1.0.0", settings: { infer_ip: "never" } },
    };
    // Safari then names no origin at all; Chrome still names the portal's, without a page.
    void fetch(to, {
      method: "POST", mode: "no-cors", credentials: "omit", referrerPolicy: "no-referrer", keepalive: true,
      body: [{ event_id }, { type: "event" }, event].map((part) => JSON.stringify(part)).join("\n"),
    }).catch(() => {});
  } catch { /* dropped */ }
}

// Without an error there is only a text: a script that is not ours, or a notice of the browser's.
const onError = (e: ErrorEvent) => { if (e.error) report("error", e.error); };
const onPromise = (e: PromiseRejectionEvent) => report("promise", e.reason);

/** Sends reports to this address of Sentry's (`https://<key>@<host>/<project>`), and none for null or anything else. */
export function reportTo(address: string | null, openPage: () => string) {
  const [, key, host, path, project] = /^https:\/\/(\w+)@([\w.-]+(?::\d+)?)\/((?:[\w.-]+\/)*)(\d+)$/.exec(address ?? "") ?? [];
  to = project ? `https://${host}/${path}api/${project}/envelope/?sentry_key=${key}&sentry_version=7` : null;
  page = openPage;
  if (!to) return;
  addEventListener("error", onError);
  addEventListener("unhandledrejection", onPromise);
}

/** For React's root: what an error boundary caught is on no other way out. */
export const boundaries = {
  onCaughtError(error: unknown) {
    console.error(error);
    report("drawing", error);
  },
};

/** Whether this installation wants reports is read once somebody is signed in; until then, and when it cannot be read, there are none. */
export function useReports() {
  const router = useRouter();
  const read = useQuery(q.installation).data;
  useEffect(() => {
    if (read) reportTo(read.payload?.crash_reports ?? null, () => router.state.matches.at(-1)?.fullPath ?? "");
  }, [read, router]);
}
