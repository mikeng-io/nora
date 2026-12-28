import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const { went, readied, history } = vi.hoisted(() => ({ went: vi.fn(), readied: vi.fn(), history: { location: { href: "/", state: { __TSR_index: 1 } } } }));
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => went, useRouter: () => ({ preloadRoute: readied, history }) }));

import { q } from "../api/queries";
import { ok, page } from "../api/sample/common";
import { talk } from "../conversation/state";
import { onceDone } from "../testWait";
import { Places } from "./Places";

let root: Root, at: HTMLElement;
const client = new QueryClient();
const show = (path: string, manages = false) => act(async () => root.render(<QueryClientProvider client={client}><Places path={path} manages={manages} /></QueryClientProvider>));
const button = () => at.querySelector<HTMLButtonElement>("[aria-haspopup=menu]")!;
const rows = () => [...at.querySelectorAll<HTMLElement>("[role=menuitem]")];
const row = (name: string) => rows().find((r) => r.textContent === name)!;
const lift = (on: Element) => { const e = new Event("touchend", { bubbles: true, cancelable: true }); on.dispatchEvent(e); return e.defaultPrevented; };

/** What React does with it is done before the next frame, as after a real tap. */
const choose = (name: string) => act(() => row(name).click());
const card = () => at.querySelector("[role=menu]");
const arrived = (times: number) => vi.waitFor(() => onceDone(() => expect(went).toHaveBeenCalledTimes(times)), { timeout: 5_000 });

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  at = document.body.appendChild(document.createElement("div"));
  root = createRoot(at);
  talk.open.set(false);
  went.mockClear();
  readied.mockClear();
  history.location = { href: "/", state: { __TSR_index: 1 } };
});
afterEach(async () => { await act(async () => root.unmount()); at.remove(); vi.unstubAllGlobals(); });

test("the button lists every place the person may go to, says which one is open, and Nora comes last", async () => {
  await show("/people/mei");
  await act(async () => button().click());
  expect(rows().map((r) => r.textContent)).toEqual(["Threads", "Circle (open now)", "Graph", "Music", "Documents", "You", "Status", "Settings", "Nora"]);
  expect(rows().filter((r) => r.textContent!.includes("open now")).map((r) => r.textContent)).toEqual(["Circle (open now)"]);
  await show("/pictures");
  expect(rows().filter((r) => r.textContent!.includes("open now")).map((r) => r.textContent)).toEqual(["Circle (open now)"]);
  await show("/people/mei", true);
  expect(row("Control panel")).toBeTruthy();
});

test("a place is gone to, and Nora opens over the page that is there", async () => {
  await show("/");
  await act(async () => button().click());
  choose("Music");
  await arrived(1);
  await act(async () => button().click());
  choose("Settings");
  await arrived(2);
  expect(went.mock.calls.map(([to]) => (to as { to: string }).to)).toEqual(["/music", "/settings"]);
  await act(async () => button().click());
  await act(async () => row("Nora").click());
  expect([talk.open.get(), went.mock.calls.length]).toEqual([true, 2]);
});

test("the page changes once the menu has closed, for drawing it would hold the menu still, and is made ready meanwhile", async () => {
  let there: Element | null | undefined;
  went.mockImplementationOnce(() => { there = card(); });
  await show("/");
  await act(async () => button().click());
  choose("Circle");
  expect([readied.mock.calls, went.mock.calls.length, card() !== null]).toEqual([[[{ to: "/circle" }]], 0, true]);
  await arrived(1);
  expect(there).toBeNull();
  // The style sheet gives the button a layer of its own for this kind of change.
  expect(went.mock.calls[0]).toEqual([{ to: "/circle", viewTransition: { types: ["menu"] } }]);
});

test("the page changes as soon as the menu has faded, although the library keeps it a while longer", async () => {
  let there: Element | null | undefined;
  went.mockImplementationOnce(() => { there = card(); });
  await show("/");
  await act(async () => button().click());
  choose("Circle");
  const fading = card() as HTMLElement;
  fading.style.opacity = "0";
  await arrived(1);
  expect(there).toBe(fading);
});

test("a place that was chosen is gone to although the menu is opened anew, or goes with a phone that is turned", async () => {
  await show("/");
  await act(async () => button().click());
  choose("Circle");
  await act(async () => button().click());
  await arrived(1);
  choose("Music");
  await act(async () => root.render(null));
  await arrived(2);
});

test("whoever goes back before the menu has closed is not sent on", async () => {
  await show("/status");
  await act(async () => button().click());
  choose("Circle");
  history.location = { href: "/before", state: { __TSR_index: 0 } };
  await vi.waitFor(() => onceDone(() => expect(card()).toBeNull()), { timeout: 5_000 });
  await act(() => new Promise<void>((next) => requestAnimationFrame(() => requestAnimationFrame(() => next()))));
  expect(went).not.toHaveBeenCalled();
});

test("a page that puts its own address right meanwhile does not undo the choice", async () => {
  await show("/circle");
  await act(async () => button().click());
  choose("Status");
  history.location = { href: "/circle?who=mei", state: { __TSR_index: 1 } };
  await arrived(1);
});

test("a finger lifted from a row presses nothing that lay under it, and the button itself still opens", async () => {
  await show("/");
  await act(async () => button().click());
  expect([lift(row("You")), lift(button())]).toEqual([true, false]);
});

test("the row of the status page has the mark of what is wrong", async () => {
  client.setQueryDefaults(q.health.queryKey, { enabled: false });
  client.setQueryData(q.health.queryKey, ok(page([{ id: "files", state: "degraded", reason: null, since: null, last_event_at: null, first_recorded_at: null }, { id: "model", state: "ok", reason: null, since: null, last_event_at: null, first_recorded_at: null }], "id")) as never);
  await show("/");
  await act(async () => button().click());
  expect(rows().flatMap((r) => [...r.querySelectorAll(".lamp")].map((m) => [r.textContent, m.getAttribute("aria-label")]))).toEqual([["Status", "File storage is slow."]]);
  client.clear();
});

test("the other agents that run here stand last among the rows, each in a tab of its own, for whoever manages something of the whole of this one", async () => {
  const { resourceList } = await import("../api/sample/manage"), all = resourceList(), opens = vi.spyOn(window, "open").mockReturnValue(null), named = () => rows().map((r) => r.textContent).slice(-3);
  client.setQueryData(q.places.queryKey, all as never);
  client.setQueryData(q.others.queryKey, ok((await import("../api/sample/panel")).instances()));
  await show("/", true);
  await act(async () => button().click());
  expect(named()).toEqual(["Settings", "Fern opens in a new tab", "Nora"]);
  await act(async () => row("Fern opens in a new tab").click());
  expect(opens.mock.calls).toEqual([["https://fern.example/", "_blank", "noopener"]]);
  // What is kept of them is shown to nobody else.
  await act(async () => { client.setQueryData(q.places.queryKey, { ...all, payload: { ...all.payload!, items: all.payload!.items.filter((x) => x.kind !== "instance") } } as never); await new Promise((r) => setTimeout(r)); });  // Drawn anew a moment later.
  await act(async () => button().click());
  expect(named()).toEqual(["Status", "Settings", "Nora"]);
  client.clear();
  opens.mockRestore();
});
