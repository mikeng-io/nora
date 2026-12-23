import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode, type Ref } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("@tanstack/react-router", () => ({ Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a> }));
// The glass controls as plain ones: what is tried here is what they are given and what they do.
vi.mock("glisse", () => ({
  SegmentedControl: ({ "aria-label": label }: { "aria-label": string }) => <div role="radiogroup" aria-label={label} />,
  Switch: ({ ref, checked, disabled, onCheckedChange, "aria-labelledby": by }: { ref?: Ref<HTMLButtonElement>; checked: boolean; disabled: boolean; onCheckedChange: (on: boolean) => void; "aria-labelledby": string }) => <button ref={ref} role="switch" aria-labelledby={by} aria-checked={checked} disabled={disabled} onClick={() => onCheckedChange(!checked)} />,
  Modal: ({ open, onOpenChange, children }: { open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode }) => (open ? <div role="dialog">{children}<button onClick={() => onOpenChange(false)}>close</button></div> : null),
}));

let root: Root | undefined, box: HTMLElement;
type Recognition = { state: string; since: string | null } | null;
type Reply = { status: number; body: unknown };
/** While set, the code is not answered until it resolves. */
let checking: Promise<void> | null = null;

/** The page over the sample, whose own identity and operations answer as told. */
async function open(first: Recognition, replies: Reply[] = [], devices: string[] | null = null) {
  const { api } = await import("../api/client");
  const { YouPage } = await import("./YouPage");
  const { ProofAsked } = await import("../shell/proof");
  const { session } = await import("../shell/session");
  const held = { recognition: first, who: "person-you", silent: false, devices }, sent: { id: string; kind: string; subject?: string }[] = [];
  const get = api.GET.bind(api), post = api.POST.bind(api);
  const device = (id: string) => ({ id, current: id === "here", method: "code", opened_at: "2026-12-01T00:00:00Z" });
  vi.spyOn(api, "GET").mockImplementation(((path: string, ...rest: unknown[]) => path === "/v1/management/sessions" && held.devices
    ? Promise.resolve({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: held.devices.map(device), complete: true, next_cursor: null } }, response: new Response() })
    : path === "/v1/management/identities"
    ? held.silent ? Promise.reject(new Error("no answer")) : Promise.resolve({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: [{ id: held.who, display_name: "Ines", recognition: held.recognition }] } }, response: new Response() })
    : (get as (...a: unknown[]) => unknown)(path, ...rest)) as never);
  vi.spyOn(api, "POST").mockImplementation(((path: string, init: { body: { id: string; kind: string } }) => {
    if (path === "/v1/sign-in/session" && checking) return checking.then(() => (post as (...a: unknown[]) => unknown)(path, init));
    if (path !== "/v1/management/operations") return (post as (...a: unknown[]) => unknown)(path, init);
    sent.push(init.body);
    const { status, body } = replies.shift()!, response = new Response(null, { status });
    return Promise.resolve(status < 400 ? { data: body, response } : { error: body, response });
  }) as never);
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  await act(async () => root!.render(<QueryClientProvider client={client}><YouPage /><ProofAsked /></QueryClientProvider>));
  await sees(() => expect(["success", "error"]).toContain(client.getQueryState(["recognition"])?.status));
  // An answer is told to the page a moment after it came.
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  return { held, sent, session, client };
}
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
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

beforeEach(() => { (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true; });
afterEach(async () => { await act(async () => root?.unmount()); box.remove(); vi.restoreAllMocks(); checking = null; });

test("turning recognition off is asked once more, with what is deleted, before anything is sent", async () => {
  const { held, sent } = await open({ state: "on", since: null }, [done]);
  await press(lever());
  expect(sent).toEqual([]);
  expect(box.textContent).toContain("deletes what she learned of your face");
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
  await write("acct", "+85200000000");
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
  await write("acct", "+85200000000");
  await send();
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  await write("code", "246810");
}

test("somebody else who signs in for the proof ends the page, and nothing is sent for them", async () => {
  const { held, sent, session } = await open({ state: "off", since: null }, [asks]);
  await toCode();
  held.who = "person-other";
  await send();
  await sees(() => expect(session.get()).toMatchObject({ person: null, sure: false }));
  expect(sent).toHaveLength(1);
});

test("the page ends for somebody else also when the window was closed while the code was looked at", async () => {
  const { held, sent, session } = await open({ state: "off", since: null }, [asks]);
  let answered = () => {};
  checking = new Promise((go) => { answered = go; });
  await toCode();
  await send();
  await press(button("close"));
  expect(session.get().person).toBe("person-you");
  held.who = "person-other";
  answered();
  await sees(() => expect(session.get()).toMatchObject({ person: null, sure: false }));
  expect(sent).toHaveLength(1);
});

test("where Nora cannot say who signed in the page is nobody's", async () => {
  const { held, sent, session } = await open({ state: "off", since: null }, [asks]);
  await toCode();
  held.silent = true;
  await send();
  await sees(() => expect(session.get().person).toBeNull());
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

const signOuts = () => [...box.querySelectorAll("button")].filter((b) => b.textContent === "Sign it out");
const refusedAs = (reason: string): Reply => ({ status: 200, body: { outcome: "rejected", payload: { reason } } });

test("a device that was signed out leaves the list, which is read again, and so does one that had ended already", async () => {
  for (const reply of [done, refusedAs("no_such_session")]) {
    const { held } = await open({ state: "on", since: null }, [reply], ["here", "tablet"]);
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
  const { held, sent } = await open({ state: "on", since: null }, [{ status: 503, body: { outcome: "unavailable" } }, done], ["here", "tablet"]);
  await sees(() => expect(signOuts()).toHaveLength(1));
  await press(signOuts()[0]);
  await sees(() => expect(box.querySelector(".danger")?.textContent).toContain("Nora did not answer"));
  expect(signOuts()).toHaveLength(1);
  held.devices = ["here"];
  await press(signOuts()[0]);
  await sees(() => expect(signOuts()).toHaveLength(0));
  expect([sent.length, new Set(sent.map((s) => s.id)).size, sent[0]!.subject]).toEqual([2, 1, "tablet"]);
});
