import { createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { z } from "zod";
import contract from "../contract/v1.json";

const at = (file: string, row = 1, column = 200) => `${location.origin}/assets/${file}:${row}:${column}`;
/** What one page must never tell: a name, a number, an address with an id and words of Nora's. */
const WORDS = 'Astrid (+000 5550 1234) at /people/p-astrid-7?unit=u-9: "Dinner is at eight"';
const CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36";
const LISTENED = ["error", "unhandledrejection"];

let boundaries: ReturnType<typeof import("./reports").watched>, sent: { url: string; init: RequestInit; body: any }[], undo: (() => void)[];
const post = vi.fn(async (url: string, init: RequestInit) => {
  sent.push({ url, init, body: JSON.parse(String(init.body)) });
  return new Response(null, { status: 401 });
});

/** An error as Chrome tells of it: its own words first, which here look like a place too. */
function broken(message = WORDS, places = [`renderPage (${at("PersonPage-a1B2c3D4.js", 1, 200)})`, `Object.p-astrid-7 (${at("index-Z9y8X7w6.js", 12, 3456)})`]) {
  const e = new TypeError(message);
  e.stack = `TypeError: ${message}\n${places.map((p) => `    at ${p}`).join("\n")}`;
  return e;
}
const uncaught = (error: unknown) => void window.dispatchEvent(Object.assign(new Event("error", { cancelable: true }), { error, message: String(error) }));
const rejected = (reason: unknown) => void window.dispatchEvent(Object.assign(new Event("unhandledrejection"), { reason }));

/** The browser's word on which files the page asked for. */
class Files {
  observe() {}
  takeRecords() { return ["index-Z9y8X7w6.js", "PersonPage-a1B2c3D4.js", "chunk-00000000.js"].map((name) => ({ name: `${location.origin}/assets/${name}` })); }
}

/** The app opened anew at a person's page. */
async function open(data = "api", router?: Parameters<typeof import("./reports").watched>[0]) {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", data);
  const { watched } = await import("./reports");
  const top = createRootRoute({ staticData: { called: "lost.title" } });
  const person = createRoute({ getParentRoute: () => top, path: "/people/$id", staticData: { called: "nav.circle" } });
  const listen = vi.spyOn(window, "addEventListener");
  boundaries = watched(router ?? createRouter({ routeTree: top.addChildren([person]) }));
  // The next opening must not hear this one's.
  for (const [type, on] of listen.mock.calls) if (LISTENED.includes(type)) undo.push(() => window.removeEventListener(type, on as EventListener));
  listen.mockRestore();
}

/** The contract's own word on the body, which the route holds every report to. */
const { "page_faults.report": report, PageFaultFrame: frame } = contract.components.schemas;
const taken = z.fromJSONSchema({ ...report, properties: { ...report.properties, frames: { ...report.properties.frames, items: frame } } } as never);

const heard = () => {};
beforeEach(async () => {
  vi.stubGlobal("fetch", post);
  vi.stubGlobal("PerformanceObserver", Files);
  vi.spyOn(console, "error").mockImplementation(() => {});
  // An error that no page listens for fails the test run itself.
  window.addEventListener("error", heard);
  history.replaceState(null, "", "/people/p-astrid-7?unit=u-9");
  [sent, undo] = [[], []];
  await open();
});
afterEach(() => {
  undo.forEach((off) => off());
  window.removeEventListener("error", heard);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("what leaves the browser is these fields and no others, whatever the error says", () => {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue(CHROME);
  uncaught(broken());
  expect(sent.map(({ url, init: { body: _, ...how }, body }) => [url, how, body])).toStrictEqual([["/v1/system/page-faults", {
    method: "POST", credentials: "same-origin", keepalive: true, referrerPolicy: "origin", headers: { "Content-Type": "application/json" },
  }, {
    kind: "TypeError", caught_by: "error", page: "/people/$id", release: expect.stringMatching(/^\d+\.\d+\.\d+$/),
    browser: "chrome", browser_version: 143, language: "en", online: true,
    frames: [{ file: "/assets/index-Z9y8X7w6.js", line: 12, column: 3456 }, { file: "/assets/PersonPage-a1B2c3D4.js", line: 1, column: 200 }],
  }]]);
});

test("an error's own words, name and trace cannot put anything into a report", () => {
  uncaught(Object.assign(broken(`Astrid\n    at x (${at("chunk-00000000.js", 1, 2)})`), { name: "Astrid" }));
  rejected("Dinner is at eight");
  rejected(broken("again", [`${location.origin}/people/p-astrid-7:3:9`, `f (${at("index-Z9y8X7w6.js", 1, 55501234)})`, at("Astrid-5550-1234.js"), at("chunk-00000000.js", 7, 8)]));
  expect(sent.map(({ body: { kind, caught_by, frames } }) => [kind, caught_by, frames.map((f: { file: string }) => f.file)])).toEqual([
    ["Error", "error", ["/assets/index-Z9y8X7w6.js", "/assets/PersonPage-a1B2c3D4.js"]],
    ["Error", "promise", []],
    ["TypeError", "promise", ["/assets/chunk-00000000.js"]],
  ]);
});

test("Firefox and Safari write a place in another way, and code that did not arrive is said so a moment later", () => {
  vi.useFakeTimers();
  uncaught(Object.assign(new Error("x"), { stack: `renderPage@${at("PersonPage-a1B2c3D4.js", 1, 9)}\n@${at("index-Z9y8X7w6.js", 2, 8)}` }));
  boundaries.onCaughtError(Object.assign(new TypeError(`Failed to fetch dynamically imported module: ${at("MusicPage-11111111.js")}`), { stack: "" }));
  expect(sent).toHaveLength(1);
  vi.advanceTimersByTime(1_000);
  vi.useRealTimers();
  expect(sent.map(({ body }) => body)).toMatchObject([
    { kind: "Error", frames: [{ line: 2, column: 8 }, { line: 1, column: 9 }] },
    { kind: "TypeError", caught_by: "code", frames: [] },
  ]);
});

test("the longest and the shortest report are what the route takes, and one that is not would be seen", () => {
  const long = `${"a".repeat(80)}.js`, longer = `b${long}`;
  vi.spyOn(Files.prototype, "takeRecords").mockReturnValue([long, longer].map((name) => ({ name: `${location.origin}/assets/${name}` })));
  uncaught(broken("x", [at(longer), at(long, 1_000_000, 1), at(long, 1, 10_000_000), ...Array.from({ length: 40 }, () => at(long, 999_999, 9_999_999))]));
  rejected(undefined);
  expect(sent.map(({ body }) => [body.frames.length, taken.safeParse(body).error])).toEqual([[30, undefined], [0, undefined]]);
  expect(sent[0]!.init.body!.toString().length).toBeLessThan(8192);
  for (const wrong of [{ page: "/$" }, { kind: "Astrid" }, { message: "x" }, { frames: [{ file: `/assets/${longer}`, line: 1, column: 1 }] }]) expect(taken.safeParse({ ...sent[0]!.body, ...wrong }).success).toBe(false);
});

test("every kind of error that the route knows is told by its name", async () => {
  const kinds = report.properties.kind.enum;
  for (const [i, name] of kinds.entries()) {
    if (i % 10 === 0) { undo.forEach((off) => off()); await open(); }
    rejected(Object.assign(broken(), { name }));
  }
  expect(sent.map(({ body }) => body.kind)).toEqual(kinds);
});

test("every page of the app has a pattern that the route takes, and an address that is none has none", async () => {
  undo.forEach((off) => off());
  const { router } = await import("./router");
  await open("api", router);
  history.replaceState(null, "", "/no/such/page");
  rejected(broken());
  expect(sent.map(({ body }) => body.page)).toEqual([""]);
  const pages = Object.keys(router.routesByPath).filter((path) => path !== "/$");
  expect(pages).toContain("/people/$id");
  expect(pages.filter((page) => !taken.safeParse({ ...sent[0]!.body, page }).success)).toEqual([]);
});

test("a browser is told by its name in a list and its number, and nothing else of what it says", () => {
  const says = [CHROME, `${CHROME} Edg/143.0.1`, `${CHROME} OPR/120.0`, "X SamsungBrowser/29.0 Chrome/136.0 Safari/537", "X Gecko/1 Firefox/146.0", "X Version/26.1 Mobile/15E148 Safari/604.1", "Astrid/5550 1234"];
  says.forEach((agent, i) => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(agent);
    rejected(broken("x", [at("index-Z9y8X7w6.js", 1, i)]));
  });
  expect(sent.map(({ body }) => [body.browser, body.browser_version])).toEqual([["chrome", 143], ["edge", 143], ["opera", 120], ["samsung_internet", 29], ["firefox", 146], ["safari", 26], ["another", null]]);
  expect(new Set(sent.map(({ body }) => body.browser))).toEqual(new Set(report.properties.browser.enum));
  for (const { body } of sent) expect(taken.safeParse(body).error).toBeUndefined();
});

test("the same error is told once and ten in all, and what is not the app's is not told", () => {
  uncaught(null);
  uncaught(broken("theirs", ["f (chrome-extension://abcdef/inject.js:1:2)"]));
  expect(sent).toHaveLength(0);
  for (let i = 0; i < 100; i++) uncaught(broken(`Astrid ${i}`));
  expect(sent).toHaveLength(1);
  for (let i = 0; i < 100; i++) uncaught(broken("x", [at("index-Z9y8X7w6.js", 1, i)]));
  expect(sent).toHaveLength(10);
});

test("a change of pages that was only not animated is no fault, and what else is given up is", () => {
  /** The browser's own, which names no place. */
  const own = (words: string, name: string) => Object.defineProperty(new DOMException(words, name), "stack", { value: "" });
  rejected(own("Transition was skipped. New ViewTransition started", "AbortError"));
  rejected(own("Old view transition aborted by new view transition.", "AbortError"));
  rejected(own("Multiple elements found with view-transition-name: a", "InvalidStateError"));
  expect(sent).toEqual([]);
  rejected(own("The operation was aborted.", "AbortError"));
  rejected(own("The object is in an invalid state.", "InvalidStateError"));
  rejected(broken("no transition here"));
  expect(sent.map(({ body }) => body.kind)).toEqual(["AbortError", "InvalidStateError", "TypeError"]);
});

test("the sample sends nothing", async () => {
  undo.forEach((off) => off());
  await open("");
  uncaught(broken()), rejected(broken()), boundaries.onCaughtError(broken());
  expect(sent).toEqual([]);
});

test("a report that cannot be sent or made harms nothing", async () => {
  const loose = vi.fn();
  process.on("unhandledRejection", loose);
  // Not a spy, which would catch the refusal itself.
  let tried = 0;
  vi.stubGlobal("fetch", () => (tried++, Promise.reject(new TypeError("Failed to fetch"))));
  uncaught(broken("a", [at("index-Z9y8X7w6.js", 1, 1)]));
  vi.stubGlobal("fetch", () => { throw new Error("refused"); });
  // Called as React calls it: a listener's own error would not come back here.
  expect(() => boundaries.onCaughtError(broken("b", [at("index-Z9y8X7w6.js", 1, 2)]))).not.toThrow();
  expect(() => boundaries.onCaughtError(Object.defineProperty({}, "stack", { get() { throw new Error("no"); } }))).not.toThrow();
  await new Promise((go) => setTimeout(go, 20));
  process.off("unhandledRejection", loose);
  expect([tried, loose.mock.calls.length]).toEqual([1, 0]);
});
