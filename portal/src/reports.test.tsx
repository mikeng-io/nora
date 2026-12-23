import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { q } from "./api/queries";
import { language } from "./i18n";

const ON = "https://abc123@reports.example/42";
const at = (file: string, row = 1, column = 200) => `${location.origin}/assets/${file}:${row}:${column}`;
/** What one page must never tell: a name, a number, an address with an id and words of Nora's. */
const PRIVATE = ["Astrid", "5550 1234", "p-astrid-7", "Dinner is at eight", "/people/"];
const WORDS = `Astrid (+000 5550 1234) at /people/p-astrid-7?unit=u-9: "Dinner is at eight"`;

let root: Root | undefined, sent: { url: string; init: RequestInit; parts: any[] }[], reports: typeof import("./reports");
const post = vi.fn(async (url: string, init: RequestInit) => {
  sent.push({ url, init, parts: String(init.body).split("\n").map((l) => JSON.parse(l)) });
  return new Response();
});

/** An error as Chrome tells of it: its own words first, which here look like a place too. */
function broken(message = WORDS, places = [`renderPage (${at("PersonPage-a1B2c3D4.js", 1, 200)})`, `Object.p-astrid-7 (${at("index-Z9y8X7w6.js", 12, 3456)})`]) {
  const e = new TypeError(message);
  e.stack = `TypeError: ${message}\n${places.map((p) => `    at ${p}`).join("\n")}`;
  return e;
}
const listened = () => {};
const uncaught = (error: unknown) => {
  const e = new Event("error", { cancelable: true });
  window.dispatchEvent(Object.assign(e, { error, message: String(error) }));
};
const rejected = (reason: unknown) => window.dispatchEvent(Object.assign(new Event("unhandledrejection"), { reason }));

/** The app open at a person's page, where the address of reports is what Nora said. */
async function open(address: string | null, Page = () => <p>here</p>) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  client.setQueryData(q.installation.queryKey, { outcome: "ok", when: "", payload: { crash_reports: address } });
  const top = createRootRoute({ staticData: { called: "lost.title" }, component: function All() { reports.useReports(); return <Outlet />; } });
  const person = createRoute({ getParentRoute: () => top, path: "/people/$id", staticData: { called: "nav.circle" }, component: Page });
  const router = createRouter({ routeTree: top.addChildren([person]), history: createMemoryHistory({ initialEntries: ["/people/p-astrid-7?unit=u-9"] }), defaultErrorComponent: () => <p>broken</p> });
  const box = document.createElement("div");
  await act(async () => (root = createRoot(box, reports.boundaries)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  await vi.waitFor(() => act(async () => expect(box.textContent).toMatch(/here|broken/)), { timeout: 10_000 });
  return box;
}

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("fetch", post);
  vi.spyOn(console, "error").mockImplementation(() => {});
  // An error that no page listens for fails the test run itself.
  window.addEventListener("error", listened);
  sent = [];
  // Each test is one time that the app is opened.
  vi.resetModules();
  reports = await import("./reports");
});
afterEach(async () => {
  reports.reportTo(null, () => "");
  window.removeEventListener("error", listened);
  await act(async () => root?.unmount());
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("what leaves the browser is these fields and no others, whatever the error says", async () => {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36");
  await open(ON);
  uncaught(broken());
  const place = (file: string, lineno: number, colno: number) => ({ filename: `/assets/${file}`, abs_path: `app:///assets/${file}`, lineno, colno, in_app: true });
  const id = expect.stringMatching(/^[0-9a-f]{32}$/);
  expect(sent).toHaveLength(1);
  expect(sent[0]!.parts).toStrictEqual([{ event_id: id }, { type: "event" }, {
    event_id: id,
    timestamp: expect.stringMatching(/^\d{4}-\d\d-\d\dT[\d:.]+Z$/),
    platform: "javascript",
    level: "error",
    release: expect.stringMatching(/^nora-portal@\d+\.\d+\.\d+$/),
    transaction: "/people/$id",
    exception: { values: [{ type: "TypeError", value: "An error nobody caught", stacktrace: { frames: [place("index-Z9y8X7w6.js", 12, 3456), place("PersonPage-a1B2c3D4.js", 1, 200)] } }] },
    contexts: { browser: { type: "browser", name: "Chrome", version: "143" } },
    tags: { language: language.get(), online: "yes" },
    sdk: { name: "nora.portal", version: "1.0.0", settings: { infer_ip: "never" } },
  }]);
  const { body, ...how } = sent[0]!.init;
  expect([sent[0]!.url, how]).toStrictEqual(["https://reports.example/api/42/envelope/?sentry_key=abc123&sentry_version=7", { method: "POST", mode: "no-cors", credentials: "omit", referrerPolicy: "no-referrer", keepalive: true }]);
  for (const p of PRIVATE.slice(0, 4)) expect(String(body)).not.toContain(p);
});

test("a page that cannot be drawn is told of, though React caught it", async () => {
  const box = await open(null);
  expect(box.textContent).toBe("here");
  await act(async () => root!.unmount());
  reports.reportTo(ON, () => "/people/$id");
  await open(ON, () => { throw broken(); });
  expect(sent.map(({ parts }) => [parts[2].transaction, parts[2].exception.values[0].value])).toEqual([["/people/$id", "A part of the page could not be drawn"]]);
  expect(console.error).toHaveBeenCalled();
});

test("an error's own words, name and trace cannot put anything into a report", async () => {
  await open(ON);
  const lines = `Astrid\n    at x (${at("Astrid.js", 1, 2)})`;
  uncaught(Object.assign(broken(lines), { name: "Astrid" }));
  rejected("Dinner is at eight");
  rejected(broken("again", [`${location.origin}/people/p-astrid-7:3:9`, `f (${at("index-Z9y8X7w6.js", 1, 55501234)})`, at("chunk-00000000.js", 7, 8)]));
  expect(sent.map(({ parts: [, , e] }) => [e.exception.values[0].type, e.exception.values[0].value, e.exception.values[0].stacktrace?.frames.map((f: { filename: string }) => f.filename)])).toEqual([
    ["Error", "An error nobody caught", ["/assets/index-Z9y8X7w6.js", "/assets/PersonPage-a1B2c3D4.js"]],
    ["Error", "A promise nobody caught", undefined],
    ["TypeError", "A promise nobody caught", ["/assets/chunk-00000000.js"]],
  ]);
});

test("Firefox and Safari write a place in another way, and code that did not arrive is said so", async () => {
  await open(ON);
  uncaught(Object.assign(new Error("x"), { stack: `renderPage@${at("PersonPage-a1B2c3D4.js", 1, 9)}\n@${at("index-Z9y8X7w6.js", 2, 8)}` }));
  rejected(Object.assign(new TypeError(`Failed to fetch dynamically imported module: ${at("MusicPage-11111111.js")}`), { stack: "" }));
  expect(sent.map(({ parts }) => parts[2].exception.values[0])).toMatchObject([
    { stacktrace: { frames: [{ lineno: 2, colno: 8 }, { lineno: 1, colno: 9 }] } },
    { type: "TypeError", value: "Code of the app did not arrive" },
  ]);
});

test("off sends nothing, and what is no address of Sentry's is off", async () => {
  await open(null);
  uncaught(broken());
  for (const wrong of [null, "", "http://abc@reports.example/42", "https://reports.example/42", "https://abc:secret@reports.example/42", "https://abc@reports.example/people"]) {
    reports.reportTo(wrong, () => "/");
    uncaught(broken()), rejected(broken()), reports.boundaries.onCaughtError(broken());
  }
  expect(sent).toEqual([]);
  reports.reportTo(ON, () => "/");
  uncaught(broken());
  reports.reportTo(null, () => "/");
  uncaught(broken("other", [at("index-Z9y8X7w6.js", 5, 5)]));
  expect(sent).toHaveLength(1);
});

test("the same error is told once and ten in all, and what is not the app's is not told", async () => {
  await open(ON);
  uncaught(null);
  uncaught(broken("theirs", ["f (chrome-extension://abcdef/inject.js:1:2)"]));
  expect(sent).toHaveLength(0);
  for (let i = 0; i < 100; i++) uncaught(broken(`Astrid ${i}`));
  expect(sent).toHaveLength(1);
  for (let i = 0; i < 100; i++) uncaught(broken("x", [at("index-Z9y8X7w6.js", 1, i)]));
  expect(sent).toHaveLength(10);
});

test("a report that cannot be sent or made harms nothing", async () => {
  await open(ON);
  const loose = vi.fn();
  process.on("unhandledRejection", loose);
  // Not a spy, which would catch the refusal itself.
  let tried = 0;
  vi.stubGlobal("fetch", () => (tried++, Promise.reject(new TypeError("Failed to fetch"))));
  uncaught(broken("a", [at("index-Z9y8X7w6.js", 1, 1)]));
  vi.stubGlobal("fetch", post);
  post.mockImplementationOnce(() => { throw new Error("refused"); });
  expect(() => uncaught(broken("b", [at("index-Z9y8X7w6.js", 1, 2)]))).not.toThrow();
  expect(() => reports.boundaries.onCaughtError(Object.defineProperty({}, "stack", { get() { throw new Error("no"); } }))).not.toThrow();
  await new Promise((go) => setTimeout(go, 20));
  process.off("unhandledRejection", loose);
  expect([tried, loose.mock.calls.length]).toEqual([1, 0]);
  uncaught(broken("c", [at("index-Z9y8X7w6.js", 1, 3)]));
  expect(sent).toHaveLength(1);
});
