import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api } from "../api/client";
import type { Done } from "../api/proposed";
import { ProofAsked, withProof } from "./proof";
import { present, session } from "./session";

vi.mock("glisse", () => ({
  SegmentedControl: () => null,
  Modal: ({ open, title, children }: { open: boolean; title: string; children: ReactNode }) => (open ? <div role="dialog"><h2>{title}</h2>{children}</div> : null),
}));

const THEM = { person: { id: "person-you", name: "Ines" }, operator: false };
let root: Root, box: HTMLElement, who: () => Promise<string>;
beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.spyOn(api, "GET").mockImplementation((async () => {
    const id = await who();
    return { data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: [{ id, name: "Ines", self: true }] } }, response: new Response() };
  }) as never);
  present(THEM);
  root = createRoot((box = document.createElement("div")));
  await act(async () => root.render(<ProofAsked />));
});
afterEach(async () => { await act(async () => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const press = (name: string) => act(async () => [...box.querySelectorAll("button")].find((b) => b.textContent === name)!.click());
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 8_000 });
/** Something that is done once it is proved, and how it ended. */
async function ask() {
  const asked = { times: 0, end: null as Done | null };
  await act(async () => { void withProof(async () => (asked.times++ ? { outcome: "complete" } : { outcome: "denied", reason: "needs_proof", step: "second_factor" })).then((end) => { asked.end = end; }); });
  return asked;
}

test("a passkey of somebody else ends the page, and nothing is done", async () => {
  who = async () => "person-other";
  const asked = await ask();
  await press("Use your passkey");
  await sees(() => expect(asked.end).toEqual({ outcome: "denied", reason: "left" }));
  expect([asked.times, session.get().person]).toEqual([1, null]);
});

test("one answer that got lost does not cost the page", async () => {
  let tries = 0;
  who = async () => { if (!tries++) throw new Error("no answer"); return "person-you"; };
  const asked = await ask();
  await press("Use your passkey");
  await sees(() => expect(asked.end).toEqual({ outcome: "complete" }));
  expect([tries, session.get()]).toMatchObject([2, { person: "person-you", sure: true }]);
});

test("where Nora stays silent the page is nobody's, and only the same person is told that nothing was done", async () => {
  who = async () => { throw new Error("no answer"); };
  const asked = await ask();
  await press("Use your passkey");
  await sees(() => expect(asked.end).toEqual({ outcome: "denied", reason: "left" }));
  expect([asked.times, session.get().person, box.querySelector("[role=dialog]")]).toEqual([1, null, null]);
  await act(async () => present({ ...THEM, person: { id: "person-other", name: "Theo" } }));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  await act(async () => present(THEM));
  expect(box.querySelector("[role=dialog]")?.textContent).toContain("Nora could not check who you are");
  await press("OK");
  expect(box.querySelector("[role=dialog]")).toBeNull();
});

test("the question can be left at every step", async () => {
  who = async () => "person-you";
  const asked = await ask();
  await press("Leave it as it is");
  await sees(() => expect(asked.end).toEqual({ outcome: "denied", reason: "left" }));
  const again: { end: Done | null } = { end: null };
  await act(async () => { void withProof(async () => ({ outcome: "denied", reason: "needs_proof", step: "sign_in" })).then((end) => { again.end = end; }); });
  await act(async () => {
    const field = box.querySelector<HTMLInputElement>("#acct")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "+85200000000");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  // Whoever is asked here is signed in already.
  expect(box.textContent).not.toContain("You stay signed in");
  await press("Leave it as it is");
  await sees(() => expect(again.end).toEqual({ outcome: "denied", reason: "left" }));
});
