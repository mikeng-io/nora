import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Unavailable, Unserved } from "../api/client";
import { proposed } from "../api/proposed";
import { people } from "../api/sample/common";
import { announce } from "../api/sample/state";
import { useLiveChanges } from "../shell/live";
import { present } from "../shell/session";
import { CardView } from "./CardView";

let box: HTMLElement, root: Root;
const compared = (...options: object[]) => ({ blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Compare", props: { offer: "offer-dinner", options } }] } });
async function open(spec: unknown) {
  const Live = () => { useLiveChanges(); return <CardView spec={spec} blobs={[]} message="m1" />; };
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Live /></QueryClientProvider>));
}
const shows = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 2_000 });
const buttons = () => [...box.querySelectorAll("button")].map((b) => [b.getAttribute("aria-label"), b.textContent, b.getAttribute("aria-pressed"), b.disabled]);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  present({ person: people.you, operator: false });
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

const DRAFT = { id: "d", room: "Sunday hikers", said_as: "Ines", text: "I'll be late.", open_until: "2999-01-01T09:00:00Z", state: "waiting", reason: null } as const;
const drafted = (more: object) => vi.spyOn(proposed, "draft").mockResolvedValue({ outcome: "ok", when: "2026-12-20T09:00:00Z", payload: { ...DRAFT, ...more } });
const draftCard = { blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Draft", props: { id: "d" } }] } };

test("a draft shows the words as the room will hear them, and once they were approved it takes no second yes", async () => {
  const draft = drafted({});
  vi.spyOn(proposed, "approveDraft").mockImplementation(async () => { draft.mockResolvedValue({ outcome: "ok", when: "2026-12-20T09:00:00Z", payload: { ...DRAFT, state: "approved" } }); announce("conversation"); await vi.waitFor(() => expect(box.textContent).toContain("On its way")); return { outcome: "complete" }; });
  document.body.append(box);
  await open(draftCard);
  await shows(() => expect(box.querySelector("blockquote")?.textContent).toBe("Ines: I'll be late."));
  await act(async () => { box.querySelector("button")!.focus(); box.querySelector("button")!.click(); });
  await shows(() => expect([box.querySelector("[role=status]")!.textContent, box.querySelector("button")]).toEqual(["On its way", null]));
  expect(document.activeElement).toBe(box.querySelector("[role=status]"));
  box.remove();
});

test.each([
  [{ state: "uncertain" }, "This may have arrived. Nora won't send it a second time."],
  [{ state: "sent" }, "Sent"],
  [{ state: "lapsed", reason: "replaced" }, "Newer words took its place, so it was not sent."],
  [{ state: "refused", reason: "guard" }, "Nora may not say this there, so it was not sent."],
  [{ open_until: "2020-01-01T09:00:00Z" }, "Its time passed, so it was not sent."],
  [{ text: null }, "Nora can't say these words there."],
  [{ room: null, state: "sent" }, "To a room you can't see now, from you"],
])("a draft that is %o cannot be sent, and says why", async (more, says) => {
  drafted(more);
  await open(draftCard);
  await shows(() => expect(box.textContent).toContain(says));
  expect(box.querySelector("button")).toBeNull();
});

test("of what no route gives yet a card says nothing, and what could not be read it does say", async () => {
  const offer = vi.spyOn(proposed, "offer").mockRejectedValue(new Unserved()), card = { blocks: 1, root: { type: "Card", props: {}, children: [{ type: "Offer", props: { id: "offer-dinner" } }] } };
  await open(card);
  await shows(() => expect(box.querySelector(".card")!.childNodes).toHaveLength(0));
  await act(async () => root.unmount());
  offer.mockRejectedValue(new Unavailable("w"));
  await open(card);
  await shows(() => expect(box.querySelector(".card .note")?.textContent).toContain("The options can't be read right now."));
});
