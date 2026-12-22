import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { proposed } from "../api/proposed";
import { people } from "../api/sample/common";
import { useLiveChanges } from "../shell/live";
import { present } from "../shell/session";
import { CardView } from "./CardView";

let box: HTMLElement, root: Root;
const compared = (...options: object[]) => ({ blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Compare", props: { offer: "offer-dinner", options } }] } });
async function open(spec: unknown) {
  const Live = () => { useLiveChanges(); return <CardView spec={spec} blobs={[]} />; };
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={new QueryClient()}><Live /></QueryClientProvider>));
}
const shows = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 2_000 });
const buttons = () => [...box.querySelectorAll("button")].map((b) => [b.getAttribute("aria-label"), b.textContent, b.getAttribute("aria-pressed"), b.disabled]);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  present({ person: people.you, may_manage: false, operator: false });
  box = document.createElement("div");
});
afterEach(async () => { await act(async () => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test("an offer's options are compared by its own names and taken there, whatever the card says of them", async () => {
  await open(compared({ id: "kiln", best: true, facts: [{ label: "Seats", value: "Eight" }] }, { id: "nowhere", facts: [{ label: "Seats", value: "None" }] }));
  await shows(() => expect(buttons()).toEqual([["Take Harbour Lane", "Take this", "false", false], ["Take Kiln Street", "Take this", "false", false]]));
  expect([...box.querySelectorAll("li")].map((li) => [li.querySelector("b")?.textContent, li.hasAttribute("data-best"), li.textContent!.includes("Eight")])).toEqual([["Harbour Lane", false, false], ["Kiln Street", true, true]]);
  expect(box.textContent).not.toContain("None");
  await act(async () => box.querySelectorAll("button")[1]!.click());
  await shows(() => expect(buttons().map((b) => b[2])).toEqual(["false", "true"]));
});

test("a closed offer takes nothing more, and says so", async () => {
  const offer = (await proposed.offer("offer-dinner")).payload!;
  vi.spyOn(proposed, "offer").mockResolvedValue({ outcome: "ok", when: "2020-01-01T00:00:00Z", payload: { ...offer, open_until: "2020-01-01T00:00:00Z" } });
  await open(compared());
  await shows(() => expect(buttons().map((b) => b[3])).toEqual([true, true]));
  expect(box.textContent).toContain("closed");
});
