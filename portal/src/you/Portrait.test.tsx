import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Look } from "../api/proposed";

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

type Answer = { outcome: "ok" | "unavailable"; when: string; payload: { person: string; look: Look }[] | null };
const had: Look = { hue: 204.5, shape: "soft_square", eyes: "look_up", mouth: "big_smile" };
const answer = (look: Look | null): Answer => ({ outcome: "ok", when: new Date().toISOString(), payload: look ? [{ person: "person-you", look }] : [] });

/** One's own picture, with the read of looks answered as told and no notice of anything. */
async function open(looks?: () => Promise<Answer>, real = false, reply: () => Promise<"complete" | "rejected"> = async () => "complete") {
  if (real) vi.stubEnv("VITE_NORA_DATA", "api");
  const { Portrait } = await import("./Portrait");
  const { Avatar, useLooks } = await import("../shell/people");
  const { newCache } = await import("../api/cache");
  const { session } = await import("../shell/session");
  const { proposed } = await import("../api/proposed");
  const { q } = await import("../api/queries");
  const sent: Look[] = [], asked = { looks: 0 };
  let stored: Look | null = had;
  if (!real) {
    vi.spyOn(proposed, "looks").mockImplementation(() => (asked.looks++, looks ? looks() : Promise.resolve(answer(stored))));
    vi.spyOn(proposed, "setLook").mockImplementation(async (look: Look) => {
      sent.push(look);
      const outcome = await reply();
      if (outcome === "complete") stored = look;
      return { outcome };
    });
  }
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  client = newCache();
  client.setDefaultOptions({ queries: { retry: false } });
  function Frame() {
    useLooks();
    return <><Portrait /><span id="elsewhere"><Avatar person={{ id: "person-you", name: "Ines" }} /></span></>;
  }
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={client}><Frame /></QueryClientProvider>));
  return { sent, q, asked };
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
  const { sent, asked } = await open(() => (slow ? new Promise<Answer>(() => {}) : Promise.resolve(answer(had))), false, () => new Promise((c) => { say = c; }));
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
  await act(async () => void (await client.fetchQuery(q.looks)));
  expect(asked.looks).toBe(2);
});

test("where Nora cannot be asked to change it, no change is offered", async () => {
  await open(undefined, true);
  expect([box.querySelector("h1")!.textContent, [...box.querySelectorAll("button")].length, box.querySelector(".faces")]).toEqual(["Ines", 0, null]);
});
