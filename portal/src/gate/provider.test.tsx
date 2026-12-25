// Signing in at a platform's own page: what the tab keeps meanwhile, and that nothing of the way back stays anywhere. The platform itself is not tried here.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const BACK = "/self-service/methods/oidc/callback", KEPT = "nora/provider", ANSWER = `${BACK}?code=SECRETCODE&state=SECRETSTATE`;
const BEGUN = { provider: "discord", ceremony: "CEREMONY", next: "/settings" };
type Reply = { status?: number; body: object };
let box: HTMLElement, root: Root | undefined, asked: { path: string; body: unknown; referrer: string; from: string }[], replies: Record<string, Reply | Promise<Reply>>;
beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("EventSource", class { close() {} });
  for (const watcher of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(watcher, class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  localStorage.clear();
  sessionStorage.clear();
  asked = [];
  replies = { "/v1/sign-in/ways": { body: { code_platforms: ["signal"], passkey: false, providers: ["discord"] } }, "/v1/sign-in/provider-session": { body: { expires_at: "2026-12-31T00:00:00Z" } } };
  vi.stubGlobal("fetch", async (request: Request, beside?: RequestInit) => {
    const { pathname } = new URL(request.url);
    asked.push({ path: pathname, body: request.method === "POST" ? await request.clone().json() : null, referrer: (beside ? beside.referrerPolicy : request.referrerPolicy) ?? "", from: location.href });
    const reply = await replies[pathname];
    if (!reply) return (await import("../api/sample/fetch")).sampleFetch(request);
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { "Content-Type": "application/json" } });
  });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  document.head.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** Loads the app at an address, in the order that main.tsx does. */
async function load(to: string) {
  history.pushState(null, "", to);
  await import("../start");
  const at = location.pathname + location.search;
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  return at;
}
const sees = (is: () => void) => vi.waitFor(is, { timeout: 6_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => button(name)!.click());
const said = () => box.querySelector(".box .note[role=status]")?.textContent;
const sessions = () => asked.filter((a) => a.path.endsWith("provider-session"));
const everywhere = () => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, history.state, document.title, document.documentElement.outerHTML]);
const begun = (more = {}) => sessionStorage.setItem(KEPT, JSON.stringify({ ...BEGUN, ...more }));

test("the page as it is served asks for nothing with its address, from its first file on", () => {
  const page = new DOMParser().parseFromString(readFileSync(join(import.meta.dirname, "../../index.html"), "utf8"), "text/html"), line = page.querySelector("meta[name=referrer]");
  expect(line?.getAttribute("content")).toBe("no-referrer");
  const first = page.querySelector("link, script")!;
  expect(line!.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("it leaves for the platform with what fits the answer kept in this tab alone", async () => {
  replies["/v1/sign-in/provider"] = { body: { ceremony: "CEREMONY", url: "https://discord.example/go?x=1" } };
  await load("/sign-in?next=%2Fsettings");
  const { leaving } = await import("./Provider"), to = vi.spyOn(leaving, "to").mockImplementation(() => {});
  await sees(() => expect(button("Continue with Discord")).toBeDefined());
  await press("Continue with Discord");
  await sees(() => expect(to.mock.calls).toEqual([["https://discord.example/go?x=1"]]));
  expect([JSON.parse(sessionStorage.getItem(KEPT)!), JSON.stringify({ ...localStorage }).includes("CEREMONY"), location.href.includes("CEREMONY")]).toEqual([BEGUN, false, false]);
});

test.each([["http", { body: { ceremony: "c", url: "http://discord.example/go" } }], ["script", { body: { ceremony: "c", url: "javascript:alert(1)" } }], ["silent", { status: 503, body: { error: "unavailable" } }]])("it goes nowhere where the address is not a safe one or Nora is away (%s)", async (_, reply) => {
  replies["/v1/sign-in/provider"] = reply;
  await load("/sign-in");
  const { leaving } = await import("./Provider"), to = vi.spyOn(leaving, "to").mockImplementation(() => {});
  await sees(() => expect(button("Continue with Discord")).toBeDefined());
  await press("Continue with Discord");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not answer. Try again."));
  expect([to.mock.calls, sessionStorage.getItem(KEPT), button("Continue with Discord")!.disabled]).toEqual([[], null, false]);
});

test("it does not leave any more once the person went on with a code", async () => {
  let answer = (_: Reply) => {};
  replies["/v1/sign-in/provider"] = new Promise((go) => { answer = go; });
  await load("/sign-in");
  const { leaving } = await import("./Provider"), to = vi.spyOn(leaving, "to").mockImplementation(() => {});
  await sees(() => expect(button("Continue with Discord")).toBeDefined());
  await press("Continue with Discord");
  await press("Nora sends me a code");
  await act(async () => { answer({ body: { ceremony: "CEREMONY", url: "https://discord.example/go" } }); await new Promise((go) => setTimeout(go, 50)); });
  expect([to.mock.calls, sessionStorage.getItem(KEPT)]).toEqual([[], null]);
});

test.each([["it was signed in again", ANSWER, null], ["they turned back", `${BACK}?error=access_denied`, "Back to where you were"]])("something that waited for a proof is not done by itself after %s, and the page they come back to says so until they go elsewhere", async (_, answer, pressed) => {
  begun({ next: "/settings", inside: true, again: true });
  await load(answer);
  if (pressed) { await sees(() => expect(button(pressed)).toBeDefined()); await press(pressed); }
  const note = () => box.querySelector(".undone")?.textContent;
  await sees(() => expect([location.pathname, note()]).toEqual(["/settings", "What you wanted to do was not done. Press it again if you still want it."]));
  expect([document.activeElement?.textContent, asked.filter((a) => a.path.endsWith("/operations"))]).toEqual([note(), []]);
  const { router } = await import("../router");
  await act(async () => void (await router.navigate({ to: "/status" })));
  await sees(() => expect([location.pathname, note()]).toEqual(["/status", undefined]));
});

test("the answer is out of the address before anything is fetched or drawn, is sent once, and leads to where they were going", async () => {
  begun();
  document.head.innerHTML = '<meta name="referrer" content="no-referrer">';
  let answer = (_: Reply) => {};
  replies["/v1/sign-in/provider-session"] = new Promise((go) => { answer = go; });
  const before = history.length + 1;
  expect(await load(ANSWER)).toBe("/sign-in?next=%2Fsettings");
  await sees(() => expect(box.textContent).toContain("Signing you in with Discord"));
  expect([button("Continue with Discord"), everywhere().match(/SECRET|CEREMONY/)]).toEqual([undefined, null]);
  answer({ body: { expires_at: "2026-12-31T00:00:00Z" } });
  await sees(() => expect(location.pathname).toBe("/settings"));
  expect(sessions()).toEqual([{ path: "/v1/sign-in/provider-session", body: { provider: "discord", ceremony: "CEREMONY", code: "SECRETCODE", state: "SECRETSTATE" }, referrer: "no-referrer", from: expect.not.stringContaining("SECRET") }]);
  expect([asked.some((a) => a.from.includes("SECRET")), history.length, sessionStorage.getItem(KEPT), everywhere().match(/SECRET|CEREMONY/), document.querySelector("meta[name=referrer]")!.getAttribute("content")]).toEqual([false, before, null, null, "same-origin"]);
});

test("Telegram is a way like Discord: its button leaves for it, and what it brought back is sent as its answer", async () => {
  replies["/v1/sign-in/ways"] = { body: { code_platforms: ["signal"], passkey: false, providers: ["discord", "telegram"] } };
  replies["/v1/sign-in/provider"] = { body: { ceremony: "CEREMONY", url: "https://telegram.example/auth?x=1" } };
  await load("/sign-in?next=%2Fsettings");
  const { leaving } = await import("./Provider"), to = vi.spyOn(leaving, "to").mockImplementation(() => {});
  await sees(() => expect([button("Continue with Telegram"), button("Continue with Discord")].includes(undefined)).toBe(false));
  await press("Continue with Telegram");
  await sees(() => expect(to.mock.calls).toEqual([["https://telegram.example/auth?x=1"]]));
  expect([asked.find((a) => a.path.endsWith("/provider"))!.body, JSON.parse(sessionStorage.getItem(KEPT)!)]).toEqual([{ provider: "telegram" }, { ...BEGUN, provider: "telegram" }]);
});

test.each([
  [ANSWER, { status: 401, body: { error: "x" } }, "Signing in with Telegram did not work. Begin again, or choose another way."],
  [`${BACK}?error=access_denied&state=s`, undefined, "You did not go on with Telegram."],
  [`${BACK}?error=server_error&state=s`, undefined, "Telegram could not do it this time. Begin again, or choose another way."],
])("what became of it is said of Telegram, not of Discord (%s)", async (address, reply, words) => {
  begun({ provider: "telegram" });
  if (reply) replies["/v1/sign-in/provider-session"] = reply;
  await load(address);
  await sees(() => expect(said()).toBe(words));
  expect(sessions().map((a) => (a.body as { provider: string }).provider)).toEqual(reply ? ["telegram"] : []);
});

test.each([
  ["nothing was kept", ANSWER, false, "That sign-in was not finished, or it is over. Begin again."],
  ["they did not go on", `${BACK}?error=access_denied&error_description=SECRETWORDS&state=s`, true, "You did not go on with Discord."],
  ["the platform could not", `${BACK}?error=server_error&state=s`, true, "Discord could not do it this time. Begin again, or choose another way."],
  ["it brought nothing", BACK, true, "That sign-in was not finished, or it is over. Begin again."],
])("where %s it says so, asks Nora nothing, and the ways are there again", async (_, address, kept, words) => {
  if (kept) begun();
  await load(address);
  await sees(() => expect([said(), !!button("Continue with Discord")]).toEqual([words, true]));
  expect(document.activeElement?.textContent).toBe(words);
  expect([sessions(), sessionStorage.getItem(KEPT), everywhere().includes("SECRET"), box.querySelector("[role=alert]")]).toEqual([[], null, false, null]);
});

test.each([[401, "Signing in with Discord did not work. Begin again, or choose another way."], [400, "Signing in with Discord did not work. Begin again, or choose another way."], [503, "Nora could not check it just now. Begin again in a moment."]])("an answer that ends with %i signs nobody in, and is not sent again", async (status, words) => {
  begun();
  replies["/v1/sign-in/provider-session"] = { status, body: { error: "x" } };
  await load(ANSWER);
  await sees(() => expect(said()).toBe(words));
  await sees(() => expect(document.activeElement?.textContent).toBe(words));
  await sees(() => expect(button("Continue with Discord")).toBeDefined());
  expect([location.pathname, sessions().length, sessionStorage.getItem(KEPT)]).toEqual(["/sign-in", 1, null]);
});

test("a reload while it is checked, or the same address once more, sends nothing and says that it is over", async () => {
  begun();
  replies["/v1/sign-in/provider-session"] = new Promise(() => {});
  await load(ANSWER);
  await sees(() => expect(sessions()).toHaveLength(1));
  for (const again of [location.pathname + location.search, ANSWER]) {
    await act(async () => root!.unmount());
    vi.resetModules();
    await load(again);
    await sees(() => expect(said()).toBe("That sign-in was not finished, or it is over. Begin again."));
  }
  expect(sessions()).toHaveLength(1);
});

test("a way on that was written into the tab by somebody else leads nowhere else", async () => {
  begun({ next: "https://evil.example/x" });
  await load(ANSWER);
  await sees(() => expect(sessions()).toHaveLength(1));
  await sees(() => expect(location.pathname).toBe("/"));
  expect(location.host).not.toContain("evil");
});

test("whoever was signed in already can go back to where they were", async () => {
  begun({ next: "/settings", inside: true });
  await load(`${BACK}?error=access_denied`);
  await sees(() => expect(button("Back to where you were")).toBeDefined());
  await press("Back to where you were");
  await sees(() => expect(location.pathname).toBe("/settings"));
});
