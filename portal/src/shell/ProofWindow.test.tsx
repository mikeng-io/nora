// The window as the set draws it: how it is left, and where the keyboard is then. What is asked in it is tested in proof.test.tsx.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, useLayoutEffect, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import type { Done } from "../api/proposed";
import { ProofAsked, withProof } from "./proof";

let root: Root, box: HTMLElement, tries: number, end: Done | null, heard: string[];
/** A button that cannot be pressed again while its work goes on, and loses the keyboard by that as in a browser. */
function Page() {
  const [busy, setBusy] = useState(false), it = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => { if (busy) it.current!.blur(); }, [busy]);
  const press = async () => {
    setBusy(true);
    end = await withProof(async (): Promise<Done> => (tries++, { outcome: "denied", reason: "needs_proof", step: "second_factor", steps: ["passkey"] }));
    setBusy(false);
  };
  return <div onKeyDown={(e) => void heard.push(e.key)}><button id="do" ref={it} disabled={busy} onClick={() => void press()}>Do it</button><ProofAsked /></div>;
}
beforeAll(() => import("./ProofWindow"));
beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  [tries, end, heard] = [0, null, []];
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><Page /></QueryClientProvider>));
  await act(async () => { pressed().focus(); pressed().click(); });
  await vi.waitFor(async () => { await act(async () => {}); expect(shown()).not.toBeNull(); });
});
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals(); });
const pressed = () => document.querySelector<HTMLButtonElement>("#do")!, shown = () => document.querySelector("[role=dialog]");
const inside = (name: string) => [...shown()!.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!;
const key = (at: Element, name: string, repeat = false) => { const e = new KeyboardEvent("keydown", { key: name, repeat, bubbles: true, cancelable: true }); at.dispatchEvent(e); return e; };
const back = () => vi.waitFor(async () => { await act(async () => {}); expect([shown(), document.activeElement]).toEqual([null, pressed()]); });

test.each([
  ["Escape", () => void key(inside("Close"), "Escape")],
  ["its cross", () => inside("Close").click()],
  ["its own button", () => inside("Leave it as it is").click()],
])("left by %s nothing goes on, and the keyboard is back on what was pressed", async (_, leave) => {
  await act(async () => leave());
  await back();
  expect([end, tries]).toEqual([{ outcome: "denied", reason: "left" }, 1]);
});

test("the page below hears no key that is pressed in the window, and one still held as it goes presses nothing there", async () => {
  await act(async () => void key(inside("Close"), "k"));
  await act(async () => inside("Leave it as it is").click());
  await back();
  expect([key(pressed(), "Enter", true).defaultPrevented, heard]).toEqual([true, []]);
  dispatchEvent(new KeyboardEvent("keyup", { key: "Enter" }));
  expect(key(pressed(), "Enter", true).defaultPrevented).toBe(false);
});
