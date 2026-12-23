import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("glisse", () => ({
  Modal: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? <div role="dialog">{children}</div> : null), SegmentedControl: () => null,
  Switch: ({ checked, disabled, onCheckedChange }: { checked: boolean; disabled?: boolean; onCheckedChange: (on: boolean) => void }) => <button role="switch" aria-checked={checked} disabled={disabled} onClick={() => onCheckedChange(!checked)} />,
}));

type Device = { id: string; label: string; session: string; added_at: string; current: boolean };
let root: Root | undefined, el: HTMLElement, devices: Device[], posts: Record<string, unknown>[], subscribed: string | null, asked: ReturnType<typeof vi.fn>, unread: boolean, unproven: boolean;
const KEY = "BAAB-_8";

/** A browser that answers its own question so, and that a push service gives an address. */
function browser(says: NotificationPermission, stands: NotificationPermission = "default") {
  asked = vi.fn(async () => { Object.assign(Notification, { permission: says }); return says; });
  vi.stubGlobal("Notification", Object.assign(class {}, { permission: stands, requestPermission: asked }));
  vi.stubGlobal("PushManager", class {});
  const sub = () => subscribed && { endpoint: subscribed, unsubscribe: async () => { subscribed = null; return true; } };
  const pushManager = { getSubscription: async () => sub(), subscribe: async ({ applicationServerKey: key }: { applicationServerKey: Uint8Array }) => { expect([...key]).toEqual([4, 0, 1, 251, 255]); subscribed = "https://push.example/1"; return sub(); } };
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { getRegistration: async () => ({ pushManager }), addEventListener: () => {}, removeEventListener: () => {} } });
}

async function open(notification_key: string | null = KEY) {
  const answer = (body: object, status = 200) => new Response(JSON.stringify({ when: "2026-12-24T00:00:00Z", from: {}, ...body }), { status, headers: { "Content-Type": "application/json" } });
  const list = (items: object[]) => answer({ outcome: "ok", payload: { items, order: "id", complete: true, next_cursor: null } });
  vi.stubGlobal("fetch", async (r: Request) => {
    if (r.url.endsWith("/sign-in/passkey")) return Response.json({ ceremony: "c1", options: {} });
    if (r.url.endsWith("/sign-in/proof")) { posts.push((await r.json()) as Record<string, unknown>); unproven = false; return Response.json({ person: { id: "a", name: "Ines" }, operator: false }); }
    if (r.method === "POST") {
      const op = (await r.json()) as { kind: string; label: string; subject: string; endpoint: string };
      posts.push(op);
      if (unproven && op.kind === "add_notified_device") return Response.json({ error: "fresh_proof_required", step: "second_factor", steps: ["passkey"] }, { status: 403 });
      if (op.kind === "add_notified_device") devices.push({ id: "d1", label: op.label, session: "s1", added_at: "2026-12-24T00:00:00Z", current: true });
      if (op.kind === "remove_notified_device") devices = devices.filter((d) => d.id !== op.subject);
      return answer({ outcome: "complete", payload: { id: "op", kind: op.kind, subject: "d1", outcome: "complete", reason: null, recorded_at: "2026-12-24T00:00:00Z" } });
    }
    if (r.url.endsWith("/notified-devices")) return unread ? answer({ outcome: "unavailable", payload: null }, 503) : list(devices);
    return list([{ id: "installation", timezone: "Asia/Hong_Kong", map_seconds: null, uploads: null, notification_key }]);
  });
  const [{ Notify }, session, { useRings }, { ProofAsked }] = await Promise.all([import("./Notify"), import("../shell/session"), import("../shell/rings"), import("../shell/proof")]);
  const Page = () => { useRings("a"); return <><Notify /><ProofAsked /></>; };
  session.present({ person: { id: "a", name: "Ines" }, operator: false });
  el = document.body.appendChild(document.createElement("div"));
  await act(async () => (root = createRoot(el)).render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Page /></QueryClientProvider>));
  return session;
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()));
const turn = () => el.querySelector<HTMLButtonElement>("[role=switch]")!;

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  [devices, posts, subscribed, unread, unproven] = [[], [], null, false, false];
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  Reflect.deleteProperty(navigator, "serviceWorker");
  vi.restoreAllMocks(); vi.unstubAllEnvs(); vi.unstubAllGlobals();
});

test("the browser is asked on the press alone, Nora gets its address and nothing else of it, and signing out gives the address back", async () => {
  browser("granted");
  const { signedOut } = await open();
  await sees(() => expect(turn().getAttribute("aria-checked")).toBe("false"));
  expect(asked).not.toHaveBeenCalled();
  await act(async () => turn().click());
  await sees(() => expect(turn().getAttribute("aria-checked")).toBe("true"));
  expect(posts).toEqual([{ id: expect.any(String), kind: "add_notified_device", endpoint: "https://push.example/1", label: expect.any(String) }]);
  await act(async () => signedOut());
  await sees(() => expect(subscribed).toBeNull());
});

test("where Nora wants to know that it is them, a passkey is shown and the same asking goes on; whoever leaves it gives the address back", async () => {
  browser("granted");
  vi.stubGlobal("PublicKeyCredential", { parseRequestOptionsFromJSON: (o: object) => o });
  const bytes = new Uint8Array([1]).buffer, get = vi.fn(async () => ({ rawId: bytes, response: { clientDataJSON: bytes, authenticatorData: bytes, signature: bytes, userHandle: bytes } }));
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get } });
  unproven = true;
  const { signedOut } = await open(), press = (name: string) => act(async () => [...el.querySelectorAll("button")].find((b) => b.textContent === name)!.click());
  await sees(() => expect(turn()).not.toBeNull());
  await act(async () => turn().click());
  await sees(() => expect([el.querySelector("[role=dialog]")?.textContent?.includes("Use your passkey"), subscribed]).toEqual([true, "https://push.example/1"]));
  await press("Leave it as it is");
  await sees(() => expect([el.querySelector("[role=dialog]"), turn().getAttribute("aria-checked"), subscribed, el.querySelector("[role=alert]")]).toEqual([null, "false", null, null]));
  posts = [];
  await act(async () => turn().click());
  await sees(() => expect(el.querySelector("[role=dialog]")).not.toBeNull());
  await press("Use your passkey");
  await sees(() => expect([el.querySelector("[role=dialog]"), turn().getAttribute("aria-checked"), devices.length]).toEqual([null, "true", 1]));
  expect(posts.map((p) => p.kind)).toEqual(["add_notified_device", "passkey", "add_notified_device"]);
  expect([posts[2]!.id, get.mock.calls.length]).toEqual([posts[0]!.id, 1]);
  await act(async () => signedOut());
  await sees(() => expect(subscribed).toBeNull());
});

test("turned off, Nora forgets the device and the browser its address", async () => {
  browser("granted", "granted");
  subscribed = "https://push.example/1";
  devices = [{ id: "d1", label: "Chrome, Mac", session: "s1", added_at: "2026-12-24T00:00:00Z", current: true }];
  await open();
  await sees(() => expect(turn()?.getAttribute("aria-checked")).toBe("true"));
  await act(async () => turn().click());
  await sees(() => expect([turn().getAttribute("aria-checked"), subscribed, posts.map((p) => [p.kind, p.subject])]).toEqual(["false", null, [["remove_notified_device", "d1"]]]));
});

test("a browser that says no is told of calmly, and nothing goes to Nora", async () => {
  browser("denied");
  await open();
  await sees(() => expect(turn()).not.toBeNull());
  await act(async () => turn().click());
  await sees(() => expect([el.textContent!.includes("Your browser blocks notices from this site."), turn(), posts]).toEqual([true, null, []]));
});

test("where this Nora tells no device nothing is offered, and a browser that cannot be told says so without a switch", async () => {
  browser("granted");
  await open(null);
  await act(async () => new Promise((go) => setTimeout(go, 50)));
  expect(el.childElementCount).toBe(0);
  await act(async () => root!.unmount());
  vi.unstubAllGlobals();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  Reflect.deleteProperty(navigator, "serviceWorker");
  vi.resetModules();
  await open();
  await sees(() => expect([el.textContent!.includes("This browser can't be told."), turn()]).toEqual([true, null]));
});

test("that the devices cannot be read is said, and never shown as off", async () => {
  browser("granted");
  unread = true;
  await open();
  await sees(() => expect([el.querySelector(".note.bad")?.textContent?.includes("Which devices are told"), turn()]).toEqual([true, null]));
});

test("an address that changed while the portal was closed goes to Nora when it opens, for the device that is here", async () => {
  browser("granted", "granted");
  subscribed = "https://push.example/2";
  localStorage.setItem("nora/a/rings", "https://push.example/1");
  devices = [{ id: "d0", label: "Safari, iPhone", session: "s0", added_at: "2026-12-24T00:00:00Z", current: false }, { id: "d1", label: "Chrome, Mac", session: "s1", added_at: "2026-12-24T00:00:00Z", current: true }];
  await open();
  await sees(() => expect(posts).toMatchObject([{ kind: "renew_notified_device", subject: "d1", endpoint: "https://push.example/2" }]));
  await sees(() => expect(localStorage.getItem("nora/a/rings")).toBe("https://push.example/2"));
});
