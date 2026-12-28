import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "./api/cache";
import { talk } from "./conversation/state";
import { priceName } from "./panel/names";
import { router } from "./router";
import { onceDone } from "./testWait";

let box: HTMLElement, root: Root;
/** Drawing a page can take a busy machine more than the second that is waited by itself. */
const SLOW = { timeout: 10_000 };
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("the tab follows the portal's own addresses, and an unknown one is not called after a place", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const lost = "There is no page here · Nora";
  for (const [to, name] of [["/privacy", "Privacy · Nora"], ["/nowhere", lost], ["/settings", "Settings · Nora"], ["/api", "Nora's API · Nora"], ["/documents/a/b", lost], ["/nora", "Nora"], ["/health", "Health · Nora"], ["/pictures", "Pictures · Nora"], ["/settings/more", lost], ["/terms", "Terms · Nora"]]) {
    await act(async () => void (await router.navigate({ to: to as never })));
    await vi.waitFor(() => onceDone(() => expect([to, document.title]).toEqual([to, name])), SLOW);
  }
  // Whatever page is open, the menu marks what is wrong with her, and only where that is told.
  await act(async () => void (await router.navigate({ to: "/nora" })));
  await vi.waitFor(() => onceDone(() => expect([...document.querySelectorAll(".lamp")].map((m) => m.parentElement!.getAttribute("href"))).toEqual(["/health"])), SLOW);
  // Once recognition has answered on a prior page, the next page opens with the faces region after its heading, not before it.
  await act(async () => void (await router.navigate({ to: "/settings" })));
  await vi.waitFor(() => onceDone(() => {
    const h1 = box.querySelector("main h1"), ask = box.querySelector<HTMLElement>("main section.faceask");
    expect([h1?.textContent, !!ask, ask?.getAttribute("aria-labelledby"), !!(h1 && ask && (h1.compareDocumentPosition(ask) & Node.DOCUMENT_POSITION_FOLLOWING))]).toEqual(["Settings", true, "faces-title", true]);
  }), SLOW);
}, 60_000);

test("an address of the portal before this one leads on, and one that never was is said inside the frame", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  for (const [to, now, title] of [["/zh-Hant/downloads", "/documents?tab=files", "Documents"], ["/en/account", "/you", "Ines"], ["/artifacts/file-view", "/files/file-view", "the-view-from-the-ridge.png"], ["/status", "/health", "Health"], ["/en/status?over=files", "/health?over=files", "Health"], ["/zh-Hant/nowhere", "/nowhere", "There is no page here"], ["/manage?view=rooms", "/panel/rooms", "Groups and rooms"], ["/panel/overview", "/panel/overview", "There is no page here"], ["/settings/more", "/settings/more", "There is no page here"]] as const) {
    await act(async () => void (await router.navigate({ to: to as never })));
    await vi.waitFor(() => onceDone(() => expect([location.pathname + location.search, box.querySelector(".frame main h1")?.textContent, box.querySelectorAll("main").length]).toEqual([now, title, 1])), SLOW);
  }
  await act(async () => void (await router.navigate({ to: "/approve" })));
  await vi.waitFor(() => onceDone(() => expect([box.querySelectorAll("main").length, box.querySelector("main h1")?.textContent]).toEqual([1, "Let the nora command line act for you?"])), SLOW);
}, 60_000);

test("a price has an address under its own collection, is a page of Usage, and where it stood before leads on", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  for (const [to, now] of [["/panel/usage/talker-large", "/panel/prices/talker-large"], ["/panel/usage/maker%2FModel-4.1", `/panel/prices/${priceName("maker/Model-4.1")}`], ["/panel/prices", "/panel/usage"], ["/panel/prices/talker-large", "/panel/prices/talker-large"]] as const) {
    await act(async () => void (await router.navigate({ to: to as never })));
    await vi.waitFor(() => onceDone(() => expect([location.pathname, box.querySelector(".cp-menu [aria-current]")?.textContent]).toEqual([now, "Usage"])), SLOW);
  }
  await vi.waitFor(() => onceDone(() => expect(box.querySelector("main h1")?.textContent).toBe("talker-large")), SLOW);
}, 60_000);

test("a page turned to in a table of Usage is a step within it, and the way back from a price leads to the month as it was chosen", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const here = () => location.pathname + location.search, list = "/panel/usage?month=2026-11&split=day";
  const sees = (is: () => void) => vi.waitFor(() => onceDone(is), SLOW), press = (el: Element | null | undefined) => act(async () => (el as HTMLElement).click());
  const place = () => box.querySelector(".dt-pages span")?.textContent, price = () => box.querySelector<HTMLAnchorElement>('main a[href="/panel/prices/talker-large"]');
  await act(async () => void (await router.navigate({ to: list as never })));
  await sees(() => expect(place()).toBe("1 to 25 of 30"));
  await press([...box.querySelectorAll(".dt-pages button")].find((b) => b.textContent === "Next"));
  await sees(() => expect([place(), here()]).toEqual(["26 to 30 of 30", `${list}&page=2`]));
  await act(async () => { const came = new Promise((went) => addEventListener("popstate", went, { once: true })); history.back(); await came; });
  await sees(() => expect([place(), here()]).toEqual(["1 to 25 of 30", list]));
  await press(price());
  await sees(() => expect(here()).toBe("/panel/prices/talker-large"));
  await press(box.querySelector("main .cp-back-to"));
  await sees(() => expect(here()).toBe(list));
}, 60_000);

test("a page that somebody opened takes the focus to its heading, and one that only puts its address right leaves them where they are", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const go = (to: "/settings" | "/health" | "/you", replace = false) => act(async () => void (await router.navigate({ to, replace })));
  const at = () => [location.pathname, document.activeElement?.tagName, document.activeElement?.textContent];
  await go("/settings");
  await vi.waitFor(() => onceDone(() => expect(at()).toEqual(["/settings", "H1", "Settings"])), SLOW);
  const entry = box.querySelector<HTMLElement>(".rail a")!;
  entry.focus();
  await go("/health");
  await vi.waitFor(() => onceDone(() => expect(at()).toEqual(["/health", "H1", "Health"])), SLOW);
  entry.focus();
  await go("/you", true);
  await vi.waitFor(() => onceDone(() => expect(box.querySelector("main h1")?.textContent).toBe("Ines")), SLOW);
  expect(document.activeElement).toBe(entry);
  // The first stop of the whole page goes past the menu.
  const skip = box.querySelector<HTMLElement>("button, a")!;
  expect(skip.textContent).toBe("Skip to the page");
  await act(async () => skip.click());
  expect(at()).toEqual(["/you", "H1", "Ines"]);
}, 60_000);

test("the control panel has a menu of its own, opens with the conversation closed, and takes the focus to its heading", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const rail = () => box.querySelector(".rail")!.textContent!, go = (to: string) => act(async () => void (await router.navigate({ to: to as never })));
  await go("/settings");
  await vi.waitFor(() => onceDone(() => expect(rail()).toContain("Threads")), SLOW);
  await act(async () => talk.open.set(true));
  await go("/panel/usage");
  await vi.waitFor(() => onceDone(() => expect([document.activeElement?.tagName, document.activeElement?.textContent, document.title, talk.open.get(), rail().includes("Threads"), rail().includes("Back to the web app")]).toEqual(["H1", "Usage", "Usage · Nora", false, false, true])), SLOW);
  await go("/settings");
  await vi.waitFor(() => onceDone(() => expect(rail()).toContain("Threads")), SLOW);
}, 60_000);

test("at a desk a person opens on the board at their own address, which stands as it is, and the old one leads there", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const go = (to: string) => act(async () => void (await router.navigate({ to: to as never })));
  const soul = (name: string) => [...box.querySelectorAll(".soul")].find((r) => r.querySelector("b")?.textContent === name)!;
  const opened = () => [...box.querySelectorAll(".soul [aria-expanded=true]")].map((b) => b.closest(".soul")!.querySelector("b")!.textContent);
  await go("/panel/people");
  await vi.waitFor(() => onceDone(() => expect(soul("Ada")).toBeDefined()), SLOW);
  const board = box.querySelector("table")!;
  await act(async () => soul("Ada").querySelector("button")!.click());
  await vi.waitFor(() => onceDone(() => expect([location.pathname + location.search, opened()]).toEqual(["/panel/people/person-ada", ["Ada"]])), SLOW);
  // The same board, not one drawn anew: what was scrolled to and folded open stays.
  expect(box.querySelector("table")).toBe(board);
  await act(async () => soul("Ada").querySelector("button")!.click());
  await vi.waitFor(() => onceDone(() => expect([location.pathname + location.search, opened()]).toEqual(["/panel/people", []])), SLOW);
  await go("/panel/people?who=person-theo");
  await vi.waitFor(() => onceDone(() => expect([location.pathname + location.search, opened()]).toEqual(["/panel/people/person-theo", ["Theo"]])), SLOW);
}, 60_000);

test("what a page does not take from its address never reaches it", async () => {
  for (const [to, name] of [["/?unit=5", "unit"], ["/music?unit=5", "unit"], ["/circle?at=5", "at"], ["/graph?row=5", "row"], ["/documents?tab=x", "tab"], ["/documents/doc-hill?version=x", "version"], ["/documents/doc-hill?slide=x", "slide"], ["/you?view=x", "view"]] as const) {
    const matches = router.matchRoutes(router.parseLocation({ href: to, pathname: to.split("?")[0]!, search: `?${to.split("?")[1]}`, hash: "", state: {} as never }));
    expect([to, (matches.at(-1)!.search as Record<string, unknown>)[name]]).toEqual([to, undefined]);
  }
  // Each names what it takes also when it holds nothing, or the router would lay the address as it came over it.
  const taking = Object.values(router.routesById).flatMap(({ id, options }) => (typeof options.validateSearch === "function" ? [[id, options.validateSearch as (s: object) => object] as const] : []));
  expect(taking.length).toBeGreaterThan(8);
  expect(taking.filter(([, take]) => !Object.keys(take({})).length).map(([id]) => id)).toEqual([]);
});

test("the side of You that is open is in its address, and one that does not exist is what she believes", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const at = () => [router.state.location.searchStr, box.querySelector(".sides [role=tab][aria-selected=true]")?.textContent];
  /** Tab comes to the open side alone, also where it was the address that opened it. */
  const stops = () => [...box.querySelectorAll<HTMLElement>(".sides [role=tab]")].filter((r) => r.tabIndex === 0).map((r) => r.textContent);
  for (const [view, side, kept] of [["control", "Yours to control", "?view=control"], ["else", "What she believes", ""]]) {
    await act(async () => void (await router.navigate({ to: "/you", search: { view } as never })));
    await vi.waitFor(() => onceDone(() => expect([at(), stops()]).toEqual([[kept, side], [side]])));
  }
  await act(async () => [...box.querySelectorAll<HTMLElement>(".sides [role=tab]")].find((r) => r.textContent === "Yours to control")!.click());
  await vi.waitFor(() => onceDone(() => expect(at()).toEqual(["?view=control", "Yours to control"])));
  // An arrow opens the other side by itself.
  await act(async () => { const open = box.querySelector<HTMLElement>(".sides [aria-selected=true]")!; open.focus(); open.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true })); });
  await vi.waitFor(() => onceDone(() => expect(at()).toEqual(["", "What she believes"])));
});

test("the row about signing out leads to where one can", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: "/settings" })));
  const row = () => [...box.querySelectorAll<HTMLElement>(".row1")].find((r) => r.textContent!.startsWith("Signing out"))?.querySelector("a");
  await vi.waitFor(() => onceDone(() => expect(row()).toBeTruthy()), SLOW);
  await act(async () => row()!.click());
  await vi.waitFor(async () => {
    await act(async () => {});
    const leave = [...box.querySelectorAll("button")].find((b) => b.textContent === "Sign out");
    expect([router.state.location.searchStr, !!leave && !leave.closest("[hidden]")]).toEqual(["?view=control", true]);
  }, SLOW);
}, 60_000);

test("whoever narrows the pictures stays where they are, and a name on an opened one leads to the top of another wall", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const put = vi.fn(), go = async (search: object, from: number) => { vi.stubGlobal("scrollY", from); await act(async () => void (await router.navigate({ to: "/pictures", search }))); await vi.waitFor(() => onceDone(() => expect(router.state.status).toBe("idle"))); return put.mock.lastCall?.[1]; };
  vi.stubGlobal("scrollTo", put);
  await go({}, 0);
  expect(await go({ person: "a" }, 120)).toBe(120);
  expect(await go({ person: "a", open: "x" }, 900)).toBe(900);
  expect(await go({ person: "b" }, 900)).toBe(0);
  // Back from there the wall that was left is where it was, and the next name leads to the top again.
  expect([await go({ person: "a", open: "x" }, 40), await go({ person: "a" }, 900), await go({ person: "a", open: "y" }, 900)]).toEqual([900, 900, 900]);
  expect(await go({ person: "b" }, 900)).toBe(0);
});

// These are the last, for the second copy of the page that each opens takes over what tells whether anything may be read.
test("a request that nobody made is never put to anybody: without the sample its address is one there is no page at", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  const [real, { newCache: cache }] = await Promise.all([import("./router"), import("./api/cache")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={cache()}><RouterProvider router={real.router} /></QueryClientProvider>));
  await act(async () => void (await real.router.navigate({ to: "/approve" })));
  await vi.waitFor(() => onceDone(() => expect(box.querySelector("h1")?.textContent).toBe("There is no page here")), SLOW);
  expect([box.textContent!.includes("command line"), document.title]).toEqual([false, "There is no page here · Nora"]);
  vi.unstubAllEnvs();
  vi.resetModules();
}, 60_000);

test("a page that was left before the app was loaded anew is gone back to where it was left, which only the browser's step knows by then", async () => {
  history.pushState({ place: 1_400 }, "", "/privacy");
  history.pushState(null, "", "/terms");
  const put = vi.fn();
  vi.stubGlobal("scrollTo", put);
  vi.stubGlobal("ResizeObserver", class { constructor(private readonly tell: () => void) {} observe(on: Element) { if (on === document.body) this.tell(); } unobserve() {} disconnect() {} });
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockReturnValue(5_000);
  vi.resetModules();
  const [anew, { newCache: cache }] = await Promise.all([import("./router"), import("./api/cache")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={cache()}><RouterProvider router={anew.router} /></QueryClientProvider>));
  await act(async () => { const gone = new Promise((went) => addEventListener("popstate", went, { once: true })); history.back(); await gone; });
  await vi.waitFor(() => onceDone(() => expect([location.pathname, put.mock.calls.at(-1)]).toEqual(["/privacy", [0, 1_400]])), SLOW);
  vi.restoreAllMocks();
}, 60_000);
