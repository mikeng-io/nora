// The way into an app: each page hands on what the issuer asks and goes on by itself. The issuer itself is not tried here.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Language } from "../i18n";

const LOGIN = "/v1/sign-in/issuer/login", CONSENT = "/v1/sign-in/issuer/consent", NEXT = `${location.origin}/oauth2/auth?login_verifier=v`, OWN = "https://auth.example/oauth2/auth?login_verifier=v";
type Reply = { status?: number; body: object } | "away";
let box: HTMLElement, root: Root | undefined, asked: { path: string; body: unknown }[], replies: Record<string, Reply>;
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
  replies = { "/v1/sign-in/ways": { body: { code_platforms: ["signal"], passkey: false, providers: [] } }, "/v1/sign-in/code": { status: 202, body: { challenge_id: "c", expires_at: "2026-12-31T00:00:00Z" } }, "/v1/sign-in/session": { body: { expires_at: "2026-12-31T00:00:00Z" } } };
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    asked.push({ path: pathname, body: request.method === "POST" ? await request.clone().json() : null });
    const reply = replies[pathname];
    if (reply === "away") throw new TypeError();
    if (!reply) return (await import("../api/sample/fetch")).sampleFetch(request);
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { "Content-Type": "application/json" } });
  });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** Loads the app at an address, and tells where it leaves for. */
async function load(to: string, spoken: Language = "en") {
  history.pushState(null, "", to);
  await import("../start");
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }, { onward }, { language, learn }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("./HandOn"), import("../i18n")]);
  await learn(spoken);
  language.set(spoken);
  const left = vi.spyOn(onward, "to").mockImplementation(() => {});
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  return left;
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 6_000 });
const said = () => box.querySelector(".box .note")?.textContent;
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => button(name)!.click());
const type = (at: string, value: string) => act(async () => {
  const field = box.querySelector<HTMLInputElement>(at)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});

test.each([["login", "login_challenge", LOGIN, NEXT], ["consent", "consent_challenge", CONSENT, NEXT], ["login", "login_challenge", LOGIN, OWN]])("the page for %s hands on what the issuer asks, once, and goes on by itself", async (step, name, path, next) => {
  replies[path] = { body: { redirect_to: next } };
  // What the address says of a way on is nothing to it.
  const left = await load(`/sign-in/issuer/${step}?${name}=a-b_c%3D&redirect_to=https%3A%2F%2Fevil.example%2F`);
  await sees(() => expect(left.mock.calls).toEqual([[next]]));
  expect(asked).toEqual([{ path, body: { challenge: "a-b_c=" } }]);
});

test("whoever is not signed in signs in first, comes back to the same question and then goes on", async () => {
  replies[LOGIN] = { status: 401, body: { error: "unauthorized" } };
  const left = await load("/sign-in/issuer/login?login_challenge=a-b_c%3D");
  await sees(() => expect([location.pathname, new URLSearchParams(location.search).get("next")]).toEqual(["/sign-in", "/sign-in/issuer/login?login_challenge=a-b_c%3D"]));
  await sees(() => expect(box.querySelector("#acct")).toBeTruthy());
  await type("#acct", "+12025550123");
  await press("Send me a code");
  await sees(() => expect(box.querySelector("#code")).toBeTruthy());
  await type("#code", "246810");
  replies[LOGIN] = { body: { redirect_to: NEXT } };
  await act(async () => box.querySelector("form")!.requestSubmit());
  await sees(() => expect(left.mock.calls).toEqual([[NEXT]]));
  expect(asked.filter((a) => a.path === LOGIN).map((a) => a.body)).toEqual([{ challenge: "a-b_c=" }, { challenge: "a-b_c=" }]);
});

test("inside an app's frame nobody signs in: the portal around it is told that the session ended, and nothing leads to a page of the portal in there", async () => {
  vi.spyOn(window, "parent", "get").mockReturnValue({} as Window);
  replies[LOGIN] = { status: 401, body: { error: "unauthorized" } };
  const left = await load("/sign-in/issuer/login?login_challenge=c");
  await sees(() => expect(localStorage.getItem("nora/turn")).toMatch(/^ended /));
  expect([location.pathname, box.querySelector("#acct"), left.mock.calls, asked.length]).toEqual(["/sign-in/issuer/login", null, [], 1]);
  const { router } = await import("../router");
  await act(async () => void (await router.navigate({ to: "/sign-in/issuer/$step", params: { step: "consent" } })));
  await sees(() => expect(said()).toContain("could not go on"));
  expect(box.querySelector("a")).toBeNull();
});

test.each([
  ["a page made of its own address", "data:text/html,x"], ["a script", "javascript:alert(1)"], ["an address without its scheme", "//evil.example/"], ["nothing", null],
])("it is never led to %s", async (_, to) => {
  replies[LOGIN] = { body: { redirect_to: to } };
  const left = await load("/sign-in/issuer/login?login_challenge=c");
  await sees(() => expect(said()).toBe("This sign-in could not go on. Begin again where you came from."));
  expect(left.mock.calls).toEqual([]);
});

test.each([
  ["en", "This sign-in could not go on. Begin again where you came from.", "Nora can't be reached just now, so the sign-in waits here."],
  ["zh-Hant-HK", "這次登入未能繼續。請回到剛才的地方重新開始。", "暫時聯絡不上 Nora，登入會在這裏等着。"],
  ["zh-Hans", "这次登录没能继续。请回到刚才的地方重新开始。", "暂时联系不上 Nora，登录会在这里等着。"],
] as const)("a hand-off that is refused or cannot be made says so in words (%s)", async (spoken, refused, away) => {
  replies[CONSENT] = "away";
  const left = await load("/sign-in/issuer/consent?consent_challenge=c", spoken), { t } = await import("../i18n");
  await sees(() => expect(said()).toBe(away));
  replies[CONSENT] = { status: 503, body: { error: "unavailable" } };
  await press(t("lost.again"));
  await sees(() => expect([said(), asked.length]).toEqual([away, 2]));
  replies[CONSENT] = { status: 403, body: { error: "refused" } };
  await press(t("lost.again"));
  await sees(() => expect([said(), button(t("lost.again"))]).toEqual([refused, undefined]));
  expect([left.mock.calls, document.activeElement?.textContent]).toEqual([[], refused]);
});

test("a client that a person would have to approve is not let through here, and is not called by the name it gave itself", async () => {
  replies[CONSENT] = { body: { client: { id: "cli", name: "nora command line" }, scopes: ["offline_access"] } };
  const left = await load("/sign-in/issuer/consent?consent_challenge=c");
  await sees(() => expect(said()).toContain("could not go on"));
  expect([left.mock.calls, box.textContent!.includes("command line")]).toEqual([[], false]);
});

test.each(["/sign-in/issuer/error?error=invalid_client&error_description=Call+0800+now", "/sign-in/issuer/login", "/sign-in/issuer/login?login_challenge=", "/sign-in/issuer/consent?login_challenge=c"])("what cannot be handed on is said, without a word of its address and without asking Nora (%s)", async (to) => {
  await load(to);
  await sees(() => expect(said()).toContain("could not go on"));
  expect([asked, box.textContent!.includes("0800"), box.textContent!.includes("invalid")]).toEqual([[], false, false]);
});
