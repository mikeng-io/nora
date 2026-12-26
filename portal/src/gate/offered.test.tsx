// What the portal offers: over the sample all that is drawn, and with Nora herself only what has something behind it.
import type { QueryClient } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { onceDone } from "../testWait";

let box: HTMLElement, root: Root | undefined, cache: QueryClient | undefined;
/** What answers before the sample does. */
let door: { answer: (request: Request) => Promise<Response | undefined> } | undefined;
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
  door = undefined;
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** A page as somebody signed in sees it, whose answers come from the sample in either build. */
async function open(to: string, real: boolean, search = {}, ways: object | null | undefined = undefined) {
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("EventSource", class { close() {} });
    vi.stubGlobal("fetch", async (request: Request) => (await door?.answer(request)) ?? (ways !== undefined && request.url.endsWith("/ways") ? new Response(JSON.stringify(ways ?? { error: "unavailable" }), { status: ways ? 200 : 503, headers: { "Content-Type": "application/json" } }) : (await import("../api/sample/fetch")).sampleFetch(request)));
  }
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={(cache = newCache())}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: to as never, search: search as never })));
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 4_000 });
/** Until the sign-in page has read which ways there are. On a slow machine that is long after it opened. */
async function waysRead() {
  const { q } = await import("../api/queries");
  await sees(() => expect(cache!.getQueryData(q.ways.queryKey)).toBeDefined());
}
const buttons = () => [...box.querySelectorAll("button")].map((b) => b.textContent);

const WAYS = ["Use a passkey", "Continue with Discord"];

test("the sample's sign-in asks which way", async () => {
  await open("/sign-in", false);
  await sees(() => expect(buttons()).toEqual(expect.arrayContaining(WAYS)));
  expect(box.querySelector("#acct")).toBeNull();
});

test("whoever waits for the ways in is told so and about how long, and no longer than the wait lasts", async () => {
  let answer = (_: Response) => {};
  door = { answer: async ({ url }) => (url.endsWith("/ways") ? new Promise<Response>((r) => { answer = r; }) : undefined) };
  const waking = "she may need a few seconds to wake up, seldom more than ten";
  await open("/sign-in", true);
  await sees(() => expect(box.querySelector(".box .tacked")).not.toBeNull());
  await vi.waitFor(async () => { await act(async () => {}); expect(box.querySelector('.box [role="status"]')?.textContent).toContain(waking); }, { timeout: 2_000 });
  await act(async () => answer(new Response(JSON.stringify({ ...BY_CODE, code_platforms: [], providers: ["discord"] }), { headers: { "Content-Type": "application/json" } })));
  await sees(() => expect(buttons()).toEqual(["Continue with Discord"]));
  expect(box.textContent).not.toContain(waking);
});

const BY_CODE = { code_platforms: ["signal"], codes_unavailable: false, passkey: false, providers: ["elsewhere"] };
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
  await sees(() => expect(buttons()).toEqual(["Use a passkey", "Nora sends me a code", "Continue with Discord", "Continue with Telegram"]));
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
  // Only what is pressed is told below, and not what the page reads as it opens.
  await waysRead();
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
  await vi.waitFor(() => onceDone(() => expect(box.textContent).toContain("The ways to sign in can't be read right now.")), { timeout: 8_000 });
  expect([box.querySelector("form"), buttons()]).toEqual([null, ["Try again"]]);
});

const json = (body: object, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
/** The sign-in page of a Nora whose answers about the ways, and to a request for a code, can change while it is open. */
async function atDoor(ways: object) {
  localStorage.setItem("nora/country", "US");
  const now = {
    ways, sends: true, asked: [] as object[],
    async answer(request: Request): Promise<Response | undefined> {
      if (request.url.endsWith("/sign-in/ways")) return json(now.ways);
      if (!request.url.endsWith("/sign-in/code")) return undefined;
      now.asked.push((await request.clone().json()) as object);
      return now.sends ? json({ challenge_id: "c-1" }, 202) : json({ error: "unavailable" }, 503);
    },
  };
  door = now;
  await open("/sign-in", true);
  // What a test changes from here on is news to the page.
  await waysRead();
  return now;
}
const ask = async () => {
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  await act(async () => {
    const field = box.querySelector<HTMLInputElement>("#acct")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "2025550123");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
};
const NONE = { ...BY_CODE, code_platforms: [], codes_unavailable: true };

test("an app that stops working while the page is open is told, and the number is still there for the one that works", async () => {
  const door = await atDoor({ ...BY_CODE, code_platforms: ["signal", "whatsapp"] });
  door.ways = { ...BY_CODE, code_platforms: ["whatsapp"] };
  door.sends = false;
  await ask();
  await sees(() => expect([box.querySelector("[role=alert]")?.textContent, box.querySelector("label[for=acct]")?.textContent]).toEqual(["Nora can't send a code on Signal right now. Try again in a moment.", "Your WhatsApp number"]));
  expect(box.querySelector<HTMLInputElement>("#acct")!.value).toBe("(202) 555-0123");
  door.sends = true;
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  expect(door.asked).toEqual(["signal", "whatsapp"].map((platform) => ({ platform, account: "+12025550123" })));
  // The same for everybody, for nobody is told whether Nora knows the number.
  expect(box.textContent).toContain("It also has to be an account that Nora knows.");
});

test("while no app can send a code and there is no other way, the page says so, and goes on by itself once one can", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"], shouldAdvanceTime: true });
  try {
    const door = await atDoor(NONE);
    await sees(() => expect(box.textContent).toContain("Nora can't send codes right now"));
    expect([box.querySelector("form"), box.textContent!.includes("There is no way to sign in here yet.")]).toEqual([null, false]);
    door.ways = BY_CODE;
    await act(async () => void (await vi.advanceTimersByTimeAsync(21_000)));
    await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
    expect(box.textContent).not.toContain("Nora can't send codes right now");
  } finally {
    vi.useRealTimers();
  }
});

test("a code that was sent is still asked for after the app that brought it has stopped", async () => {
  const door = await atDoor(BY_CODE);
  await ask();
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  door.ways = NONE;
  const [{ q }, client] = [await import("../api/queries"), cache];
  await act(async () => void (await client!.refetchQueries({ queryKey: q.ways.queryKey })));
  // The page is told of an answer a moment after it came.
  await act(async () => void (await new Promise((told) => setTimeout(told, 50))));
  expect([client!.getQueryData(q.ways.queryKey), !!box.querySelector("#code")]).toEqual([NONE, true]);
  await press("Use another number or try again");
  expect([box.textContent!.includes("Nora can't send codes right now"), box.querySelector("form")]).toEqual([true, null]);
});

test("notices to a device are offered only over the sample, and what one proves oneself with in both", async () => {
  // This browser cannot be asked for a passkey, so with Nora herself none can be added.
  const offered = async (real: boolean) => {
    await open("/you", real, { view: "control" });
    // The passkeys stand in the same card as the devices, and are drawn with it or not at all.
    await sees(() => expect(box.textContent).toContain("This device"));
    // Once it is read which ways there are, there is the button or the word that this browser cannot.
    await sees(() => expect(buttons().includes("Add a passkey") || box.textContent!.includes("This browser")).toBe(true));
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
