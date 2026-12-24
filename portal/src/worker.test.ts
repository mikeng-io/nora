import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, vi } from "vitest";

const code = readFileSync(join(import.meta.dirname, "../worker.js"), "utf8");
type Asked = { request: { method: string; mode: string; url: string }; respondWith: (answer: Promise<Response>) => void };

/** The worker on a device that holds these versions, oldest first, of which it is the first; the last may still wait for its turn. What it answers and what it asked the server for; undefined where it lets a request pass. */
async function answers({ path = "/you", mode = "navigate", versions = ["1"], waiting = false, assets = {} as Record<string, string> } = {}) {
  const heard: Record<string, (e: Asked) => void> = {}, server = vi.fn(async () => new Response("from the server"));
  const names = ["notice", ...versions.map((v) => `app-${v}`)];
  const match = async (of: string | Request, { cacheName }: { cacheName?: string } = {}) => {
    const url = typeof of === "string" ? of : new URL(of.url).pathname, own = assets[url];
    if (own) return new Response(own);
    return url === "/" && cacheName && names.includes(cacheName) ? new Response(cacheName) : undefined;
  };
  const caches = { match, open: async () => ({ put: async () => {} }), keys: async () => names };
  new Function("APP", "addEventListener", "caches", "fetch", "location", "registration", code)({ version: "1", files: [] }, (on: string, l: (e: Asked) => void) => { heard[on] = l; }, caches, server, { origin: "https://nora.example" }, { waiting: waiting ? {} : null });
  let answer: Promise<Response> | undefined;
  heard.fetch!({ request: { method: "GET", mode, url: `https://nora.example${path}` }, respondWith: (a) => { answer = a; } });
  return answer && [await (await answer).text(), server.mock.calls.length];
}

test("a page opens from the device without a word to the server, whichever its address is, and from the server where none is kept", async () => {
  expect(await answers()).toEqual(["app-1", 0]);
  expect(await answers({ path: "/threads/a" })).toEqual(["app-1", 0]);
  expect(await answers({ versions: [] })).toEqual(["from the server", 1]);
});

test("the page of a newer version is shown as soon as all of it is on the device, and not before", async () => {
  // What is still being taken in may lack a part.
  expect(await answers({ versions: ["1", "2"] })).toEqual(["app-1", 0]);
  expect(await answers({ versions: ["1", "2"], waiting: true })).toEqual(["app-2", 0]);
  // Its files are there too, whichever version took them in.
  expect(await answers({ path: "/assets/new.js", mode: "cors", versions: ["1", "2"], waiting: true, assets: { "/assets/new.js": "new" } })).toEqual(["new", 0]);
});

test("what the API gives to be opened is never answered with the app", async () => {
  expect(await answers({ path: "/v1/files/blobs/a" })).toBeUndefined();
  // Nor does it stand between the browser and the issuer, whose answers lead on to an app.
  expect(await answers({ path: "/oauth2/auth?client_id=example-app" })).toBeUndefined();
  // Nor the step that hands somebody on inside an app's frame, which a kept page would refuse; signing in itself is a page like any other.
  expect(await answers({ path: "/sign-in/issuer/login?login_challenge=c" })).toBeUndefined();
  expect(await answers({ path: "/sign-in" })).toEqual(["app-1", 0]);
  // Nor is the way back from a platform's sign-in, whose address holds what it answered.
  expect(await answers({ path: "/self-service/methods/oidc/callback?code=c&state=s" })).toBeUndefined();
});

/** The worker on a device: what it shows, which pages are open, and what it sends to Nora. */
function device({ words = null as object | null, open = [] as { url: string; postMessage: () => void; focus: () => void }[], devices = [] as object[] } = {}) {
  const heard: Record<string, (e: object) => void> = {}, shown: unknown[][] = [], sent: unknown[] = [], gone: string[] = [];
  const caches = { match: async (of: string, { cacheName }: { cacheName: string }) => (words && of === "/notice" && cacheName === "notice" ? new Response(JSON.stringify(words)) : undefined), open: async () => ({}), keys: async () => ["notice", "app-0", "app-1"], delete: async (name: string) => void gone.push(name) };
  const clients = { matchAll: async () => open, openWindow: vi.fn(), claim: vi.fn() };
  const registration = { showNotification: async (...all: unknown[]) => void shown.push(all), pushManager: { subscribe: async () => ({ endpoint: "https://push.example/new" }) } };
  const nora = async (to: string, init?: { body: string }) => { if (init) sent.push([to, JSON.parse(init.body)]); return new Response(JSON.stringify({ payload: { items: devices } })); };
  new Function("APP", "addEventListener", "caches", "fetch", "location", "clients", "registration", code)({ version: "1", files: [] }, (on: string, l: (e: object) => void) => { heard[on] = l; }, caches, nora, { origin: "https://nora.example" }, clients, registration);
  const tell = async (on: string, e: object = {}) => { let done: Promise<unknown> | undefined; heard[on]!({ ...e, waitUntil: (p: Promise<unknown>) => { done = p; } }); await done; };
  return { tell, shown, sent, gone, clients };
}

test("a version whose turn it is throws the older ones away, and has the page that brought it here in its care, so that the next one waits for it", async () => {
  const { tell, gone, clients } = device();
  await tell("activate");
  expect([gone, clients.claim.mock.calls.length]).toEqual([["app-0"], 1]);
});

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
