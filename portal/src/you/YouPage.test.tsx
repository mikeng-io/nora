import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, useState, type ReactNode, type Ref } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Schemas } from "../api/client";
import type { View } from "./views";

vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a> }));
// The glass controls as plain ones: what is tried here is what they are given and what they do.
vi.mock("glisse", () => ({
  SegmentedControl: ({ items, value, onValueChange, "aria-label": label }: { items: { value: string; label: string }[]; value: string; onValueChange: (value: string) => void; "aria-label": string }) => <div role="radiogroup" aria-label={label}>{items.map((i) => <button key={i.value} role="radio" aria-checked={i.value === value} onClick={() => onValueChange(i.value)}>{i.label}</button>)}</div>,
  Switch: ({ ref, checked, disabled, onCheckedChange, "aria-labelledby": by }: { ref?: Ref<HTMLButtonElement>; checked: boolean; disabled: boolean; onCheckedChange: (on: boolean) => void; "aria-labelledby": string }) => <button ref={ref} role="switch" aria-labelledby={by} aria-checked={checked} disabled={disabled} onClick={() => onCheckedChange(!checked)} />,
  Modal: ({ open, onOpenChange, children }: { open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode }) => (open ? <div role="dialog">{children}<button onClick={() => onOpenChange(false)}>close</button></div> : null),
}));

let root: Root | undefined, box: HTMLElement;
type Recognition = { state: string; since: string | null; everywhere?: boolean; group_pictures?: boolean } | null;
type Reply = { status: number; body: unknown };
type Sent = { id: string; kind: string; unit?: string; subject?: string };
type Key = { id: string; kind?: string; label: string | null; removable?: boolean | null; reason?: string | null };
/** While set, the code is not answered until it resolves. */
let checking: Promise<void> | null = null;
/** How the code that is shown as proof is answered, where not by the sample. */
let proving: Reply | null = null;

/** The page over the sample, whose own identity and operations answer as told: what she believes where that is given, else what is yours to control. */
async function open(first: Recognition, replies: Reply[] = [], beliefs?: Schemas["ClaimItem"][], devices?: string[]) {
  const { api } = await import("../api/client");
  const { YouPage } = await import("./YouPage");
  const { ProofAsked } = await import("../shell/proof");
  const { session } = await import("../shell/session");
  const held = { recognition: first, who: "person-you", silent: false, beliefs, devices, /** While set, the rooms are not answered until it resolves. */ rooms: null as Promise<void> | null, keys: null as Key[] | null, social: { state: "on" } as { state: string } | null }, sent: Sent[] = [];
  const get = api.GET.bind(api), post = api.POST.bind(api);
  const device = (id: string) => ({ id, current: id === "here", method: "code", opened_at: "2026-12-01T00:00:00Z" });
  vi.spyOn(api, "GET").mockImplementation(((path: string, ...rest: unknown[]) => path === "/v1/management/rooms" && held.rooms
    ? held.rooms.then(() => (get as (...a: unknown[]) => unknown)(path, ...rest))
    : path === "/v1/management/sessions" && held.devices
    ? Promise.resolve({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: held.devices.map(device), complete: true, next_cursor: null } }, response: new Response() })
    : path === "/v1/management/proofs" && held.keys
    ? Promise.resolve({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: held.keys.map((k) => ({ kind: "passkey", added_at: "2026-12-01T00:00:00Z", removable: true, reason: null, ...k })), complete: true, next_cursor: null } }, response: new Response() })
    : path === "/v1/management/identities"
    ? held.silent ? Promise.reject(new Error("no answer")) : Promise.resolve({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: [{ id: held.who, name: "Ines", self: true, look: null, recognition: held.recognition, social_reading: held.social }] } }, response: new Response() })
    : path === "/v1/graph/claims" && beliefs
      ? Promise.resolve(held.beliefs ? { data: { outcome: held.beliefs.length ? "ok" : "nothing_found", when: "2026-12-01T00:00:00Z", payload: held.beliefs.length ? { items: held.beliefs, complete: true, next_cursor: null, order: "asserted_at desc,id" } : null }, response: new Response() } : { error: { outcome: "unavailable" }, response: new Response(null, { status: 503 }) })
      : (get as (...a: unknown[]) => unknown)(path, ...rest)) as never);
  vi.spyOn(api, "POST").mockImplementation(((path: string, init: { body: Sent; params: { header: { "Nora-Person": string } } }) => {
    if (path === "/v1/sign-in/proof" && proving) return Promise.resolve({ error: proving.body, response: new Response(null, { status: proving.status }) });
    if (path === "/v1/sign-in/proof" && checking) return checking.then(() => (post as (...a: unknown[]) => unknown)(path, init));
    if (path !== "/v1/management/operations" && path !== "/v1/intake/operations") return (post as (...a: unknown[]) => unknown)(path, init);
    expect(init.params.header["Nora-Person"]).toBe("person-you");
    sent.push(init.body);
    const { status, body } = replies.shift()!, response = new Response(null, { status });
    return Promise.resolve(status < 400 ? { data: body, response } : { error: body, response });
  }) as never);
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  function Page() {
    const [view, show] = useState<View>(beliefs ? "beliefs" : "control");
    return <YouPage view={view} show={show} />;
  }
  await act(async () => root!.render(<QueryClientProvider client={client}><Page /><ProofAsked /></QueryClientProvider>));
  if (!beliefs) await sees(() => expect(["success", "error"]).toContain(client.getQueryState(["recognition"])?.status));
  else await sees(() => expect(box.querySelectorAll(".slip")).toHaveLength(beliefs.length));
  // An answer is told to the page a moment after it came.
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  return { held, sent, session, client };
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 4_000 });
const press = (el: Element | null | undefined) => act(async () => { (el as HTMLElement).click(); });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const lever = () => box.querySelector("[aria-labelledby=c-recognition]");
const write = (id: string, value: string) => act(async () => {
  const field = box.querySelector<HTMLInputElement>(`#${id}`)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});
const send = () => act(async () => { box.querySelector("[role=dialog] form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); });
const done: Reply = { status: 200, body: { outcome: "complete" } };

beforeEach(() => { (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true; vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} }); });
afterEach(async () => { await act(async () => root?.unmount()); box.remove(); vi.restoreAllMocks(); checking = null; proving = null; });

test("turning recognition off is asked once more, with what is deleted, before anything is sent", async () => {
  const { held, sent } = await open({ state: "on", since: null }, [done]);
  await press(lever());
  expect(sent).toEqual([]);
  expect(box.textContent).toContain("deletes the face she keeps under your name");
  held.recognition = { state: "off", since: "2026-12-01T00:00:00Z" };
  await press(button("Turn it off"));
  await sees(() => expect(lever()?.getAttribute("aria-checked")).toBe("false"));
  expect(sent.map((s) => s.kind)).toEqual(["turn_off_recognition"]);
});

test("the question takes the keyboard to its safe answer, and gives it back to the switch when it is left", async () => {
  await open({ state: "on", since: null });
  await press(lever());
  expect(document.activeElement).toBe(button("Leave it on"));
  await press(button("Leave it on"));
  expect(document.activeElement).toBe(lever());
});

test("an answered question gives the keyboard back to the switch as well", async () => {
  const { held } = await open({ state: "on", since: null }, [done]);
  await press(lever());
  held.recognition = { state: "off", since: "2026-12-01T00:00:00Z" };
  await press(button("Turn it off"));
  await sees(() => expect(document.activeElement).toBe(lever()));
});

test("an off that Nora did not confirm still shows as on, and says so", async () => {
  await open({ state: "on", since: null }, [{ status: 503, body: { outcome: "unavailable" } }]);
  await press(lever());
  await press(button("Turn it off"));
  await sees(() => expect(box.querySelector(".danger")?.textContent).toContain("Nora did not answer"));
  expect(lever()?.getAttribute("aria-checked")).toBe("true");
});

test("turning it on asks for a new sign-in, and then the same operation goes on by itself", async () => {
  const { held, sent } = await open({ state: "off", since: null }, [{ status: 403, body: { error: "fresh_proof_required", step: "sign_in" } }, done]);
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog] #acct")).not.toBeNull());
  await write("acct", "+12025550123");
  await send();
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  held.recognition = { state: "on", since: "2026-12-01T00:00:00Z" };
  await write("code", "246810");
  await send();
  await sees(() => expect(lever()?.getAttribute("aria-checked")).toBe("true"));
  expect(sent.map((s) => s.kind)).toEqual(["turn_on_recognition", "turn_on_recognition"]);
  expect(new Set(sent.map((s) => s.id)).size).toBe(1);
});

const asks: Reply = { status: 403, body: { error: "fresh_proof_required", step: "sign_in" } };
/** Goes as far as the code, written but not sent. */
async function toCode() {
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog] #acct")).not.toBeNull());
  await write("acct", "+12025550123");
  await send();
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  await write("code", "246810");
}

test("a code that Nora refuses leaves the question open, and nothing goes on", async () => {
  const { sent, session } = await open({ state: "off", since: null }, [asks]);
  proving = { status: 403, body: { error: "refused" } };
  await toCode();
  await send();
  await sees(() => expect(box.querySelector("[role=dialog] [role=alert]")?.textContent).toBe("That code is not right, or it has expired."));
  expect([sent.length, session.get().person]).toEqual([1, "person-you"]);
});

test("where somebody else is signed in by then, what goes on is refused as not theirs and the page is nobody's", async () => {
  const { sent, session } = await open({ state: "off", since: null }, [asks, { status: 403, body: { error: "different_person" } }]);
  await toCode();
  await send();
  await sees(() => expect(session.get()).toMatchObject({ person: null, sure: false }));
  expect(sent).toHaveLength(2);
});

test("a session that ended meanwhile ends the page when the proof is given", async () => {
  const { sent, session } = await open({ state: "off", since: null }, [asks]);
  proving = { status: 401, body: { error: "unauthorized" } };
  await toCode();
  await send();
  await sees(() => expect(session.get().person).toBeNull());
  expect(sent).toHaveLength(1);
});

test("nothing goes on when the window was closed while the code was looked at", async () => {
  const { sent } = await open({ state: "off", since: null }, [asks]);
  let answered = () => {};
  checking = new Promise((go) => { answered = go; });
  await toCode();
  await send();
  await press(button("close"));
  await act(async () => { answered(); await new Promise((told) => setTimeout(told, 50)); });
  expect(sent).toHaveLength(1);
});

test("an off that is done shows as off, also when it cannot be read right after", async () => {
  const { held } = await open({ state: "on", since: null }, [done]);
  await press(lever());
  held.recognition = null;
  await press(button("Turn it off"));
  await sees(() => expect(box.textContent).toContain("can't be read right now"));
  expect(lever()?.getAttribute("aria-checked")).toBe("false");
});

test("a question that waits is dropped with the page of the one who was asked", async () => {
  const { withProof } = await import("../shell/proof");
  await open({ state: "off", since: null });
  let ended: unknown;
  await act(async () => { void withProof(async () => ({ outcome: "denied", reason: "needs_proof", step: "sign_in" })).then((end) => { ended = end; }); });
  expect(box.querySelector("[role=dialog]")).not.toBeNull();
  await act(async () => root!.unmount());
  root = undefined;
  await sees(() => expect(ended).toEqual({ outcome: "denied", reason: "left" }));
});

test("leaving the proof changes nothing", async () => {
  const { sent } = await open({ state: "off", since: null }, [asks]);
  await press(lever());
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button("close"));
  expect(sent).toHaveLength(1);
  expect(lever()?.getAttribute("aria-checked")).toBe("false");
  expect(box.querySelector(".danger")).toBeNull();
});

test("a state that could not be read is said to be unreadable, never off", async () => {
  await open(null);
  expect(lever()).toBeNull();
  expect(box.textContent).toContain("Whether Nora recognises you can't be read right now.");
});

test("where nobody is recognised there is nothing to switch", async () => {
  await open({ state: "not_started", since: null });
  expect(lever()).toBeNull();
  expect(box.textContent).toContain("This Nora recognises nobody in pictures");
});

test("whoever has not answered finds the question here, without a switch that would say no for them, and a no wants no proof", async () => {
  const { sent } = await open({ state: "unanswered", since: null }, [{ status: 403, body: { error: "fresh_proof_required", step: "sign_in" } }]);
  expect(lever()).toBeNull();
  expect(box.textContent).toContain("You have not answered yet, which counts as no.");
  await press(button("No"));
  await sees(() => expect(sent.map((s) => s.kind)).toEqual(["turn_off_recognition"]));
  expect(box.querySelector("[role=dialog]")).toBeNull();
});

test("a yes says that names can take a day, for as long as they can", async () => {
  await open({ state: "on", since: new Date().toISOString() });
  expect(box.textContent).toContain("It can take a day");
  await act(async () => root!.unmount());
  box.remove();
  await open({ state: "on", since: "2026-11-01T00:00:00Z" });
  expect(box.textContent).not.toContain("It can take a day");
});

const signOuts = () => [...box.querySelectorAll("button")].filter((b) => b.textContent === "Sign it out");
const refusedAs = (reason: string): Reply => ({ status: 200, body: { outcome: "rejected", payload: { reason } } });

test("a device that was signed out leaves the list, which is read again, and so does one that had ended already", async () => {
  for (const reply of [done, refusedAs("no_such_session")]) {
    const { held } = await open({ state: "on", since: null }, [reply], undefined, ["here", "tablet"]);
    await sees(() => expect(signOuts()).toHaveLength(1));
    // Signed in on yet another one meanwhile: only a list that was read again has it.
    held.devices = ["here", "phone", "laptop"];
    await press(signOuts()[0]);
    await sees(() => expect(signOuts()).toHaveLength(2));
    expect(box.querySelector(".danger")).toBeNull();
    await act(async () => root!.unmount());
    box.remove();
    vi.restoreAllMocks();
  }
  root = undefined;
});

test("a device whose end Nora did not confirm stays, and the next try is the same operation", async () => {
  const { held, sent } = await open({ state: "on", since: null }, [{ status: 503, body: { outcome: "unavailable" } }, done], undefined, ["here", "tablet"]);
  await sees(() => expect(signOuts()).toHaveLength(1));
  await press(signOuts()[0]);
  await sees(() => expect(box.querySelector(".danger")?.textContent).toContain("Nora did not answer"));
  expect(signOuts()).toHaveLength(1);
  held.devices = ["here"];
  await press(signOuts()[0]);
  await sees(() => expect(signOuts()).toHaveLength(0));
  expect([sent.length, new Set(sent.map((s) => s.id)).size, sent[0]!.subject]).toEqual([2, 1, "tablet"]);
});

/* What its person says about a belief. */

const belief = (id: string, text: string, day: number, more: Partial<Schemas["ClaimItem"]> = {}): Schemas["ClaimItem"] => ({
  id, text, unit: "unit-sample", part: "fact", reasoning: "told", state: "current", asserted_at: `2026-11-${day}T09:00:00Z`, disputed_at: null, from_direct_room: true, room: null, prediction: null, verdict: null, since: null, until: null, title: null, summary: null, attribute: null, value: null, under: null, confidence: "high",
  sources: [{ text: "as they said it", sent_at: `2026-11-${day}T09:00:00Z`, sent_by: null, attached: [] }], ...more,
});
const TEA = belief("tea", "You drink tea", 20), RUN = belief("run", "You run on Tuesdays", 15), CAT = belief("cat", "You have a cat", 10);
const slips = () => [...box.querySelectorAll(".slip .belief")].map((b) => b.textContent);
const slip = (text: string) => [...box.querySelectorAll(".slip")].find((s) => s.querySelector(".belief")!.textContent === text)!;
const inSlip = (text: string, name: string) => [...slip(text).querySelectorAll("button")].find((b) => b.textContent === name);
const opener = (text: string) => slip(text).querySelector<HTMLElement>("[aria-expanded]")!;
const HERS = "You said this is wrong", OTHERS = "Somebody else says this is wrong", silence: Reply = { status: 503, body: { outcome: "uncertain" } };
const off = { state: "off", since: null };

test("a belief called wrong is told to Nora and stays in its place, marked, though she hides it", async () => {
  const { held, sent, client } = await open(off, [done], [TEA, RUN, CAT]);
  client.setQueryData(["graph"], "as it was");
  held.beliefs = [TEA, CAT];
  inSlip(RUN.text!, "That's wrong")!.focus();
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  expect(sent).toEqual([{ id: expect.any(String), kind: "dispute", unit: "unit-sample", subject: "run" }]);
  await sees(() => expect(client.isFetching({ queryKey: ["claims"] })).toBe(0));
  expect(slips()).toEqual([TEA.text, RUN.text, CAT.text]);
  expect(inSlip(RUN.text!, "That's wrong")).toBeUndefined();
  expect(document.activeElement).toBe(inSlip(RUN.text!, "Forget"));
  expect(client.getQueryData(["graph"])).toBeUndefined();
});

test("what was called wrong can still be forgotten, and then nothing of it is left", async () => {
  const { held, sent } = await open(off, [done, done], [TEA, RUN]);
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  await press(inSlip(RUN.text!, "Forget"));
  await press(inSlip(RUN.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([TEA.text]));
  expect(sent.map((s) => [s.kind, s.subject])).toEqual([["dispute", "run"], ["forget", "run"]]);
  expect(sent[0]!.id).not.toBe(sent[1]!.id);
});

test("forgetting is asked once more, with the keyboard on the safe answer, and gives it back when it is left", async () => {
  const { sent } = await open(off, [], [TEA]);
  await press(inSlip(TEA.text!, "Forget"));
  expect(document.activeElement).toBe(inSlip(TEA.text!, "Keep it"));
  // By this name the question about faces knows that something is being asked.
  expect(box.querySelectorAll(".forgets")).toHaveLength(1);
  await press(inSlip(TEA.text!, "Keep it"));
  expect(document.activeElement).toBe(inSlip(TEA.text!, "Forget"));
  expect(sent).toEqual([]);
});

test("forgetting asks who is there, goes on by itself, and leaves the keyboard at the next belief", async () => {
  const { held, sent } = await open(off, [asks, done], [TEA, RUN]);
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(box.querySelector("[role=dialog] #acct")).not.toBeNull());
  await write("acct", "+12025550123");
  await send();
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  expect(slips()).toContain(TEA.text);
  held.beliefs = [RUN];
  await write("code", "246810");
  await send();
  await sees(() => expect(slips()).toEqual([RUN.text]));
  expect(new Set(sent.map((s) => s.id)).size).toBe(1);
  expect(document.activeElement).toBe(opener(RUN.text!));
});

test("a try that got no answer says so, and the next one is the same operation", async () => {
  const { sent } = await open(off, [silence, done], [TEA]);
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).querySelector("[role=alert]")?.textContent).toContain("Nora did not answer"));
  expect(slip(TEA.text!).textContent).not.toContain(HERS);
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).textContent).toContain(HERS));
  expect(sent[0]!.id).toBe(sent[1]!.id);
});

test("a try that was refused changes nothing, and the next one is a new operation", async () => {
  const { sent } = await open(off, [{ status: 200, body: { outcome: "rejected" } }, done], [TEA]);
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).querySelector("[role=alert]")?.textContent).toContain("Nothing changed"));
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).textContent).toContain(HERS));
  expect(sent[0]!.id).not.toBe(sent[1]!.id);
});

test("what was done stands when the beliefs cannot be read right after, and when none is left", async () => {
  const { held, client } = await open(off, [done, done], [TEA, RUN]);
  held.beliefs = undefined;
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(client.getQueryState(["claims", "unit-sample"])?.status).toBe("error"));
  expect(slips()).toEqual([RUN.text]);
  held.beliefs = [];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(client.getQueryState(["claims", "unit-sample"])?.status).toBe("success"));
  expect(slips()).toEqual([RUN.text]);
  expect(slip(RUN.text!).textContent).toContain(HERS);
});

test("a belief somebody else questions says that, and its person can still call it wrong", async () => {
  const { held } = await open(off, [done], [{ ...TEA, state: "disputed", disputed_at: "2026-11-21T09:00:00Z" }]);
  expect(slip(TEA.text!).textContent).toContain(OTHERS);
  expect(slip(TEA.text!).textContent).not.toContain(HERS);
  held.beliefs = [];
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).textContent).toContain(HERS));
  expect(slip(TEA.text!).textContent).not.toContain(OTHERS);
});

test("what was forgotten does not come back with the page while the beliefs cannot be read", async () => {
  const { held, client } = await open(off, [done], [TEA, RUN]);
  held.beliefs = undefined;
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(client.getQueryState(["claims", "unit-sample"])?.status).toBe("error"));
  await act(async () => root!.unmount());
  const { YouPage } = await import("./YouPage");
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><YouPage view="beliefs" show={() => {}} /></QueryClientProvider>));
  expect(slips()).toEqual([RUN.text]);
});

test("a try that was carried out unheard leaves the belief and what was said of it, though Nora hides it by then", async () => {
  const { held, sent, client } = await open(off, [silence, asks, done], [TEA, RUN]);
  held.beliefs = [RUN];
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(client.isFetching({ queryKey: ["claims"] })).toBe(0));
  expect(slips()).toEqual([TEA.text, RUN.text]);
  expect(slip(TEA.text!).querySelector("[role=alert]")?.textContent).toContain("Nora did not answer");
  // Leaving the window that asks for proof is no answer either.
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(button("close")).toBeDefined());
  await press(button("close"));
  await sees(() => expect(inSlip(TEA.text!, "Forget it")?.disabled).toBe(false));
  expect(slips()).toEqual([TEA.text, RUN.text]);
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([RUN.text]));
  expect(new Set(sent.map((s) => s.id)).size).toBe(1);
});

test("the keyboard waits for the window that asked for proof, and goes on to the next group where a group is gone", async () => {
  const GUESS = belief("guess", "You prefer mornings", 12, { part: "guess", reasoning: "abduced" });
  const { held } = await open(off, [done], [TEA, GUESS]);
  const asked = document.createElement("dialog");
  asked.open = true;
  document.body.append(asked);
  held.beliefs = [GUESS];
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([GUESS.text]));
  expect(document.activeElement).toBe(document.body);
  asked.dispatchEvent(new Event("close"));
  await sees(() => expect(document.activeElement).toBe(opener(GUESS.text!)));
  asked.remove();
});

test("what the conversation was asked about goes with the belief that is forgotten", async () => {
  const { talk } = await import("../conversation/state");
  const { held } = await open(off, [done, done], [TEA, RUN]);
  talk.about.set({ kind: "row", id: "tea", label: TEA.text! });
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "Forget"));
  await press(inSlip(RUN.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([TEA.text]));
  expect(talk.about.get()?.id).toBe("tea");
  held.beliefs = [];
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(talk.about.get()).toBeNull());
});

test("a belief whose first try was not heard stays when another is left at the proof, and is as Nora tells it while she lists it", async () => {
  const { held, client } = await open(off, [silence, asks], [TEA, RUN]);
  held.beliefs = [{ ...TEA, state: "disputed", disputed_at: "2026-11-21T09:00:00Z" }, RUN];
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).textContent).toContain(OTHERS));
  held.beliefs = [RUN];
  await act(async () => client.invalidateQueries({ queryKey: ["claims"] }));
  await press(inSlip(TEA.text!, "Forget"));
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(button("close")).toBeDefined());
  await press(button("close"));
  await sees(() => expect(inSlip(TEA.text!, "Forget it")?.disabled).toBe(false));
  expect(slips()).toEqual([TEA.text, RUN.text]);
});

test("a belief that Nora hides before her answer is here stays until it is", async () => {
  const { held, client } = await open(off, [silence], [TEA, RUN]);
  const { api } = await import("../api/client");
  let answer = () => {};
  const late = new Promise<void>((go) => { answer = go; }), post = vi.mocked(api.POST).getMockImplementation() as (...a: unknown[]) => unknown;
  vi.mocked(api.POST).mockImplementation(((...a: unknown[]) => late.then(() => post(...a))) as never);
  await press(inSlip(TEA.text!, "That's wrong"));
  held.beliefs = [RUN];
  await act(async () => client.invalidateQueries({ queryKey: ["claims"] }));
  expect(slips()).toEqual([TEA.text, RUN.text]);
  await act(async () => answer());
  await sees(() => expect(slip(TEA.text!).querySelector("[role=alert]")?.textContent).toContain("Nora did not answer"));
});

test("a belief that Nora refuses to speak about is not kept", async () => {
  const { held } = await open(off, [silence, { status: 200, body: { outcome: "rejected" } }], [TEA, RUN]);
  held.beliefs = [RUN];
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).querySelector("[role=alert]")).not.toBeNull());
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slips()).toEqual([RUN.text]));
});

/** The page with Nora's notices, and what sends the one that comes when something may no longer be seen. */
async function noticed(client: QueryClient) {
  const { listen } = await import("../api/changes");
  let stream: { onmessage?: (e: { data: string }) => void } = {};
  vi.stubGlobal("EventSource", class { static CLOSED = 2; onmessage = (_: { data: string }) => {}; constructor() { stream = this; } close() {} });
  const stop = listen(client);
  return { lose: () => stream.onmessage!({ data: '{"contract":"graph","collection":"holdings","kind":"access_changed"}' }), stop: () => { stop(); vi.unstubAllGlobals(); } };
}

test("one's own forgetting leaves the page and the keyboard where they are, though its notice lets go of the rooms", async () => {
  const { held, client } = await open(off, [done, done], [TEA, RUN, CAT]);
  const { lose, stop } = await noticed(client);
  held.beliefs = [TEA, CAT];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  await press(inSlip(TEA.text!, "Forget"));
  held.beliefs = [CAT];
  await press(inSlip(TEA.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([RUN.text, CAT.text]));
  const stands = slip(RUN.text!), at = document.activeElement;
  expect(stands.contains(at)).toBe(true);
  let answer = () => {};
  held.rooms = new Promise((go) => { answer = go; });
  await act(async () => { lose(); await new Promise((drawn) => setTimeout(drawn, 50)); });
  expect([client.getQueryData(["rooms"]), slip(RUN.text!)]).toEqual([undefined, stands]);
  answer();
  await sees(() => expect([client.isFetching(), !!client.getQueryData(["rooms"])]).toEqual([0, true]));
  expect([slip(RUN.text!), document.activeElement, slips()]).toEqual([stands, at, [RUN.text, CAT.text]]);
  stop();
});

test("what the page kept for the visit goes with the beliefs when no answer comes", async () => {
  const { held, client } = await open(off, [done], [TEA, RUN]);
  const { lose, stop } = await noticed(client);
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  held.beliefs = undefined;
  await act(async () => lose());
  await sees(() => expect(slips()).toEqual([]));
  held.beliefs = [TEA];
  await act(async () => void client.invalidateQueries({ queryKey: ["claims"] }));
  await sees(() => expect(slips()).toEqual([TEA.text]));
  stop();
});

test("an answer that comes after the beliefs were let go of brings none of them back", async () => {
  const { held, client } = await open(off, [done], [TEA, RUN]);
  const { lose, stop } = await noticed(client);
  const { api } = await import("../api/client");
  let answer = () => {};
  const late = new Promise<void>((go) => { answer = go; }), post = vi.mocked(api.POST).getMockImplementation() as (...a: unknown[]) => unknown;
  vi.mocked(api.POST).mockImplementation(((...a: unknown[]) => late.then(() => post(...a))) as never);
  await press(inSlip(RUN.text!, "That's wrong"));
  held.beliefs = undefined;
  await act(async () => lose());
  await sees(() => expect(slips()).toEqual([]));
  held.beliefs = [TEA];
  await act(async () => { answer(); await new Promise((told) => setTimeout(told, 50)); });
  await sees(() => expect(slips()).toEqual([TEA.text]));
  stop();
});

test("a belief is a line of a profile: a fact under its label, what goes on with its time, a guess apart, and all of the note once it is opened", async () => {
  const soon = new Date(Date.now() + 5 * 86_400_000).toISOString(), over = "2026-11-02T00:00:00Z";
  const DIET = belief("diet", "They said again that they eat no meat; high confidence.", 20, { title: "Eats no meat", summary: "They eat no meat.", attribute: "constraint", value: "Vegetarian" });
  const KNEE = belief("knee", "The left knee hurts, as in spring.", 19, { part: "situation", title: "Sore knee", until: soon });
  const TRIP = belief("trip", "They were away for a week.", 1 + 9, { part: "situation", title: "A week away", until: over });
  const WALKS = belief("walks", "They walk most Sundays.", 18, { part: "trait", reasoning: "induced", confidence: "medium", title: "Hill walks" });
  const EARLY = belief("early", "They answer before eight.", 17, { part: "guess", reasoning: "abduced", confidence: "low", title: "Prefers mornings" });
  const ALLOTMENT = belief("plot", "They rent a plot on the hill.", 16, { attribute: "other", value: "On the hill", title: "Garden plot" });
  await open(off, [], [DIET, KNEE, WALKS, EARLY, ALLOTMENT, TRIP]);
  expect([...box.querySelectorAll(".held")].map((s) => [s.querySelector("h2")!.textContent, [...s.querySelectorAll("h3")].map((h) => h.textContent), [...s.querySelectorAll(".belief")].map((b) => b.textContent)])).toEqual([
    ["What she knows", ["To keep to", "Garden plot"], ["Vegetarian", "On the hill"]],
    ["Likes and habits", [], ["Hill walks"]],
    ["Going on now", [], ["Sore knee"]],
    ["Guesses", [], ["Prefers mornings"]],
    ["No longer so", [], ["A week away"]],
  ]);
  expect(slip("Sore knee").querySelector(".spanned")!.textContent).toMatch(/^Until /);
  expect(slip("A week away").querySelector(".spanned")).toBeNull();
  const fold = slip("Vegetarian").querySelector(".why")!;
  expect([fold.hasAttribute("inert"), opener("Vegetarian").getAttribute("aria-expanded")]).toEqual([true, "false"]);
  await press(opener("Vegetarian"));
  expect([fold.hasAttribute("inert"), opener("Vegetarian").getAttribute("aria-expanded")]).toEqual([false, "true"]);
  expect([...fold.querySelectorAll(".noted")].map((p) => p.textContent)).toEqual([DIET.summary, DIET.text]);
  expect(fold.textContent).toContain("as they said it");
  expect([slip("Vegetarian"), slip("Hill walks"), slip("Prefers mornings")].map((s) => s.querySelector(".noted + p:not(.noted)")!.textContent)).toEqual(["You told her, and she is sure", "She worked it out, and she is fairly sure", "She only guesses it, and she is not very sure"]);
});

test("a matter that goes on is one line, and its parts are read inside it", async () => {
  const soon = new Date(Date.now() + 5 * 86_400_000).toISOString(), over = "2026-11-02T00:00:00Z";
  const going = (id: string, title: string, day: number, more: object = {}) => belief(id, `${title}, as noted.`, day, { part: "situation", title, ...more });
  await open(off, [], [going("names", "Who comes", 20, { under: "dinner" }), going("dinner", "Dinner", 19, { until: soon }), going("old", "Who came last time", 18, { under: "dinner", until: over }), going("lone", "Who pays", 17, { under: "elsewhere" })]);
  const lines = (kind: string) => [...box.querySelectorAll(`[data-kind=${kind}] > div > .slips > .slip > .glance .belief`)].map((b) => b.textContent);
  expect([lines("now"), lines("past")]).toEqual([["Dinner", "Who pays"], ["Who came last time"]]);
  expect(slip("Who comes").closest("[inert]")).not.toBeNull();
  await press(opener("Dinner"));
  expect([slip("Who comes").parentElement!.closest(".slip"), slip("Who comes").closest("[inert]")]).toEqual([slip("Dinner"), null]);
  await press(opener("Who comes"));
  expect(slip("Who comes").textContent).toContain("Who comes, as noted.");
});

/* The two sides of the page, and where the keyboard goes. */

const row = (name: string) => [...box.querySelectorAll(".rows > li")].filter((li) => li.querySelector("b")!.textContent === name);
const within = (li: Element | undefined, name: string) => [...li!.querySelectorAll("button")].find((b) => b.textContent === name);

test("what was said about a belief is still there after a look at the other side", async () => {
  const { held } = await open(off, [done], [TEA, RUN]);
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  await press(button("Yours to control"));
  await sees(() => expect(row("This device")).toHaveLength(1));
  await press(button("What she believes"));
  expect(slips()).toEqual([TEA.text, RUN.text]);
  expect(slip(RUN.text!).textContent).toContain(HERS);
});

test("a loss told while the other side is open takes nothing that was said, and brings back nothing that was forgotten", async () => {
  const { held, client } = await open(off, [done, silence, done], [TEA, RUN, CAT]);
  const { lose, stop } = await noticed(client);
  held.beliefs = [RUN, CAT];
  await press(inSlip(TEA.text!, "That's wrong"));
  await sees(() => expect(slip(TEA.text!).textContent).toContain(HERS));
  // This one she hides as well, though no answer said so.
  held.beliefs = [CAT];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).querySelector("[role=alert]")).not.toBeNull());
  held.beliefs = [];
  await press(inSlip(CAT.text!, "Forget"));
  await press(inSlip(CAT.text!, "Forget it"));
  await sees(() => expect(slips()).toEqual([TEA.text, RUN.text]));
  await press(button("Yours to control"));
  await act(async () => { lose(); await new Promise((read) => setTimeout(read, 100)); });
  await press(button("What she believes"));
  await sees(() => expect(client.isFetching()).toBe(0));
  expect(slips()).toEqual([TEA.text, RUN.text]);
  expect([slip(TEA.text!).textContent!.includes(HERS), !!inSlip(TEA.text!, "Forget"), slip(RUN.text!).querySelector("[role=alert]")?.textContent]).toEqual([true, true, "Nora did not answer. Try again."]);
  stop();
});

test("what was said about a belief outlasts a long stay on the other side", async () => {
  const { held } = await open(off, [done], [TEA, RUN]);
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "That's wrong"));
  await sees(() => expect(slip(RUN.text!).textContent).toContain(HERS));
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  await press(button("Yours to control"));
  await act(async () => void (await vi.advanceTimersByTimeAsync(6 * 60_000)));
  await press(button("What she believes"));
  await act(async () => void (await vi.advanceTimersByTimeAsync(100)));
  vi.useRealTimers();
  expect(slips()).toEqual([TEA.text, RUN.text]);
  expect(slip(RUN.text!).textContent).toContain(HERS);
});

test("an answer that comes while the other side is open still marks the belief", async () => {
  const { held } = await open(off, [done], [TEA, RUN]);
  const { api } = await import("../api/client");
  let answer = () => {};
  const late = new Promise<void>((go) => { answer = go; }), post = vi.mocked(api.POST).getMockImplementation() as (...a: unknown[]) => unknown;
  vi.mocked(api.POST).mockImplementation(((...a: unknown[]) => late.then(() => post(...a))) as never);
  held.beliefs = [TEA];
  await press(inSlip(RUN.text!, "That's wrong"));
  await press(button("Yours to control"));
  await act(async () => { answer(); await new Promise((told) => setTimeout(told, 50)); });
  await press(button("What she believes"));
  await sees(() => expect(slip(RUN.text!)?.textContent).toContain(HERS));
});

test("a belief of a group that Nora cannot be asked about here offers no question, and stands as it did", async () => {
  const { client } = await open(off, [], [TEA]);
  await sees(() => expect(inSlip(TEA.text!, "Ask Nora about it")).toBeTruthy());
  await act(async () => { client.setQueryData<{ payload: { items: Schemas["RoomItem"][] } }>(["rooms"], (was) => ({ ...was!, payload: { ...was!.payload, items: was!.payload.items.map((r) => ({ ...r, unit_primary: false })) } })); });
  await sees(() => expect([inSlip(TEA.text!, "Ask Nora about it"), !!inSlip(TEA.text!, "Forget")]).toEqual([undefined, true]));
});

test("each button of a belief says which one it is about", async () => {
  await open(off, [], [TEA, RUN]);
  await press(inSlip(TEA.text!, "Forget"));
  for (const { text } of [TEA, RUN]) for (const b of slip(text!).querySelectorAll("button:not([aria-expanded])")) expect([b.textContent, document.getElementById(b.getAttribute("aria-describedby")!)?.textContent]).toEqual([b.textContent, text]);
});

test("where the window that asks for proof is left, the keyboard is back on what opened it", async () => {
  await open(off, [asks], [TEA]);
  await press(inSlip(TEA.text!, "Forget"));
  const leave = async (from: () => Element | null | undefined) => {
    (from() as HTMLElement).focus();
    await press(from());
    await sees(() => expect(button("close")).toBeDefined());
    // The window holds the keyboard while it is there.
    button("close")!.focus();
    await press(button("close"));
    await sees(() => expect(document.activeElement).toBe(from()));
  };
  await leave(() => inSlip(TEA.text!, "Forget it"));
  await act(async () => root!.unmount());
  box.remove();
  vi.restoreAllMocks();
  await open(off, [asks]);
  await leave(lever);
});

test("a person who is in no group is told that nothing is held about them", async () => {
  const { client } = await open(off, [], [TEA]);
  await act(async () => { client.setQueryData(["rooms"], { outcome: "nothing_found", when: "2026-12-01T00:00:00Z", payload: null }); });
  await sees(() => expect(box.querySelector(".nothing h2")?.textContent).toBe("Nora gets to know you as you talk."));
});

test("signing out with something unsent takes the keyboard to staying, and gives it back", async () => {
  const { unsent } = await import("../conversation/unsent");
  const { sent } = await open(off, [], undefined, ["here"]);
  await sees(() => expect(row("This device")).toHaveLength(1));
  await act(async () => unsent.set({ who: "person-you", draft: "not sent yet", about: null, answers: null, files: [], waiting: [] }));
  await press(button("Sign out"));
  expect(document.activeElement).toBe(button("Stay"));
  await press(button("Stay"));
  expect(document.activeElement).toBe(button("Sign out"));
  expect(sent).toEqual([]);
  unsent.set({ who: null, draft: "", about: null, answers: null, files: [], waiting: [] });
});

test("this device comes first, the rest of many is asked for, and the keyboard goes on to the next where one is ended", async () => {
  const { held } = await open(off, [done, done], undefined, ["a", "b", "c", "d", "here"]);
  await sees(() => expect(row("Another device")).toHaveLength(2));
  expect(box.querySelector(".kindof .rows b")!.textContent).toBe("This device");
  await press(button("Show all 5"));
  expect(row("Another device")).toHaveLength(4);
  // Two others were there already.
  expect(document.activeElement).toBe(within(row("Another device")[2], "Sign it out"));
  const [, , third, last] = row("Another device");
  held.devices = ["a", "b", "d", "here"];
  within(third, "Sign it out")!.focus();
  await press(within(third, "Sign it out"));
  await sees(() => expect(row("Another device")).toHaveLength(3));
  expect(document.activeElement).toBe(within(last, "Sign it out"));
  held.devices = ["a", "b", "here"];
  await press(within(last, "Sign it out"));
  await sees(() => expect(row("Another device")).toHaveLength(2));
  expect(document.activeElement?.textContent).toBe("Signed in on");
});

test("a passkey is asked about once more, needs proof, and can be kept", async () => {
  const { sent } = await open(off, [asks]);
  await sees(() => expect(row("This phone")).toHaveLength(1));
  await press(button("Remove"));
  expect([document.activeElement, sent]).toEqual([button("Keep it"), []]);
  await press(button("Keep it"));
  expect(document.activeElement).toBe(button("Remove"));
  await press(button("Remove"));
  await press(button("Remove it"));
  await sees(() => expect(box.querySelector("[role=dialog] #acct")).not.toBeNull());
  await press(button("close"));
  expect(row("This phone")).toHaveLength(1);
  expect(sent.map((s) => [s.kind, s.subject])).toEqual([["remove_proof", "passkey:0a1b2c3d4e5f"]]);
});

/** The page with these apps on its list. */
async function listsApps(apps: () => Partial<Schemas["ClientSignInItem"]>[]) {
  const [merged, { ok, page }] = await Promise.all([import("../api/sample/merged"), import("../api/sample/common")]);
  vi.spyOn(merged, "clientSignIns").mockImplementation(() => ok(page(apps() as Schemas["ClientSignInItem"][])));
}

test("the keyboard goes on to the next one, or to the heading, also where the list was read again before the answer", async () => {
  const { client, held } = await open(off, [done, done]);
  const { api } = await import("../api/client");
  const when = "2026-12-01T00:00:00Z", app = (id: string) => ({ id, claimed_name: id, kinds: null, approved_at: when, current: false });
  let apps = [app("one"), app("two")];
  held.keys = [{ id: "key", label: "A key" }];
  await listsApps(() => apps);
  const read = async () => { await client.invalidateQueries({ queryKey: ["clients"] }); await client.invalidateQueries({ queryKey: ["proofs"] }); await new Promise((drawn) => setTimeout(drawn, 50)); };
  const post = vi.mocked(api.POST).getMockImplementation() as (...a: unknown[]) => Promise<unknown>;
  vi.mocked(api.POST).mockImplementation((async (...a: unknown[]) => {
    if (a[0] === "/v1/management/operations") { const { subject } = (a[1] as { body: Sent }).body; if (subject === "key") held.keys = []; else apps = apps.filter((one) => one.id !== subject); await read(); }
    return post(...a);
  }) as never);
  await act(read);
  await sees(() => expect([row("Calls itself “one”").length, row("A key").length]).toEqual([1, 1]));
  const second = within(row("Calls itself “two”")[0], "End it")!;
  within(row("Calls itself “one”")[0], "End it")!.focus();
  await press(document.activeElement);
  await sees(() => expect(document.activeElement).toBe(second));
  await press(button("Remove"));
  await press(button("Remove it"));
  await sees(() => expect(document.activeElement?.textContent).toBe("Passkeys and authenticator app"));
});

test("of two that are ended at once, each stays pressed until its own answer", async () => {
  const { client, held } = await open(off);
  const { api } = await import("../api/client");
  const when = "2026-12-01T00:00:00Z", ids = ["one", "two"], answers = new Map<string, () => void>();
  await listsApps(() => ids.map((id) => ({ id, claimed_name: id, kinds: null, approved_at: when, current: false })));
  held.keys = ids.map((id) => ({ id, label: `Key ${id}` }));
  const post = vi.mocked(api.POST).getMockImplementation() as (...a: unknown[]) => Promise<unknown>;
  vi.mocked(api.POST).mockImplementation(((path: string, init: { body: Sent }) => path !== "/v1/management/operations" ? post(path, init)
    : new Promise((go) => { answers.set(init.body.subject!, () => go({ data: { outcome: "rejected" }, response: new Response() })); })) as never);
  await act(async () => { await client.invalidateQueries({ queryKey: ["clients"] }); await client.invalidateQueries({ queryKey: ["proofs"] }); });
  await sees(() => expect([row("Calls itself “two”").length, row("Key two").length]).toEqual([1, 1]));
  const app = (id: string) => within(row(`Calls itself “${id}”`)[0], "End it")!, key = (id: string) => within(row(`Key ${id}`)[0], "Remove")!;
  const both = async (of: (id: string) => HTMLButtonElement) => {
    await sees(() => expect(answers.size).toBe(2));
    await act(async () => answers.get("two")!());
    await sees(() => expect(of("two").disabled).toBe(false));
    expect(of("one").disabled).toBe(true);
    await act(async () => answers.get("one")!());
    await sees(() => expect(of("one").disabled).toBe(false));
    answers.clear();
  };
  for (const id of ids) await press(app(id));
  await both(app);
  for (const id of ids) { await press(key(id)); await press(button("Remove it")); }
  await both((id) => within(row(`Key ${id}`)[0], "Remove it") ?? key(id));
});

/* What Nora may read of theirs. */

const social = () => box.querySelector("[aria-labelledby=c-social]");

test("their public posts are read until they say no, which needs no proof; a yes does", async () => {
  const { held, sent } = await open(off, [done, asks]);
  await sees(() => expect(social()?.getAttribute("aria-checked")).toBe("true"));
  held.social = { state: "off" };
  await press(social());
  await sees(() => expect(social()?.getAttribute("aria-checked")).toBe("false"));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  await press(social());
  await sees(() => expect(box.querySelector("[role=dialog]")).not.toBeNull());
  await press(button("close"));
  expect(social()?.getAttribute("aria-checked")).toBe("false");
  expect(sent.map((s) => s.kind)).toEqual(["turn_off_social_reading", "turn_on_social_reading"]);
});

test("while it is not known yet whether she reads them, and where it cannot be read, that is said and nothing is offered", async () => {
  const { held, client } = await open(off), { api } = await import("../api/client");
  await sees(() => expect(social()).toBeTruthy());
  vi.mocked(api.GET).mockReturnValueOnce(new Promise(() => {}) as never);
  await act(async () => void client.resetQueries({ queryKey: ["choices"] }));
  await sees(() => expect([box.textContent!.includes("Still loading: Your choices"), !!social()]).toEqual([true, false]));
  held.silent = true;
  await act(async () => void client.resetQueries({ queryKey: ["choices"] }));
  await sees(() => expect(box.textContent).toContain("Your choices can't be read right now."));
  expect(social()).toBeFalsy();
});

test("where Nora cannot tell whether she reads them it is never shown as off, and can be turned off all the same", async () => {
  const { held, client, sent } = await open(off, [done]);
  held.social = null;
  await act(async () => void (await client.invalidateQueries({ queryKey: ["choices"] })));
  await sees(() => expect(box.textContent).toContain("Nora can't check this right now"));
  expect(social()).toBeNull();
  held.social = { state: "off" };
  await press(button("Turn it off"));
  await sees(() => expect(social()?.getAttribute("aria-checked")).toBe("false"));
  expect(sent.map((s) => s.kind)).toEqual(["turn_off_social_reading"]);
});

test("an app is shown by the name it gave itself, with each thing that it may do and no more", async () => {
  await open(off);
  await sees(() => expect(row("Calls itself “Trail notes”")).toHaveLength(1));
  const [notes] = row("Calls itself “Trail notes”"), [line] = row("Calls itself “nora on Ines's laptop”");
  expect(notes!.textContent).toContain("May publish documents, revise documents, write to Nora");
  expect(line!.querySelector("strong")!.textContent).toBe("May do everything you may do yourself, in your name");
  expect(notes!.querySelector("strong")).toBeNull();
  const end = within(notes, "End it")!.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id)!.textContent);
  expect(end).toEqual(["Calls itself “Trail notes”", expect.stringContaining("write to Nora")]);
});

test("an app is ended under its own id, and goes once Nora says so; one that had ended already is gone as well", async () => {
  const { sent, client } = await open(off, [{ status: 503, body: { outcome: "unavailable" } }, { status: 200, body: { outcome: "rejected", payload: { reason: "no_such_session" } } }]);
  let there = [{ id: "one", claimed_name: "one", kinds: [], approved_at: "2026-12-01T00:00:00Z" }];
  await listsApps(() => there);
  await act(async () => { await client.invalidateQueries({ queryKey: ["clients"] }); });
  await sees(() => expect(row("Calls itself “one”")).toHaveLength(1));
  expect(row("Calls itself “one”")[0]!.textContent).toContain("May look, and change nothing");
  await press(within(row("Calls itself “one”")[0], "End it"));
  await sees(() => expect(box.querySelector(".danger")?.textContent).toContain("Nora did not answer"));
  await sees(() => expect(within(row("Calls itself “one”")[0], "End it")!.disabled).toBe(false));
  there = [];
  await press(within(row("Calls itself “one”")[0], "End it"));
  await sees(() => expect(row("Calls itself “one”")).toHaveLength(0));
  expect(box.querySelector(".danger")).toBeNull();
  expect(sent.map(({ kind, subject }) => [kind, subject])).toEqual([["end_session", "one"], ["end_session", "one"]]);
  expect(sent[0]!.id).toBe(sent[1]!.id);
});

test("what an app may do that has no words here yet is said to be there, and not by Nora's own name for it", async () => {
  const { client } = await open(off);
  await listsApps(() => [{ id: "new", claimed_name: "new", kinds: ["management.grant", "later.thing", "later.other"] as never, approved_at: "2026-12-01T00:00:00Z" }]);
  await act(async () => { await client.invalidateQueries({ queryKey: ["clients"] }); });
  await sees(() => expect(row("Calls itself “new”")).toHaveLength(1));
  expect(row("Calls itself “new”")[0]!.textContent).toContain("May give rights to others, or shut them out, something this page has no words for yet");
});

test("where Nora does not answer for apps it is not called a fault, for they may be off here, and it can be tried again", async () => {
  const { api } = await import("../api/client"), { client } = await open(off), get = vi.mocked(api.GET).getMockImplementation()!;
  let away = true;
  vi.mocked(api.GET).mockImplementation(((path: string, ...rest: never[]) => away && path === "/v1/management/client-sign-ins" ? Promise.resolve({ error: { outcome: "unavailable", when: "2026-12-01T00:00:00Z" }, response: new Response(null, { status: 503 }) }) : (get as (...a: unknown[]) => unknown)(path, ...rest)) as never);
  await act(async () => { await client.resetQueries({ queryKey: ["clients"] }); });
  await sees(() => expect(box.textContent).toContain("Either apps can't be connected to this Nora, or she can't look them up"));
  expect([box.querySelector(".note.bad"), row("Calls itself “Trail notes”").length]).toEqual([null, 0]);
  away = false;
  await press(button("Try again"));
  await sees(() => expect(row("Calls itself “Trail notes”")).toHaveLength(1));
});

// Last, for it opens a second copy of the page.
test("without the sample there is no word of what no route serves yet", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.resetModules();
  await open({ state: "on", since: null }, [], undefined, ["here"]);
  await sees(() => expect(row("This device")).toHaveLength(1));
  expect([...box.querySelectorAll("h2, h3")].map((h) => h.textContent)).toEqual(["Where Nora knows you", "How you get in", "Signed in on", "Passkeys and authenticator app", "Apps that act for you", "What Nora may do", "Learned from these pictures"]);
  expect(box.querySelectorAll(".unserved")).toHaveLength(0);
  vi.unstubAllEnvs();
  vi.resetModules();
});

test("whoever is included in some groups alone can say yes for the others under You", async () => {
  const { sent } = await open({ state: "included", since: null, everywhere: false }, [done]);
  expect(box.textContent).toContain("open to anyone");
  await press(button("Yes, there too"));
  expect(sent.map((s) => s.kind)).toEqual(["turn_on_recognition"]);
});

test("whoever is included sees the switch on, and turns it off like a yes", async () => {
  const { sent, held } = await open({ state: "included", since: null }, [done]);
  expect([lever()?.getAttribute("aria-checked"), box.textContent!.includes("on for every member here")]).toEqual(["true", true]);
  await press(lever());
  held.recognition = { state: "off", since: "2026-12-01T00:00:00Z" };
  await press(button("Turn it off"));
  await sees(() => expect(lever()?.getAttribute("aria-checked")).toBe("false"));
  expect(sent.map((s) => s.kind)).toEqual(["turn_off_recognition"]);
});

test.each([["on", true], ["included", true], ["off", false]])("under You a switch that is %s says whether group chats are covered: %s", async (state, said) => {
  await open({ state, since: null, group_pictures: true });
  expect(box.textContent!.includes("pictures people send in group chats here")).toBe(said);
});
