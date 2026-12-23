import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Look } from "../shell/looks";

let root: Root, box: HTMLElement, client: QueryClient;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetModules();
});

type Answer = { outcome: "ok" | "unavailable"; when: string; payload: object | null };
const had: Look = { hue: 204.5, shape: "soft_square", eyes: "look_up", mouth: "big_smile" };
const answer = (look: Look | null): Answer => ({ outcome: "ok", when: new Date().toISOString(), payload: { items: [{ id: "person-you", name: "Ines", self: true, look }, { id: "person-theo", name: "Theo", self: false, look: null }], complete: true, next_cursor: null, order: "" } });

/** One's own picture, with the read of looks answered as told and no notice of anything. */
async function open(looks?: () => Promise<Answer>, reply: () => Promise<"complete" | "rejected" | "lost"> = async () => "complete") {
  vi.stubEnv("VITE_NORA_DATA", "api");
  const { Portrait } = await import("./Portrait");
  const { Avatar, useLooks } = await import("../shell/people");
  const { newCache } = await import("../api/cache");
  const { session } = await import("../shell/session");
  const { q } = await import("../api/queries");
  const sent: Look[] = [], ids: string[] = [], asked = { looks: 0 };
  let stored: Look | null = had;
  vi.stubGlobal("fetch", async (request: Request) => {
    const say = (body: { outcome: string }) => new Response(JSON.stringify(body), { status: body.outcome === "unavailable" ? 503 : 200 });
    if (request.method === "GET") return say(await (asked.looks++, looks ? looks() : answer(stored)));
    const { id, kind, look } = await request.json() as { id: string; kind: string; look: Look };
    expect([kind, new URL(request.url).pathname, request.headers.get("Nora-Person")]).toEqual(["profile", "/v1/management/operations", "person-you"]);
    sent.push(look);
    ids.push(id);
    const outcome = await reply();
    if (outcome === "lost") throw new TypeError("no way to Nora");
    if (outcome === "complete") stored = look;
    return say({ outcome });
  });
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  client = newCache();
  client.setDefaultOptions({ queries: { retry: false } });
  function Frame() {
    useLooks();
    return <><Portrait /><span id="elsewhere"><Avatar person={{ id: "person-you", name: "Ines" }} /></span></>;
  }
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={client}><Frame /></QueryClientProvider>));
  return { sent, ids, q, asked };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const button = (name: string) => box.querySelector<HTMLButtonElement>(`button[aria-label="${name}"]`)!;
const picks = () => [...box.querySelectorAll<HTMLButtonElement>(".pick button")];

test("a choice keeps the other parts, and everyone's picture of them changes with it, though no notice comes", async () => {
  const { sent } = await open();
  await sees(() => expect(button("Winking").disabled).toBe(false));
  await act(async () => button("Winking").click());
  await sees(() => expect(button("Winking").getAttribute("aria-pressed")).toBe("true"));
  expect(sent).toEqual([{ ...had, eyes: "wink" }]);
  await sees(() => expect(box.querySelector("#elsewhere")!.innerHTML).toMatch(/eyes-wink-/));
});

test("a choice shows before Nora has answered, goes back if she does not take it, and the keyboard keeps its place", async () => {
  let say!: (outcome: "complete" | "rejected") => void;
  let slow = false;
  const { sent, asked } = await open(() => (slow ? new Promise<Answer>(() => {}) : Promise.resolve(answer(had))), () => new Promise((c) => { say = c; }));
  await sees(() => expect(button("Winking").disabled).toBe(false));
  button("Winking").focus();
  await act(async () => button("Winking").click());
  await sees(() => expect(button("Winking").getAttribute("aria-pressed")).toBe("true"));
  // Another press while it is on its way does nothing, and no button is taken from the keyboard.
  await act(async () => button("Small").click());
  expect([sent.length, picks().some((b) => b.disabled), button("Winking").getAttribute("aria-disabled"), document.activeElement]).toEqual([1, false, "true", button("Winking")]);
  // The read that follows does not answer, so what is shown then was put back by the page itself.
  const reads = asked.looks;
  slow = true;
  await act(async () => say("rejected"));
  await sees(() => expect(button("Winking").getAttribute("aria-pressed")).toBe("false"));
  expect([button("Looking up").getAttribute("aria-pressed"), button("Winking").getAttribute("aria-disabled")]).toEqual(["true", null]);
  await sees(() => expect(asked.looks).toBeGreaterThan(reads));
});

test("until one's own look has been read nothing is offered as chosen and nothing can be sent", async () => {
  let come!: (a: Answer) => void;
  await open(() => new Promise<Answer>((c) => { come = c; }));
  expect(picks().every((b) => b.disabled && b.getAttribute("aria-pressed") === "false")).toBe(true);
  await act(async () => come(answer(had)));
  await sees(() => expect(picks().every((b) => !b.disabled)).toBe(true));
});

test("a look that cannot be read says so, and is not taken for nothing chosen", async () => {
  await open(async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null }));
  await act(async () => box.querySelector<HTMLButtonElement>(".face-on button")!.click());
  await sees(() => expect(box.querySelector(".faces .note.bad")).not.toBeNull());
  expect(picks().every((b) => b.disabled)).toBe(true);
});

test("another person's new look is read again in time, without a reload", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  const { q, asked } = await open();
  await sees(() => expect(button("Winking").disabled).toBe(false));
  vi.setSystemTime(Date.now() + 60_000);
  await act(async () => void (await client.fetchQuery(q.people)));
  expect(asked.looks).toBe(2);
});

test("a choice that was not answered says so, and pressed again it is the same one", async () => {
  const replies = ["lost", "complete"] as const;
  let n = 0;
  const { sent, ids } = await open(undefined, async () => replies[n++]!);
  await sees(() => expect(button("Winking").disabled).toBe(false));
  await act(async () => button("Winking").click());
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not answer. Try again."));
  await sees(() => expect(button("Looking up").getAttribute("aria-pressed")).toBe("true"));
  await act(async () => button("Winking").click());
  await sees(() => expect(button("Winking").getAttribute("aria-pressed")).toBe("true"));
  expect([sent.length, ids[0] === ids[1], box.querySelector("[role=alert]")]).toEqual([2, true, null]);
});
