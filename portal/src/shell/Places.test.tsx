import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const went = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => went }));

import { q } from "../api/queries";
import { ok, page } from "../api/sample/common";
import { talk } from "../conversation/state";
import { Places } from "./Places";

let root: Root, at: HTMLElement;
const client = new QueryClient();
const show = (path: string, manages = false) => act(async () => root.render(<QueryClientProvider client={client}><Places path={path} manages={manages} /></QueryClientProvider>));
const button = () => at.querySelector<HTMLButtonElement>("[aria-haspopup=menu]")!;
const rows = () => [...at.querySelectorAll<HTMLElement>("[role=menuitem]")];
const row = (name: string) => rows().find((r) => r.textContent === name)!;
const lift = (on: Element) => { const e = new Event("touchend", { bubbles: true, cancelable: true }); on.dispatchEvent(e); return e.defaultPrevented; };

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  at = document.body.appendChild(document.createElement("div"));
  root = createRoot(at);
  talk.open.set(false);
  went.mockClear();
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
  expect(row("Manage")).toBeTruthy();
});

test("a place is gone to, and Nora opens over the page that is there", async () => {
  await show("/");
  await act(async () => button().click());
  await act(async () => row("Music").click());
  await act(async () => button().click());
  await act(async () => row("Settings").click());
  expect(went.mock.calls.map(([to]) => (to as { to: string }).to)).toEqual(["/music", "/settings"]);
  await act(async () => button().click());
  await act(async () => row("Nora").click());
  expect([talk.open.get(), went.mock.calls.length]).toEqual([true, 2]);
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
