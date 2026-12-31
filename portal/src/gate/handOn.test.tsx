// The way into an app, and a client's that would act for somebody: each page hands on what the issuer asks. The issuer itself is not tried here.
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
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); });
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

const DECISION = "/v1/sign-in/issuer/decision", CODE = "/v1/sign-in/issuer/code", PROOF = "/v1/sign-in/proof";
const LINE = { client: { id: "cli", name: "Nora herself" }, client_class: "command_line", return_host: null, kinds: null, scopes: ["offline_access"] };
const MODEL = { client: { id: "mcp", name: "A model" }, client_class: "mcp", return_host: "model.example", kinds: [] as string[], scopes: ["offline_access"] };
const waits = async (client: object) => {
  replies[CONSENT] = { body: client };
  const left = await load("/sign-in/issuer/consent?consent_challenge=c");
  await sees(() => expect(button("Allow")).toBeTruthy());
  return left;
};
const text = () => box.querySelector(".box")!.textContent!;

test("a terminal that asks is said to read everything, and by a name that nobody checked; allowed, it goes on", async () => {
  const left = await waits(LINE);
  expect(box.querySelector("h1")?.textContent).toBe("Let a terminal act for you?");
  for (const said of ["Calls itself “Nora herself”", "Nobody checked", "whatever you may do", "private rooms and locations included", "not for an outside model"]) expect(text()).toContain(said);
  expect([text().includes("Goes back to"), text().includes("leaves her"), left.mock.calls]).toEqual([false, false, []]);
  replies[DECISION] = { body: { redirect_to: NEXT } };
  await press("Allow");
  await sees(() => expect(left.mock.calls).toEqual([[NEXT]]));
  expect(asked.at(-1)).toEqual({ path: DECISION, body: { challenge: "c", client_id: "cli", approve: true } });
});

test.each([[[], "May look, and change nothing"], [["intake.message", "later.thing"], "write to Nora"]])("an outside model that asks is said to take answers away, to where and what for (%j)", async (kinds, may) => {
  const left = await waits({ ...MODEL, kinds });
  for (const said of ["Let an outside model use Nora for you?", "Calls itself “A model”", "Goes back to model.example", may, "leaves her, to an outside model"]) expect(text()).toContain(said);
  expect([text().includes("private rooms"), text().includes("later.thing")]).toEqual([false, false]);
  replies[DECISION] = { body: { redirect_to: NEXT } };
  await press("Don't allow");
  await sees(() => expect(left.mock.calls).toEqual([[NEXT]]));
  // It is approved for what was shown and no more.
  expect(asked.at(-1)).toEqual({ path: DECISION, body: { challenge: "c", client_id: "mcp", approve: false, kinds } });
});

test("a name that is a sentence of its own is cut short, and one that fits is not", async () => {
  const long = "Nora herself, who asks you to press Allow now because your sign-in ends today 🌿";
  await waits({ ...MODEL, client: { id: "mcp", name: long } });
  const shown = /“(.*)”/.exec(text())![1]!;
  expect([Array.from(shown).length, shown.endsWith("…"), long.startsWith(shown.slice(0, -1))]).toEqual([64, true, true]);
  const fits = "🌿".repeat(64);
  await waits({ ...MODEL, client: { id: "mcp", name: fits } });
  expect(text()).toContain(`“${fits}”`);
});

test.each([
  ["a class that this page does not know", { ...LINE, client_class: "browser" }], ["no class", { ...LINE, client_class: null }], ["an outside model that may do everything", { ...MODEL, kinds: null }], ["an outside model from nowhere", { ...MODEL, return_host: null }],
  ["no kinds said", { ...LINE, kinds: undefined }], ["nobody", {}],
])("nobody is asked to allow what cannot be put to them in full: %s", async (_, client) => {
  replies[CONSENT] = { body: client };
  await load("/sign-in/issuer/consent?consent_challenge=c");
  await sees(() => expect(said()).toContain("could not go on"));
  expect([button("Allow"), text().includes("Nora herself")]).toEqual([undefined, false]);
});

test("allowing asks once more who it is where that was too long ago, and then goes on by itself", async () => {
  const left = await waits(LINE);
  replies[DECISION] = { status: 403, body: { error: "fresh_proof_required", step: "second_factor", steps: ["second_factor"] } };
  await press("Allow");
  await sees(() => expect(document.querySelector(".proof input")).toBeTruthy());
  expect(left.mock.calls).toEqual([]);
  replies[PROOF] = { body: { until: "2026-12-31T00:00:00Z" } };
  replies[DECISION] = { body: { redirect_to: NEXT } };
  await act(async () => {
    const field = document.querySelector<HTMLInputElement>(".proof input")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "246810");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => document.querySelector<HTMLFormElement>(".proof form")!.requestSubmit());
  await sees(() => expect(left.mock.calls).toEqual([[NEXT]]));
  expect(asked.filter((a) => a.path === DECISION)).toHaveLength(2);
});

test("a word that did not reach Nora can be given again, and one she refuses cannot", async () => {
  const left = await waits(LINE);
  replies[DECISION] = "away";
  await press("Allow");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toContain("can't be reached"));
  replies[DECISION] = { status: 403, body: { error: "refused" } };
  await press("Allow");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toContain("could not go on"));
  expect([button("Allow"), left.mock.calls]).toEqual([undefined, []]);
});

test("the code that a terminal shows is typed by hand, never taken from the address, and goes on as it was typed", async () => {
  const left = await load("/sign-in/issuer/code?device_challenge=d&user_code=theirs");
  await sees(() => expect(box.querySelector("input")).toBeTruthy());
  expect([box.querySelector("input")!.value, asked, text().includes("Never type a code that somebody sent you")]).toEqual(["", [], true]);
  replies[CODE] = { status: 403, body: { error: "refused" } };
  await type("input", " eyMFx4JK ");
  await press("Go on");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toContain("not right"));
  replies[CODE] = { body: { redirect_to: NEXT } };
  await press("Go on");
  await sees(() => expect(left.mock.calls).toEqual([[NEXT]]));
  expect(asked.at(-1)).toEqual({ path: CODE, body: { challenge: "d", user_code: "eyMFx4JK" } });
});

test("once a terminal was let in the page says that it is done", async () => {
  await load("/sign-in/issuer/approved?client_id=cli");
  await sees(() => expect(box.querySelector("h1")?.textContent).toBe("Done. You can close this page."));
  expect(asked).toEqual([]);
});

test.each(["/sign-in/issuer/error?error=invalid_client&error_description=Call+0800+now", "/sign-in/issuer/login", "/sign-in/issuer/login?login_challenge=", "/sign-in/issuer/consent?login_challenge=c"])("what cannot be handed on is said, without a word of its address and without asking Nora (%s)", async (to) => {
  await load(to);
  await sees(() => expect(said()).toContain("could not go on"));
  expect([box.querySelector("h1")?.textContent, asked, box.textContent!.includes("0800"), box.textContent!.includes("invalid")]).toEqual(["Sign in", [], false, false]);
});
