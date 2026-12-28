// A newer version of the app that comes while an older one is open: when it is taken on, and what it waits for.
import { createBrowserHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const page = (n: string) => `<!doctype html><script type="module" src="/assets/index-${n}.js"></script><link rel="stylesheet" href="/assets/index-${n}.css">`;
/** What the server has now, and what the device holds of it: the older version, which is open. */
let served: string, kept: Map<string, string>, asked: number;
class Worker extends EventTarget {
  installing: EventTarget | null = null;
  /** As the browser does it: another worker is found, all of its version is put on the device, and then it waits. */
  async update() {
    asked++;
    if (kept.has(`app-${served}`)) return;
    const coming = (this.installing = new EventTarget());
    this.dispatchEvent(new Event("updatefound"));
    kept.set(`app-${served}`, "");
    await Promise.resolve();
    kept.set(`app-${served}`, page(served));
    this.installing = null;
    coming.dispatchEvent(new Event("statechange"));
  }
}
let hidden = false, ends: AbortController;
beforeEach(() => {
  vi.resetModules();
  [served, asked, hidden] = ["old", 0, false];
  kept = new Map([["notice", ""], ["app-old", page("old")]]);
  sessionStorage.clear();
  localStorage.clear();
  document.head.innerHTML = page("old");
  document.body.innerHTML = "";
  vi.stubGlobal("caches", { keys: async () => [...kept.keys()], match: async (_: string, { cacheName }: { cacheName: string }) => (kept.get(cacheName) ? new Response(kept.get(cacheName)) : undefined) });
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  // What one test listens to is not heard in the next.
  ends = new AbortController();
  for (const on of [document, window]) {
    const listen = on.addEventListener.bind(on) as (...a: unknown[]) => void;
    vi.spyOn(on, "addEventListener").mockImplementation(((type: string, l: unknown, o?: boolean | object) => listen(type, l, { ...(typeof o === "boolean" ? { capture: o } : o), signal: ends.signal })) as never);
  }
});
afterEach(() => { ends.abort(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

/** The app of the older version, opened from the device at an address, on a device whose worker may find another. `again` stands for loading it anew. */
async function open(at = "/", worker = new Worker()) {
  history.replaceState(null, "", at);
  const root = createRootRoute({ staticData: { called: "Nora" } }), routes = ["/", "/you", "/sign-in", "/set-up"].map((path) => createRoute({ getParentRoute: () => root, path, staticData: { called: "Nora" }, validateSearch: (s: Record<string, unknown>) => s }));
  const router = createRouter({ routeTree: root.addChildren(routes), history: createBrowserHistory() });
  const again = vi.fn();
  ends.signal.addEventListener("abort", () => router.history.destroy());
  const [{ takeNewer }, { live }] = await Promise.all([import("./newer"), import("../api/noticed")]);
  await router.load();
  takeNewer(router as never, worker as never, ({ pathname }) => (pathname === "/you" ? 700 : 0), again);
  await settled();
  const go = (to: string, search = {}) => router.navigate({ to, search } as never);
  return { again, live, go, release: async () => { served = "new"; await worker.update(); await settled(); } };
}
const settled = () => new Promise((go) => setTimeout(go));
const back = () => { for (hidden of [true, false]) document.dispatchEvent(new Event("visibilitychange")); };

test("the version found while an older one is open is taken on with the next change of page, at its address and its place, and once", async () => {
  const { again, go, release } = await open();
  await go("/you");
  expect(again).not.toHaveBeenCalled();
  await go("/");
  await release();
  // Nothing happens to a page that somebody is looking at, nor when only what it shows is changed.
  await go("/", { unit: "b" });
  expect(again).not.toHaveBeenCalled();
  again.mockImplementation(() => expect([location.pathname, history.state.place]).toEqual(["/you", 700]));
  await go("/you");
  expect(again).toHaveBeenCalledTimes(1);
  // Had the same page come again, it would not be loaded without end.
  await go("/");
  back();
  expect(again).toHaveBeenCalledTimes(1);
});

test("the older version that opens from the device right after a release gives way to the newer one with the first change of page", async () => {
  served = "new";
  const { again, go } = await open();
  expect([asked, again.mock.calls.length]).toEqual([1, 0]);
  await go("/you");
  expect(again).toHaveBeenCalledTimes(1);
});

test("while a text field holds something the newer version waits, and is taken on with the next change of page after that", async () => {
  const { again, go, release } = await open(), field = document.body.appendChild(document.createElement("textarea"));
  // Another that is only there to measure the first by is nobody's writing.
  const measure = document.body.appendChild(document.createElement("textarea"));
  measure.setAttribute("aria-hidden", "true");
  measure.value = "x";
  await release();
  field.value = "Shall we";
  await go("/you");
  back();
  expect(again).not.toHaveBeenCalled();
  field.value = "";
  await go("/");
  expect(again).toHaveBeenCalledTimes(1);
});

test("a page that is come back to takes on what was found before, and asks whether there is a newer one still", async () => {
  const { again, release } = await open();
  back();
  expect([again.mock.calls.length, asked]).toEqual([0, 2]);
  await release();
  back();
  expect(again).toHaveBeenCalledTimes(1);
});

test("the notices that begin again after a release have the open page look for a newer version", async () => {
  const { again, live, go } = await open();
  live.set(true);
  expect(asked).toBe(1);
  live.set(false);
  served = "new";
  live.set(true);
  await settled();
  expect(asked).toBe(2);
  await go("/you");
  expect(again).toHaveBeenCalledTimes(1);
});

test("it waits for an open window, for a file being chosen, for what is on its way to Nora and for whatever only this page has", async () => {
  const { again, release } = await open(), { onlyHere } = await import("./onlyHere"), { api } = await import("../api/client");
  await release();
  const box = document.body.appendChild(document.createElement("dialog")), file = document.body.appendChild(Object.assign(document.createElement("input"), { type: "file" }));
  box.setAttribute("open", "");
  back();
  box.remove();
  file.click();
  back();
  file.dispatchEvent(new Event("change", { bubbles: true }));
  const over = onlyHere(() => true);
  back();
  over();
  let answer = (_: Response) => {};
  const sent = api.POST("/v1/music/operations", { body: {} as never, params: { header: { "Nora-Person": "a" } }, fetch: () => new Promise((go) => { answer = go; }) } as never);
  await settled();
  back();
  expect(again).not.toHaveBeenCalled();
  answer(new Response("{}", { headers: { "Content-Type": "application/json" } }));
  await sent;
  back();
  expect(again).toHaveBeenCalledTimes(1);
});

test("music that sounds here, a link code, a chosen file and a message on its way are each something only this page has", async () => {
  await open();
  const { anyOnlyHere } = await import("./onlyHere"), { local } = await import("../music/speaker"), { showCode, forgetCode } = await import("../you/linkcode"), { unsent, writtenBy, say, took } = await import("../conversation/unsent");
  expect(anyOnlyHere()).toBe(false);
  local.set({ entry: {} as never, paused: false });
  expect(anyOnlyHere()).toBe(true);
  local.set({ entry: {} as never, paused: true });
  expect(anyOnlyHere()).toBe(false);
  showCode({ person: "a", account: "b", platform: "signal", code: "246810", until: new Date(Date.now() + 60_000).toISOString(), beside: [] });
  expect(anyOnlyHere()).toBe(true);
  forgetCode();
  writtenBy("a");
  say("Hello", null);
  expect(anyOnlyHere()).toBe(true);
  took(unsent.get().waiting[0]!.id);
  expect(anyOnlyHere()).toBe(false);
  unsent.set({ ...unsent.get(), files: [{} as never] });
  expect(anyOnlyHere()).toBe(true);
});

test("a version that is still coming when the app opens is left alone until all of it is there", async () => {
  const worker = new Worker(), coming = (worker.installing = new EventTarget());
  // Its page is there before the files that it names.
  kept.set("app-half", page("half"));
  const { again, go } = await open("/", worker);
  await go("/you");
  expect(again).not.toHaveBeenCalled();
  worker.installing = null;
  coming.dispatchEvent(new Event("statechange"));
  await settled();
  await go("/");
  expect(again).toHaveBeenCalledTimes(1);
});

test.each(["/sign-in", "/set-up"])("nobody on the way in at %s begins again", async (way) => {
  const { again, go, release } = await open(way);
  await go("/you");
  await release();
  await go(way);
  back();
  await go("/");
  expect(again).not.toHaveBeenCalled();
});

test("a version that broke off on its way in does not hide the whole one before it", async () => {
  kept.set("app-new", page("new")).set("app-broken", "");
  const { again, go } = await open();
  await go("/you");
  expect(again).toHaveBeenCalledTimes(1);
});

test("a release that landed while the app was away is taken on as soon as it arrives on return", async () => {
  const { again } = await open();
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  served = "new";
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  await settled();
  expect(again).toHaveBeenCalledTimes(1);
});

test("if the first check on return fails, the notices reconnecting still take the newer version on for that return", async () => {
  const worker = new Worker();
  const base = worker.update.bind(worker);
  let fail = false;
  worker.update = async () => {
    if (fail) { fail = false; throw new Error("offline"); }
    return base();
  };
  const { again, live } = await open("/", worker);
  live.set(true);
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  live.set(false);
  served = "new";
  fail = true;
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  await settled();
  expect(again).not.toHaveBeenCalled();
  live.set(true);
  await settled();
  expect(again).toHaveBeenCalledTimes(1);
});

/** A worker whose install waits until `finish` is called, so events during a return can be tested. */
function pendingWorker() {
  let finish = () => {};
  const worker = new Worker();
  worker.update = async () => {
    asked++;
    if (kept.has(`app-${served}`)) return;
    const coming = (worker.installing = new EventTarget());
    worker.dispatchEvent(new Event("updatefound"));
    kept.set(`app-${served}`, "");
    await new Promise<void>((go) => { finish = go; });
    kept.set(`app-${served}`, page(served));
    worker.installing = null;
    coming.dispatchEvent(new Event("statechange"));
  };
  return { worker, finish: () => finish() };
}

test.each(["pointerdown", "keydown", "scroll", "hide", "navigate"] as const)("a page interrupted by %s after returning waits for the next stop", async (kind) => {
  const { worker, finish } = pendingWorker();
  const { again, go } = await open("/", worker);
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  served = "new";
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  if (kind === "hide") {
    hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
  } else if (kind === "navigate") {
    await go("/you");
  } else {
    window.dispatchEvent(new Event(kind));
  }
  finish();
  await settled();
  expect(again).not.toHaveBeenCalled();
  hidden = false;
  await go(kind === "navigate" ? "/" : "/you");
  expect(again).toHaveBeenCalledTimes(1);
});

test("returning from a file picker or on the way in does not reload when a release arrives during that return", async () => {
  const { worker, finish } = pendingWorker();
  const { again, go } = await open("/", worker);
  const file = document.body.appendChild(Object.assign(document.createElement("input"), { type: "file" }));
  file.click();
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  served = "new";
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  file.dispatchEvent(new Event("change", { bubbles: true }));
  finish();
  await settled();
  expect(again).not.toHaveBeenCalled();
  await go("/you");
  expect(again).toHaveBeenCalledTimes(1);
});

test("a return on sign-in whose update finishes after leaving sign-in does not reload", async () => {
  const { worker, finish } = pendingWorker();
  const { again, go } = await open("/sign-in", worker);
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  served = "new";
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  await go("/");
  finish();
  await settled();
  expect(again).not.toHaveBeenCalled();
});

test("an idle conversation sheet on a phone does not hold a newer version back, carries the sheet across a return reload, and still waits for words, a playing voice note or another dialog", async () => {
  const { again, go, release } = await open();
  const { keptTalk } = await import("./newer");
  const convo = document.body.appendChild(Object.assign(document.createElement("div"), { className: "convo" }));
  convo.setAttribute("role", "dialog");
  const field = convo.appendChild(document.createElement("textarea"));
  await release();
  // Words in the conversation or another dialog over it still wait.
  field.value = "Draft";
  back();
  expect(again).not.toHaveBeenCalled();
  field.value = "";
  const modal = document.body.appendChild(document.createElement("div"));
  modal.setAttribute("role", "dialog");
  back();
  expect(again).not.toHaveBeenCalled();
  modal.remove();
  // Navigating away from the open sheet reloads without asking to reopen it.
  await go("/you");
  expect([again.mock.calls.length, keptTalk()]).toEqual([1, false]);
  // Returning to the open sheet reloads and records that it was open.
  sessionStorage.clear();
  back();
  expect([again.mock.calls.length, keptTalk(), keptTalk()]).toEqual([2, true, false]);
});

test("a playing voice note counts as something only this page has", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const { act, createElement } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const [{ anyOnlyHere }, { Sound }] = await Promise.all([import("./onlyHere"), import("../conversation/Sound")]);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await act(async () => root.render(createElement(Sound, { url: "/v1/files/blobs/a", name: "Voice note" })));
  const audio = host.querySelector("audio")!;
  expect(anyOnlyHere()).toBe(false);
  await act(async () => void audio.dispatchEvent(new Event("play")));
  expect(anyOnlyHere()).toBe(true);
  await act(async () => void audio.dispatchEvent(new Event("pause")));
  expect(anyOnlyHere()).toBe(false);
  await act(async () => void audio.dispatchEvent(new Event("play")));
  expect(anyOnlyHere()).toBe(true);
  await act(async () => root.unmount());
  expect(anyOnlyHere()).toBe(false);
});
