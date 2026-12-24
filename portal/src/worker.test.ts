import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, test, vi } from "vitest";

const code = readFileSync(join(import.meta.dirname, "../worker.js"), "utf8");
const KEPT = new Response("kept");
type Asked = { request: { method: string; mode: string; url: string }; respondWith: (answer: Promise<Response>) => void };

/** The worker with a server that gives this, and with the page kept or not. What it answers, or undefined where it lets a request pass. */
async function answers(server: () => Promise<Response>, { path = "/you", kept = true } = {}) {
  const heard: Record<string, (e: Asked) => void> = {};
  const caches = { match: async (of: string) => (kept && of === "/" ? KEPT : undefined), open: async () => ({}), keys: async () => [] };
  new Function("APP", "addEventListener", "caches", "fetch", "location", code)({ version: "1", files: [] }, (on: string, l: (e: Asked) => void) => { heard[on] = l; }, caches, server, { origin: "https://nora.example" });
  let answer: Promise<Response> | undefined;
  heard.fetch!({ request: { method: "GET", mode: "navigate", url: `https://nora.example${path}` }, respondWith: (a) => { answer = a; } });
  await vi.runAllTimersAsync();
  return answer;
}
const says = (status: number) => async () => ({ status }) as Response;

afterEach(() => { vi.useRealTimers(); });

test("a page opens from what is kept when the server is away, whoever says so for it, and any other answer is the server's own", async () => {
  vi.useFakeTimers();
  const got = async (status: number) => { const answer = await answers(says(status)); return answer === KEPT ? "kept" : answer?.status; };
  expect(await Promise.all([200, 404, 500, 501, 502, 503, 504, 520, 530].map(got))).toEqual([200, 404, 500, 501, "kept", "kept", "kept", "kept", "kept"]);
  expect(await answers(() => Promise.reject(new TypeError()))).toBe(KEPT);
  expect(await answers(() => new Promise(() => {}))).toBe(KEPT);
});

test("where no page is kept, the server is waited for and its own words are shown", async () => {
  vi.useFakeTimers();
  expect((await answers(says(502), { kept: false }))?.status).toBe(502);
  expect((await answers(() => new Promise((late) => setTimeout(late, 9_000, { status: 200 })), { kept: false }))?.status).toBe(200);
});

test("what the API gives to be opened is never answered with the app", async () => {
  vi.useFakeTimers();
  expect(await answers(says(502), { path: "/v1/files/blobs/a" })).toBeUndefined();
  // Nor does it stand between the browser and the issuer, whose answers lead on to an app.
  expect(await answers(says(502), { path: "/oauth2/auth?client_id=example-game" })).toBeUndefined();
  // Nor is the way back from a platform's sign-in, whose address holds what it answered.
  expect(await answers(says(502), { path: "/self-service/methods/oidc/callback?code=c&state=s" })).toBeUndefined();
});

/** The worker on a device: what it shows, which pages are open, and what it sends to Nora. */
function device({ words = null as object | null, open = [] as { url: string; postMessage: () => void; focus: () => void }[], devices = [] as object[] } = {}) {
  const heard: Record<string, (e: object) => void> = {}, shown: unknown[][] = [], sent: unknown[] = [];
  const caches = { match: async (of: string, { cacheName }: { cacheName: string }) => (words && of === "/notice" && cacheName === "notice" ? new Response(JSON.stringify(words)) : undefined), open: async () => ({}), keys: async () => [] };
  const clients = { matchAll: async () => open, openWindow: vi.fn() };
  const registration = { showNotification: async (...all: unknown[]) => void shown.push(all), pushManager: { subscribe: async () => ({ endpoint: "https://push.example/new" }) } };
  const nora = async (to: string, init?: { body: string }) => { if (init) sent.push([to, JSON.parse(init.body)]); return new Response(JSON.stringify({ payload: { items: devices } })); };
  new Function("APP", "addEventListener", "caches", "fetch", "location", "clients", "registration", code)({ version: "1", files: [] }, (on: string, l: (e: object) => void) => { heard[on] = l; }, caches, nora, { origin: "https://nora.example" }, clients, registration);
  const tell = async (on: string, e: object = {}) => { let done: Promise<unknown> | undefined; heard[on]!({ ...e, waitUntil: (p: Promise<unknown>) => { done = p; } }); await done; };
  return { tell, shown, sent, clients };
}

test("a notice says the same fixed words whatever came with it, in the language the page left them in", async () => {
  const data = { text: () => "Theo: the boiler is broken", json: () => ({ title: "Theo" }) };
  const plain = device();
  await plain.tell("push", { data });
  expect(plain.shown).toEqual([["Nora", { body: "Nora wrote to you.", tag: "nora", renotify: true, icon: "/icons/icon-192.png" }]]);
  const left = device({ words: { title: "Nora", body: "Nora 寫了訊息給你。" } });
  await left.tell("push", { data });
  expect(left.shown[0]).toMatchObject(["Nora", { body: "Nora 寫了訊息給你。" }]);
});

test("a notice that is pressed leads to the conversation, in the page that is open or in a new one", async () => {
  const at = (path: string) => ({ url: `https://nora.example${path}`, postMessage: vi.fn(), focus: vi.fn() });
  const [file, page] = [at("/v1/files/blobs/a"), at("/threads/a")], there = device({ open: [file, at("/sign-in"), page] }), none = device(), notification = { close: vi.fn() };
  await there.tell("notificationclick", { notification });
  expect([page.postMessage.mock.calls, page.focus.mock.calls.length, there.clients.openWindow.mock.calls.length, notification.close.mock.calls.length]).toEqual([[["talk"]], 1, 0, 1]);
  expect(file.postMessage).not.toHaveBeenCalled();
  const onlyFile = device({ open: [file] });
  await onlyFile.tell("notificationclick", { notification });
  expect([file.focus.mock.calls.length, onlyFile.clients.openWindow.mock.calls]).toEqual([0, [["/?talk"]]]);
  await none.tell("notificationclick", { notification });
  expect(none.clients.openWindow).toHaveBeenCalledWith("/?talk");
});

test("another address from the browser goes to Nora for the device of this session, and for no other", async () => {
  const change = { oldSubscription: { options: { applicationServerKey: new ArrayBuffer(1) } } };
  const here = device({ devices: [{ id: "a", current: false }, { id: "b", current: true }] }), gone = device({ devices: [{ id: "a", current: false }] });
  await here.tell("pushsubscriptionchange", change);
  expect(here.sent).toEqual([["/v1/management/operations", { id: expect.any(String), kind: "renew_notified_device", subject: "b", endpoint: "https://push.example/new" }]]);
  await gone.tell("pushsubscriptionchange", change);
  expect(gone.sent).toEqual([]);
});
