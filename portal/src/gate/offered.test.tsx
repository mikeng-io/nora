// What the portal offers: over the sample all that is drawn, and with Nora herself only what has something behind it.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

let box: HTMLElement, root: Root | undefined;
beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** A page as somebody signed in sees it, whose answers come from the sample in either build. */
async function open(to: string, real: boolean, search = {}, ways: object | null | undefined = undefined) {
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("EventSource", class { close() {} });
    vi.stubGlobal("fetch", async (request: Request) => ways !== undefined && request.url.endsWith("/ways") ? new Response(JSON.stringify(ways ?? { error: "unavailable" }), { status: ways ? 200 : 503, headers: { "Content-Type": "application/json" } }) : (await import("../api/sample/fetch")).sampleFetch(request));
  }
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: to as never, search: search as never })));
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 4_000 });
const buttons = () => [...box.querySelectorAll("button")].map((b) => b.textContent);

const WAYS = ["Use a passkey", "Continue with Discord"];

test("the sample's sign-in asks which way", async () => {
  await open("/sign-in", false);
  await sees(() => expect(buttons()).toEqual(expect.arrayContaining(WAYS)));
  expect(box.querySelector("#acct")).toBeNull();
});

const BY_CODE = { code_platforms: ["signal"], passkey: false, providers: ["elsewhere"] };
/** A browser that can be asked for a passkey, and what comes of it. */
function browser(get: () => Promise<unknown>) {
  vi.stubGlobal("PublicKeyCredential", { parseRequestOptionsFromJSON: (o: object) => o });
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get } });
}
const ANSWER = { rawId: new ArrayBuffer(1), response: { clientDataJSON: new ArrayBuffer(1), authenticatorData: new ArrayBuffer(1), signature: new ArrayBuffer(1), userHandle: new ArrayBuffer(1) } };
const press = (name: string) => act(async () => [...box.querySelectorAll("button")].find((b) => b.textContent === name)!.click());

test("Nora's own sign-in begins with a code where that is the one way, sends it only where she can, and offers no other", async () => {
  await open("/sign-in", true, {}, BY_CODE);
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  expect(buttons().filter((b) => WAYS.includes(b) || b === "Another way" || b === "WhatsApp")).toEqual([]);
});

test("a passkey is offered only where Nora takes one and the browser can be asked", async () => {
  await open("/sign-in", true, {}, { ...BY_CODE, passkey: true });
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  expect(buttons()).not.toContain("Use a passkey");
  await act(async () => root?.unmount());
  vi.resetModules();
  browser(async () => ANSWER);
  await open("/sign-in", true);
  await sees(() => expect(buttons()).toEqual(["Use a passkey", "Nora sends me a code", "Continue with Discord"]));
});

test("closing the browser's window leaves everything as it was, calmly; a passkey that Nora takes signs in", async () => {
  let get = async (): Promise<unknown> => { throw Object.assign(new Error(), { name: "NotAllowedError" }); };
  browser(() => get());
  await open("/sign-in", true);
  const { demo } = await import("../api/demo");
  demo.signedIn.set(false);
  await sees(() => expect(buttons()).toContain("Use a passkey"));
  await press("Use a passkey");
  await sees(() => expect(box.querySelector(".box [role=status]")?.textContent).toBe("No passkey this time. You can try again."));
  expect([box.querySelector("[role=alert]"), location.pathname, demo.signedIn.get()]).toEqual([null, "/sign-in", false]);
  get = async () => ANSWER;
  await press("Use a passkey");
  await sees(() => expect(location.pathname).toBe("/"));
});

test("a passkey that still waits signs nobody in once the person went on with a code", async () => {
  let answer = (_: unknown) => {}, signal: AbortSignal | undefined;
  const asked: string[] = [];
  vi.stubGlobal("PublicKeyCredential", { parseRequestOptionsFromJSON: (o: object) => o });
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get: (o: { signal: AbortSignal }) => { signal = o.signal; return new Promise((go) => { answer = go; }); } } });
  await open("/sign-in", true);
  const { api } = await import("../api/client"), post = api.POST.bind(api) as (...a: unknown[]) => Promise<never>;
  vi.spyOn(api, "POST").mockImplementation(((path: string, init: object) => { asked.push(path); return post(path, init); }) as never);
  await sees(() => expect(buttons()).toContain("Use a passkey"));
  await press("Use a passkey");
  await sees(() => expect(signal).toBeDefined());
  await press("Nora sends me a code");
  expect(signal!.aborted).toBe(true);
  await act(async () => { answer(ANSWER); await new Promise((go) => setTimeout(go, 50)); });
  expect([asked, location.pathname, !!box.querySelector("#acct")]).toEqual([["/v1/sign-in/passkey"], "/sign-in", true]);
});

test("where the ways cannot be read, or there is none, it says so and offers no form", async () => {
  await open("/sign-in", true, {}, { ...BY_CODE, code_platforms: [] });
  await sees(() => expect(box.textContent).toContain("There is no way to sign in here yet."));
  expect(box.querySelector("form")).toBeNull();
  await act(async () => root?.unmount());
  vi.resetModules();
  await open("/sign-in", true, {}, null);
  await vi.waitFor(() => act(async () => expect(box.textContent).toContain("The ways to sign in can't be read right now.")), { timeout: 8_000 });
  expect([box.querySelector("form"), buttons()]).toEqual([null, ["Try again"]]);
});

test("notices to a device are offered only over the sample, and what one proves oneself with in both", async () => {
  // This browser cannot be asked for a passkey, so with Nora herself none can be added.
  const offered = async (real: boolean) => {
    await open("/you", real, { view: "control" });
    // The passkeys stand in the same card as the devices, and are drawn with it or not at all.
    await sees(() => expect(box.textContent).toContain("This device"));
    const passkey = [box.textContent!.includes("Passkeys"), buttons().includes("Add a passkey")];
    const { router } = await import("../router");
    await act(async () => void (await router.navigate({ to: "/settings" as never })));
    await sees(() => expect(box.textContent).toContain("Settings"));
    await sees(() => expect(box.querySelector("[aria-labelledby=moving]")).not.toBeNull());
    return [...passkey, !!box.querySelector("[aria-labelledby=notify]")];
  };
  expect(await offered(false)).toEqual([true, true, true]);
  await act(async () => root?.unmount());
  vi.resetModules();
  expect(await offered(true)).toEqual([true, false, false]);
});
