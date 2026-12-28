import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

/** A window that can change its width, as every media query sees it. */
function windowOf(width: number) {
  const all = new Set<{ query: string; matches: boolean; heard: Set<() => void> }>();
  const fits = (query: string) => [...query.matchAll(/(min|max)-width: (\d+)px/g)].every(([, side, px]) => (side === "min" ? width >= +px! : width <= +px!)) && query.includes("width");
  vi.stubGlobal("matchMedia", (query: string) => {
    const one = { query, matches: fits(query), heard: new Set<() => void>() };
    all.add(one);
    return { get matches() { return one.matches; }, addEventListener: (_: string, l: () => void) => one.heard.add(l), removeEventListener: (_: string, l: () => void) => one.heard.delete(l) };
  });
  return (to: number) => {
    width = to;
    for (const one of all) if (one.matches !== fits(one.query)) { one.matches = !one.matches; one.heard.forEach((l) => l()); }
  };
}

let root: Root | undefined;
beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  const Watch = class { observe() {} unobserve() {} disconnect() {} };
  vi.stubGlobal("ResizeObserver", Watch);
  vi.stubGlobal("IntersectionObserver", Watch);
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

/** What the device does when the portal is opened on it by someone. */
async function opened(width: number, person = "a") {
  vi.resetModules();
  const resize = windowOf(width);
  const { talk } = await import("./state");
  const { present } = await import("../shell/session");
  present({ person: { id: person, name: "" }, operator: false });
  return { talk, resize };
}

test("until somebody chooses, it begins open only where there is plenty of room, and never over a page", async () => {
  for (const [width, open] of [[1500, true], [1440, true], [1439, false], [1100, false], [820, false], [390, false]] as const) expect([width, (await opened(width)).talk.open.get()]).toEqual([width, open]);
});

test("beside a page it is as its person left it on this device, for them alone, and over a page it is no choice", async () => {
  (await opened(1500)).talk.open.set(false);
  expect((await opened(1500)).talk.open.get()).toBe(false);
  expect((await opened(1500, "b")).talk.open.get()).toBe(true);
  (await opened(1200)).talk.open.set(true);
  expect((await opened(1200)).talk.open.get()).toBe(true);
  const phone = await opened(390);
  expect(phone.talk.open.get()).toBe(false);
  phone.talk.open.set(true);
  phone.talk.open.set(false);
  expect((await opened(1200)).talk.open.get()).toBe(true);
});

test("a window that changes its shape closes it, never opens it, and leaves the choice as it was", async () => {
  const { talk, resize } = await opened(1500);
  resize(820);
  expect(talk.open.get()).toBe(false);
  resize(1500);
  expect(talk.open.get()).toBe(false);
  expect((await opened(1500)).talk.open.get()).toBe(true);
});

/** The whole portal at an address. */
async function portal(width: number, at: string | null) {
  if (at) history.pushState(null, "", at);
  const resize = windowOf(width);
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }, { talk }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("./state")]);
  const el = document.body.appendChild(document.createElement("div"));
  root = createRoot(el);
  await act(async () => root!.render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const until = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 8_000 });
  await until(() => expect(el.querySelector("#say")).toBeTruthy());
  return { el, router, talk, resize, until, address: () => location.pathname + location.search };
}

test("over a page Back closes it and the page stays, and so does its own button without leaving a step behind", async () => {
  const p = await portal(390, "/settings");
  const before = p.router.history.location.state.__TSR_index;
  await act(async () => p.talk.open.set(true));
  expect([p.router.history.location.state.__TSR_index, p.address()]).toEqual([before + 1, "/settings"]);
  await act(async () => p.router.history.back());
  await p.until(() => expect([p.talk.open.get(), p.address()]).toEqual([false, "/settings"]));
  await act(async () => p.talk.open.set(true));
  await act(async () => p.el.querySelector<HTMLButtonElement>("[aria-label='Close the conversation']")!.click());
  await p.until(() => expect([p.talk.open.get(), p.router.history.location.state.__TSR_index]).toEqual([false, before]));
});

test("a step that a reload left behind goes, so the next Back is not lost on it", async () => {
  history.pushState(null, "", "/settings");
  history.pushState({ talk: true, __TSR_index: 1, __TSR_key: "k", key: "k" }, "", "/settings");
  const p = await portal(390, null);
  await p.until(() => expect([p.talk.open.get(), p.router.history.location.state.talk]).toEqual([false, undefined]));
});

test("an update reload carries an open phone sheet across once without adding a second Back step", async () => {
  history.pushState(null, "", "/settings");
  history.pushState({ talk: true, __TSR_index: 1, __TSR_key: "k", key: "k" }, "", "/settings");
  sessionStorage.setItem("nora/newer-talk", "1");
  const p = await portal(390, null);
  await p.until(() => expect([p.talk.open.get(), p.router.history.location.state.talk, sessionStorage.getItem("nora/newer-talk")]).toEqual([true, true, null]));
  await act(async () => p.router.history.back());
  await p.until(() => expect([p.talk.open.get(), p.router.history.location.state.talk]).toEqual([false, undefined]));
});

test("on Circle it stands beside the page from a wider window on, and closes and comes back on the way there and away", async () => {
  const p = await portal(1200, "/settings"), { beside } = await import("./state"), go = (to: "/circle" | "/settings") => act(async () => void p.router.navigate({ to }));
  const stands = () => [p.address(), beside.get(), p.talk.open.get(), p.el.querySelector(".frame")!.className];
  await act(async () => p.talk.open.set(true));
  expect(stands()).toEqual(["/settings", true, true, "frame"]);
  await go("/circle");
  await p.until(() => expect(stands()).toEqual(["/circle", false, false, "frame over solo"]));
  // Open there it lies over the map, Back closes it, and the keyboard goes back to what opened it, which a press gives the focus to.
  await act(async () => { const opener = p.el.querySelector<HTMLElement>(".talk")!; opener.focus(); opener.click(); });
  expect(stands()).toEqual(["/circle", false, true, "frame over sheet"]);
  await act(async () => p.router.history.back());
  await p.until(() => expect(stands()).toEqual(["/circle", false, false, "frame over solo"]));
  await p.until(() => expect(document.activeElement?.className).toContain("talk"));
  await go("/settings");
  await p.until(() => expect(stands()).toEqual(["/settings", true, true, "frame"]));
  await act(async () => p.resize(1280));
  await go("/circle");
  await p.until(() => expect(stands()).toEqual(["/circle", true, true, "frame"]));
});

test("a sheet that comes to stand beside the page leaves no step for Back to lose", async () => {
  const p = await portal(820, "/settings");
  await act(async () => p.talk.open.set(true));
  expect(p.router.history.location.state.talk).toBe(true);
  await act(async () => p.resize(1200));
  await p.until(() => expect([p.router.history.location.state.talk, p.talk.open.get()]).toEqual([undefined, true]));
});

test("her name in its head leads to her page, which it no longer covers, and beside a page it stays", async () => {
  const p = await portal(390, "/settings");
  await act(async () => p.talk.open.set(true));
  await act(async () => p.el.querySelector<HTMLElement>(".chead a")!.click());
  await p.until(() => expect([p.address(), p.talk.open.get()]).toEqual(["/nora", false]));
  await act(async () => { p.resize(1200); p.talk.open.set(true); });
  await act(async () => void p.router.navigate({ to: "/settings" }));
  await p.until(() => expect([p.address(), p.talk.open.get()]).toEqual(["/settings", true]));
});

test("an address with ?talk opens it once and is the page's own again, with what else it said", async () => {
  const p = await portal(390, "/circle?at=now&talk");
  await p.until(() => expect([p.talk.open.get(), p.address()]).toEqual([true, "/circle?at=now"]));
  // The page under it puts its own address right, which is no going away.
  await act(async () => void p.router.navigate({ to: "/circle", search: {}, replace: true }));
  await p.until(() => expect([p.talk.open.get(), p.address()]).toEqual([true, "/circle"]));
  await act(async () => p.router.history.back());
  await p.until(() => expect(p.talk.open.get()).toBe(false));
});

test("beside a page, opening it puts the cursor in the box and closing it goes back to what opens it", async () => {
  const p = await portal(1200, "/settings");
  expect(document.activeElement).toBe(document.body);
  await act(async () => p.el.querySelector<HTMLElement>(".talk")!.click());
  await p.until(() => expect(document.activeElement?.id).toBe("say"));
  await act(async () => p.el.querySelector<HTMLElement>("[aria-label='Close the conversation']")!.click());
  await p.until(() => expect(document.activeElement?.className).toContain("talk"));
});

test("a key that ends a Chinese word does nothing in the jump box, which only puts words into the message, and Escape there leaves the conversation open", async () => {
  const p = await portal(390, "/settings"), { jump } = await import("../shell/Jump"), { unsent } = await import("./unsent");
  await act(async () => { p.talk.open.set(true); jump.set(true); });
  const field = p.el.querySelector<HTMLInputElement>(".jump input")!, press = (key: string, keyCode = 0) => act(async () => void field.dispatchEvent(new KeyboardEvent("keydown", { key, keyCode, bubbles: true, cancelable: true })));
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "nei hou zzq"); field.dispatchEvent(new Event("input", { bubbles: true })); });
  await press("ArrowDown");
  await press("Enter", 229);
  expect([jump.get(), unsent.get().draft]).toEqual([true, ""]);
  await press("Escape");
  expect(p.talk.open.get()).toBe(true);
  await press("Enter");
  expect([jump.get(), unsent.get().draft, unsent.get().waiting]).toEqual([false, "nei hou zzq", []]);
});
