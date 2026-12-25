// The way in and back: where somebody was going, what the form says and keeps, and where Back leads.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { wanted } from "./way";

let box: HTMLElement, root: Root | undefined;
beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  localStorage.clear();
  localStorage.setItem("nora/country", "HK");
  sessionStorage.clear();
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 8_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name)!;
const press = (name: string) => act(async () => button(name).click());
const field = (id: string) => box.querySelector<HTMLInputElement>(`#${id}`)!;
const write = (id: string, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(id), value);
  field(id).dispatchEvent(new Event("input", { bubbles: true }));
});
/** A number kept for examples, once the field for it has come. */
const account = async (number = "+12025550123") => { await sees(() => expect(field("acct")).not.toBeNull()); await write("acct", number); };
const send = () => act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
const at = () => location.pathname + location.search;

/** The portal at an address, as a link opens it. */
async function open(to: string, signedIn = false) {
  history.pushState(null, "", to);
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }, { demo }, { api }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("../api/demo"), import("../api/client")]);
  demo.signedIn.set(signedIn);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  return { router, demo, api };
}
async function signIn() {
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await press("Nora sends me a code");
  await account();
  await send();
  await sees(() => expect(field("code")).not.toBeNull());
  await write("code", "246 810");
  await send();
}

test("the form says how long one stays signed in, at the choice and again where the code is given", async () => {
  const stays = "You stay signed in here till";
  await open("/sign-in");
  await sees(() => expect(box.textContent).toContain(stays));
  await press("Nora sends me a code");
  expect(box.textContent).not.toContain(stays);
  await account();
  await send();
  await sees(() => expect(field("code").closest("form")!.textContent).toContain(stays));
});

test("only a page of this portal is a way back, however the link is written", () => {
  expect(["/documents/doc-hill?version=2&talk", "/circle?who=a#b", `${location.origin}/you`].map(wanted)).toEqual(["/documents/doc-hill?version=2&talk", "/circle?who=a#b", "/you"]);
  expect(["https://evil.example/you", "//evil.example", "/\\evil.example", "/.//evil.example", "javascript:alert(1)", "http://", "/", "/sign-in?next=/you", "/SIGN-IN", "/%73ign-in/", "/%2Fevil.example", "/%E0", "", 5, undefined].map(wanted)).toEqual(Array(15).fill(undefined));
});

test("a link opened while signed out is opened after signing in, with what it asked for, and the form is in no history", async () => {
  await open("/threads/thread-hike?talk");
  const before = history.length;
  await sees(() => expect(new URLSearchParams(location.search).get("next")).toMatch(/^\/threads\/thread-hike\?talk/));
  expect(box.textContent).not.toContain("You were signed out");
  await signIn();
  await sees(() => expect(location.pathname).toBe("/threads/thread-hike"));
  // The conversation it asked for is open. Over the page that is a step of its own, and the only one that was added.
  const { talk } = await import("../conversation/state");
  await sees(() => expect([talk.open.get(), at(), history.length]).toEqual([true, "/threads/thread-hike", before + 1]));
});

test.each(["https://evil.example/x", "//evil.example/x", "/\\evil.example/x", "javascript:alert(1)", "data:text/html,x", "5", "/sign-in", "/sign-in?next=/you"])("a crafted link with next=%s leads to the first page, and nothing of it stays in the address", async (next) => {
  await open(`/sign-in?next=${encodeURIComponent(next)}`);
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await signIn();
  await sees(() => expect([at(), box.querySelector("h1")?.textContent]).toEqual(["/", "Threads"]));
});

test("a session that ends by itself says so and leads back; whoever comes after somebody who left begins at the first page", async () => {
  const { demo, router } = await open("/settings", true);
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Settings"));
  demo.signedIn.set(false);
  await act(async () => void dispatchEvent(new Event("visibilitychange")));
  await sees(() => expect(at()).toBe("/sign-in?next=%2Fsettings"));
  await sees(() => expect(box.textContent).toContain("You were signed out"));
  await signIn();
  await sees(() => expect([at(), box.querySelector("h1")?.textContent]).toEqual(["/settings", "Settings"]));

  await act(async () => void (await router.navigate({ to: "/you", search: { view: "control" } })));
  await sees(() => expect(button("Sign out")).toBeDefined());
  await press("Sign out");
  await sees(() => expect(at()).toBe("/sign-in"));
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  expect(box.textContent).not.toContain("You were signed out");
  // Back opens the page before, which nobody may see now: it knows nothing of who left either.
  const gone = new Promise((went) => addEventListener("popstate", went, { once: true }));
  history.back();
  await act(async () => void (await gone));
  await sees(() => expect([at(), box.textContent!.includes("You were signed out")]).toEqual(["/sign-in", false]));
}, 20_000);

test.each([["reload", "/sign-in"], ["navigate", "/sign-in?next=%2Fsettings"]])("a page of before that is gone back to after a %s of the tab, once somebody has left, leads to %s", async (type, to) => {
  await open("/settings", true);
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Settings"));
  await act(async () => root!.unmount());
  localStorage.clear();
  localStorage.setItem("nora/turn", "1");
  vi.resetModules();
  vi.spyOn(performance, "getEntriesByType").mockReturnValue([{ type }] as never);
  await open("/settings");
  await sees(() => expect(at()).toBe(to));
});

test.each([["ended by itself", "ended 1", "/sign-in?next=%2Fsettings", true], ["was left", "1", "/sign-in", false]])("where the session %s on another page of the device, this one does the same", async (_, turn, to, told) => {
  const { demo } = await open("/settings", true);
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Settings"));
  demo.signedIn.set(false);
  localStorage.removeItem("nora/last");
  localStorage.setItem("nora/turn", turn);
  await act(async () => void dispatchEvent(new StorageEvent("storage", { key: "nora/turn" })));
  await sees(() => expect([at(), button("Nora sends me a code") !== undefined, box.textContent!.includes("You were signed out")]).toEqual([to, true, told]));
  expect(localStorage.getItem("nora/turn")!.startsWith("ended ")).toBe(told);
});

test("a link in a new window, opened before the other one noticed that the session ended, does not pass for somebody leaving", async () => {
  localStorage.setItem("nora/last", "person-you");
  await open("/settings");
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  expect([localStorage.getItem("nora/last"), localStorage.getItem("nora/turn")!.startsWith("ended ")]).toEqual([null, true]);
});

test("the privacy text leads back to where it was opened, and to the first page where it was opened by itself", async () => {
  await open("/sign-in?next=%2Fyou");
  await sees(() => expect(box.querySelector("a[href='/privacy']")).not.toBeNull());
  await act(async () => box.querySelector<HTMLElement>("a[href='/privacy']")!.click());
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Privacy"));
  expect(box.textContent).toContain("Last changed on 25 December 2026.");
  await act(async () => box.querySelector<HTMLElement>("a.back")!.click());
  await sees(() => expect(at()).toBe("/sign-in?next=%2Fyou"));
  await act(async () => root!.unmount());
  vi.resetModules();
  await open("/terms", true);
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Terms"));
  await act(async () => box.querySelector<HTMLElement>("a.back")!.click());
  await sees(() => expect(at()).toBe("/"));
});

test("a right number is taken however it is written, and Nora is sent one form of it", async () => {
  const { api } = await open("/sign-in"), post = vi.spyOn(api, "POST");
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await press("Nora sends me a code");
  const written = ["+1 202 555 0123", "(+1) 202-555-0123", "（＋１）202 555 0123", "001 202 555 0123", "(202) 555-0123"];
  for (const number of written) {
    await account(number);
    await send();
    await sees(() => expect(field("code")).not.toBeNull());
    await press("Use another number or try again");
  }
  expect(post.mock.calls.filter(([to]) => to === "/v1/sign-in/code").map(([, init]) => (init as { body: { account: string } }).body.account)).toEqual(written.map(() => "+12025550123"));
});

test("a number that its country cannot have is refused before anything is sent, and each step takes the focus", async () => {
  const { api } = await open("/sign-in"), post = vi.spyOn(api, "POST");
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await press("Nora sends me a code");
  await account("0000 0000");
  await send();
  expect([box.querySelector("[role=alert]")?.textContent, post.mock.calls.filter(([to]) => to === "/v1/sign-in/code").length, document.activeElement?.id]).toEqual(["This can't be a number of the country or region chosen: Hong Kong (+852). Check both.", 0, "acct"]);
  await account("＋1 202 555 0123 ");
  expect(box.querySelector("[role=alert]")).toBeNull();
  await send();
  await sees(() => expect(document.activeElement?.id).toBe("code"));
  expect(post.mock.calls.find(([to]) => to === "/v1/sign-in/code")![1]).toMatchObject({ body: { account: "+12025550123" } });
  expect(document.getElementById(document.activeElement!.getAttribute("aria-describedby")!)?.textContent).toContain("a code is on its way on Signal");

  await write("code", "１１ 11-11");
  expect(field("code").value).toBe("111111");
  (document.activeElement as HTMLElement).blur();
  await send();
  await sees(() => expect([box.querySelector("[role=alert]")?.textContent, document.activeElement?.id]).toEqual(["That code is not right, or it has expired.", "code"]));
  await press("Use another number or try again");
  expect(document.activeElement?.id).toBe("acct");
});

test("only a refusal is a word about the code: any other failure says that it could not be checked", async () => {
  const { api } = await open("/sign-in");
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await press("Nora sends me a code");
  await account();
  await send();
  await sees(() => expect(field("code")).not.toBeNull());
  await write("code", "111111");
  const said: string[] = [];
  for (const status of [400, 401, 403, 500, 502, 503]) {
    vi.spyOn(api, "POST").mockResolvedValue({ error: {}, response: new Response(null, { status }) } as never);
    await send();
    await sees(() => expect(box.querySelector("[role=alert]")).not.toBeNull());
    said.push(box.querySelector("[role=alert]")!.textContent!.slice(0, 13));
  }
  expect(said).toEqual(["That code is ", "That code is ", ...Array(4).fill("Signing in ca")]);
});

test("a page that the phone threw away still waits for its code, for as long as one lives", async () => {
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("EventSource", class { close() {} });
  vi.stubGlobal("fetch", async (request: Request) => (await import("../api/sample/fetch")).sampleFetch(request));
  const again = async () => { await act(async () => root?.unmount()); vi.resetModules(); await open("/sign-in"); };
  await again();
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  await press("Nora sends me a code");
  await account();
  await send();
  await sees(() => expect(field("code")).not.toBeNull());
  expect(JSON.stringify({ ...sessionStorage })).not.toContain("2025550123");
  await again();
  await sees(() => expect(field("code")).not.toBeNull());
  const late = Date.now() + 11 * 60_000;
  vi.spyOn(Date, "now").mockReturnValue(late);
  await again();
  await sees(() => expect(button("Nora sends me a code")).toBeDefined());
  expect(field("code")).toBeNull();
  vi.unstubAllEnvs();
});
