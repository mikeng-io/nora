// Passkeys and the authenticator app, in the build that asks Nora. The browser's own window is a stand-in: what a real device does is not tried here.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("glisse", () => ({ SegmentedControl: () => null, Modal: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? <div role="dialog">{children}</div> : null) }));

const WHEN = "2026-12-01T00:00:00Z";
type Body = Record<string, unknown> & { kind?: string; id?: string };
type Reply = { status?: number; body: object };
let root: Root, box: HTMLElement, asked: { path: string; body: Body }[], proofs: object[], ways: object, replies: Record<string, Reply[]>;
const made = vi.fn(), shown = vi.fn();
const failure = (name: string) => Object.assign(new Error(name), { name });
const bytes = (...all: number[]) => new Uint8Array(all).buffer;
const NEW = { rawId: bytes(251, 255, 1), response: { clientDataJSON: bytes(1), attestationObject: bytes(2) } };
const OLD = { rawId: bytes(7), response: { clientDataJSON: bytes(1), authenticatorData: bytes(2), signature: bytes(3), userHandle: bytes(4) } };
const phone = { id: "passkey:0a1b2c3d4e5f", kind: "passkey", label: "This phone", added_at: WHEN, removable: true, reason: null };

beforeEach(async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("PublicKeyCredential", { parseRequestOptionsFromJSON: (o: object) => ({ read: o }), parseCreationOptionsFromJSON: (o: object) => ({ read: o }) });
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { create: made, get: shown } });
  made.mockReset().mockResolvedValue(NEW);
  shown.mockReset().mockResolvedValue(OLD);
  asked = []; proofs = []; replies = {};
  ways = { code_platforms: ["signal"], passkey: true, providers: [] };
  const { api } = await import("../api/client");
  vi.spyOn(api, "GET").mockImplementation((async (path: string) => ({ data: { outcome: "ok", when: WHEN, payload: { items: path.endsWith("/proofs") ? proofs : [], complete: true, next_cursor: null, order: "id" } }, response: new Response() })) as never);
  vi.spyOn(api, "POST").mockImplementation((async (path: string, { body }: { body: Body }) => {
    if (path === "/v1/sign-in/ways") return { data: ways, response: new Response() };
    asked.push({ path, body });
    const { status = 200, body: said } = replies[path]!.shift()!, response = new Response(null, { status });
    return status < 400 ? { data: said, response } : { error: said, response };
  }) as never);
  const [{ Proofs }, { ProofAsked }, { session }] = await Promise.all([import("./Proofs"), import("../shell/proof"), import("../shell/session")]);
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
  draw = () => act(async () => root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Proofs /><ProofAsked /></QueryClientProvider>));
});
let draw: () => Promise<void>;
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 4_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => button(name)!.click());
const submitted = () => act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
const write = (value: string) => act(async () => {
  const field = box.querySelector("form input")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});
const OPEN = "/v1/sign-in/new-proof", DO = "/v1/management/operations", PROVE = "/v1/sign-in/proof";
const ceremony: Reply = { body: { ceremony: "c-1", options: { challenge: "x" }, secret: null, qr: null } };
const app: Reply = { body: { ceremony: "c-2", options: null, secret: "ABCDEFGH", qr: "data:image/png;base64,AA" } };
const complete: Reply = { body: { outcome: "complete" } }, silence: Reply = { status: 503, body: { outcome: "unavailable" } };
async function begun() {
  await draw();
  await sees(() => expect(button("Add a passkey")).toBeDefined());
  await press("Add a passkey");
  await sees(() => expect(button("Make the passkey")).toBeDefined());
}

test("a passkey is made of what Nora asked for, sent as bytes in letters, and shown as added only once she says so", async () => {
  replies = { [OPEN]: [ceremony], [DO]: [complete] };
  await begun();
  expect(made).not.toHaveBeenCalled();
  expect(box.textContent).not.toContain("Nora has added it");
  await write("  My phone ");
  proofs = [{ ...phone, label: "My phone" }];
  await submitted();
  await sees(() => expect(box.textContent).toContain("Nora has added it."));
  expect(made).toHaveBeenCalledWith({ signal: expect.any(AbortSignal), publicKey: { read: { challenge: "x" } } });
  expect(asked.at(-1)).toEqual({ path: DO, body: { id: expect.any(String), kind: "add_proof", subject: "c-1", code: null, label: "My phone", credential: { id: "-_8B", rawId: "-_8B", type: "public-key", response: { clientDataJSON: "AQ", attestationObject: "Ag" } } } });
  await sees(() => expect(box.querySelector(".rows b")?.textContent).toBe("My phone"));
});

test("closing the browser's window is told calmly, sends nothing and can be tried again", async () => {
  replies = { [OPEN]: [ceremony] };
  await begun();
  made.mockRejectedValue(failure("NotAllowedError"));
  await submitted();
  await sees(() => expect(box.querySelector("form [role=status]")?.textContent).toBe("No passkey this time. You can try again."));
  expect([box.querySelector("[role=alert]"), button("Make the passkey")!.disabled, asked.length]).toEqual([null, false, 1]);
  made.mockRejectedValue(failure("InvalidStateError"));
  await submitted();
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("This device already has a passkey for Nora."));
  expect(asked).toHaveLength(1);
});

test("whoever leaves while the browser's window waits has no passkey added, however it ends, and the window is closed", async () => {
  const begins = async () => {
    let answer = (_: unknown) => {};
    made.mockImplementation(() => new Promise((go) => { answer = go; }));
    await press("Add a passkey");
    await sees(() => expect(button("Make the passkey")).toBeDefined());
    await submitted();
    const { signal } = made.mock.lastCall![0] as { signal: AbortSignal };
    expect(signal.aborted).toBe(false);
    return { signal, answers: () => act(async () => { answer(NEW); await new Promise((go) => setTimeout(go, 30)); }) };
  };
  replies = { [OPEN]: [ceremony, ceremony, ceremony] };
  await draw();
  await sees(() => expect(button("Add a passkey")).toBeDefined());
  const left = await begins();
  button("Don't add it")!.focus();
  await press("Don't add it");
  expect([left.signal.aborted, document.activeElement]).toEqual([true, button("Add a passkey")]);
  await left.answers();
  const { session } = await import("../shell/session");
  const changed = await begins();
  await act(async () => session.set({ ...session.get(), person: "person-other" }));
  await changed.answers();
  await press("Don't add it");
  await act(async () => session.set({ ...session.get(), person: "person-you" }));
  const page = await begins();
  await act(async () => root.unmount());
  expect(page.signal.aborted).toBe(true);
  await page.answers();
  expect(asked.filter((a) => a.path === DO)).toEqual([]);
  root = createRoot(box);
});

test("after one was added the keyboard is on it", async () => {
  proofs = [phone];
  replies = { [OPEN]: [ceremony], [DO]: [complete] };
  await begun();
  box.querySelector<HTMLElement>("#k-word")!.focus();
  proofs = [phone, { ...phone, id: "passkey:new", label: "Laptop" }];
  await submitted();
  await sees(() => expect(document.activeElement?.getAttribute("aria-describedby")).toBe("k-passkey:new k-passkey:new-line"));
});

test("where Nora does not answer, the passkey that was made is sent again as the same operation, and no second one is made", async () => {
  replies = { [OPEN]: [ceremony], [DO]: [silence, complete] };
  await begun();
  await submitted();
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toContain("Nora did not answer"));
  expect(box.textContent).not.toContain("Nora has added it");
  await sees(() => expect(button("Try again")).toBeDefined());
  await submitted();
  await sees(() => expect(box.textContent).toContain("Nora has added it."));
  expect([made.mock.calls.length, asked[1]!.body.id === asked[2]!.body.id]).toEqual([1, true]);
});

test("one that Nora refuses is not added, and only a new beginning leads on", async () => {
  replies = { [OPEN]: [ceremony, { body: { ...ceremony.body, ceremony: "c-9" } }], [DO]: [{ body: { outcome: "rejected", payload: { reason: "proof_refused" } } }] };
  await begun();
  await submitted();
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not take it. Begin again."));
  await submitted();
  await sees(() => expect(button("Make the passkey")).toBeDefined());
  expect([asked.map((a) => a.path), box.textContent!.includes("Nora has added it")]).toEqual([[OPEN, DO, OPEN], false]);
});

test("before one is made Nora wants proof, by any way she names, and then it goes on by itself", async () => {
  proofs = [phone];
  replies = { [OPEN]: [{ status: 403, body: { error: "fresh_proof_required", step: "second_factor", steps: ["passkey", "second_factor"] } }, ceremony], "/v1/sign-in/passkey": [{ body: { ceremony: "p-1", options: { rpId: "x" } } }], [PROVE]: [{ body: { until: WHEN } }] };
  await draw();
  await sees(() => expect(button("Add a passkey")).toBeDefined());
  await press("Add a passkey");
  await sees(() => expect(button("Use your passkey")).toBeDefined());
  expect(box.querySelector("[role=dialog] input")!.getAttribute("autocomplete")).toBe("one-time-code");
  expect(made).not.toHaveBeenCalled();
  await press("Use your passkey");
  await sees(() => expect(button("Make the passkey")).toBeDefined());
  expect(asked.find((a) => a.path === PROVE)!.body).toEqual({ kind: "passkey", ceremony: "p-1", credential: { id: "Bw", rawId: "Bw", type: "public-key", response: { clientDataJSON: "AQ", authenticatorData: "Ag", signature: "Aw", userHandle: "BA" } } });
});

test("somebody who may set up the first one only with whoever runs Nora is told so, with nothing to press but leaving", async () => {
  replies = { [OPEN]: [{ status: 403, body: { error: "fresh_proof_required", step: "second_factor", steps: [], reason: "set_up_at_host" } }] };
  await draw();
  await sees(() => expect(button("Add a passkey")).toBeDefined());
  await press("Add a passkey");
  await sees(() => expect(box.querySelector("[role=dialog]")?.textContent).toContain("Whoever runs this Nora has to set up the first one with you"));
  expect([...box.querySelectorAll("[role=dialog] button")].map((b) => b.textContent)).toEqual(["Leave it as it is"]);
});

test("the app's secret is on the page while it is set up, and gone once it is added or left", async () => {
  replies = { [OPEN]: [app, app], [DO]: [{ body: { outcome: "rejected", payload: { reason: "proof_refused" } } }, complete] };
  await draw();
  const secret = () => [box.innerHTML.includes("ABCD EFGH"), !!box.querySelector("img.qr")];
  await sees(() => expect(button("Add an authenticator app")).toBeDefined());
  await press("Add an authenticator app");
  await sees(() => expect(secret()).toEqual([true, true]));
  await press("Don't add it");
  expect(secret()).toEqual([false, false]);
  await press("Add an authenticator app");
  await sees(() => expect(secret()).toEqual([true, true]));
  await write("12 34 56");
  await submitted();
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toContain("That code did not fit"));
  expect(secret()).toEqual([true, true]);
  proofs = [{ ...phone, id: "second_factor:0a1b2c3d4e5f", kind: "second_factor", label: null }];
  await write("654321");
  await submitted();
  await sees(() => expect(box.textContent).toContain("Nora has added it."));
  await sees(() => expect(button("Add an authenticator app")).toBeUndefined());
  expect([secret(), button("Add an authenticator app"), asked.at(-1)!.body]).toEqual([[false, false], undefined, expect.objectContaining({ kind: "add_proof", subject: "c-2", code: "654321", credential: null })]);
  expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, history.state])).not.toMatch(/ABCD|654321/);
});

test("the last one of somebody who looks after something stands without a button and says why; one Nora cannot tell of has none either", async () => {
  proofs = [{ ...phone, removable: false, reason: "last_proof" }, { ...phone, id: "passkey:b", label: null, removable: null }];
  await draw();
  await sees(() => expect(box.querySelectorAll(".rows > li")).toHaveLength(2));
  const [last, unsure] = box.querySelectorAll(".rows > li");
  expect([last!.querySelector("button"), last!.textContent, unsure!.querySelector("button"), unsure!.textContent]).toEqual([null, expect.stringContaining("The last one has to stay"), null, expect.stringContaining("Nora can't tell right now")]);
});

test("a browser that cannot be asked for a passkey offers none and says so", async () => {
  vi.stubGlobal("PublicKeyCredential", undefined);
  await draw();
  await sees(() => expect(box.textContent).toContain("This browser can't use passkeys here."));
  expect(button("Add a passkey")).toBeUndefined();
  expect(button("Add an authenticator app")).toBeDefined();
});

test("where this Nora has no passkeys, none is offered", async () => {
  ways = { code_platforms: ["signal"], passkey: false, providers: [] };
  await draw();
  await sees(() => expect(button("Add an authenticator app")).toBeDefined());
  expect([button("Add a passkey"), box.textContent!.includes("This browser")]).toEqual([undefined, false]);
});

test("an app that is set up again after it was removed is shown again, though it has the id it had", async () => {
  const one = { ...phone, id: "second_factor:0a1b2c3d4e5f", kind: "second_factor", label: null };
  proofs = [one, phone];
  replies = { [DO]: [complete, complete], [OPEN]: [app] };
  await draw();
  await sees(() => expect(button("Remove")).toBeDefined());
  await press("Remove");
  proofs = [phone];
  await press("Remove it");
  await sees(() => expect(button("Add an authenticator app")).toBeDefined());
  await press("Add an authenticator app");
  await sees(() => expect(box.querySelector("form")).not.toBeNull());
  proofs = [one, phone];
  await write("654321");
  await submitted();
  await sees(() => expect(box.querySelectorAll(".rows > li")).toHaveLength(2));
});
