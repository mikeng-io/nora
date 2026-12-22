import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const went = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => went }));

import { talk } from "../conversation/state";
import { Places } from "./Places";

let root: Root, at: HTMLElement;
const show = (path: string, manages = false) => act(async () => root.render(<Places path={path} manages={manages} />));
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
  expect(rows().map((r) => r.textContent)).toEqual(["Threads", "Circle", "Graph", "Music", "Documents", "You", "Settings", "Nora"]);
  expect([...at.querySelectorAll("[role=menuitem] [aria-current=page]")].map((e) => e.textContent)).toEqual(["Circle"]);
  await show("/people/mei", true);
  expect(row("Manage")).toBeTruthy();
});

test("a place is gone to, and Nora opens over the page that is there", async () => {
  await show("/");
  await act(async () => button().click());
  await act(async () => row("Music").click());
  expect(went.mock.calls[0]![0]).toMatchObject({ to: "/music" });
  await act(async () => button().click());
  await act(async () => row("Nora").click());
  expect([talk.open.get(), went.mock.calls.length]).toEqual([true, 1]);
});

test("a finger lifted from a row presses nothing that lay under it, and the button itself still opens", async () => {
  await show("/");
  await act(async () => button().click());
  expect([lift(row("You")), lift(button())]).toEqual([true, false]);
});
