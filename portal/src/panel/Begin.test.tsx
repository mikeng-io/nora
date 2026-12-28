// The page behind the link that a new Nora is set up by: its secret stays in the page alone, and is used up by the last step only.
import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const SECRET = "A-SECRET-OF-THIS-LINK";
type Reply = [status: number, body?: object] | "nothing";
let box: HTMLElement, root: Root | undefined, asked: { path: string; body: unknown; referrer: string; from: string }[], replies: Record<string, Reply[]>, create: ReturnType<typeof vi.fn>;
/** What an app watches of the document. It outlives the app, and would move the keyboard of the next one. */
const watching = new Set<MutationObserver>(), Watches = MutationObserver;
beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("MutationObserver", class extends Watches { constructor(tell: MutationCallback) { super(tell); watching.add(this); } });
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("EventSource", class { close() {} });
  vi.stubGlobal("isSecureContext", true);
  for (const watcher of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(watcher, class { observe() {} unobserve() {} disconnect() {} });
  localStorage.clear();
  sessionStorage.clear();
  const bytes = (text: string) => new TextEncoder().encode(text).buffer;
  create = vi.fn(async () => ({ rawId: bytes("made"), response: { clientDataJSON: bytes("{}"), attestationObject: bytes("one") } }));
  vi.stubGlobal("PublicKeyCredential", { parseRequestOptionsFromJSON: (o: object) => o, parseCreationOptionsFromJSON: (o: object) => o });
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { create } });
  asked = [];
  replies = { "/v1/sign-in/set-up": [[200, { name: "Nora" }]], "/v1/sign-in/set-up-passkey": [[200, { ceremony: "CEREMONY", options: { challenge: "x" } }]], "/v1/sign-in/set-up-session": [[200, {}]] };
  vi.stubGlobal("fetch", async (request: Request, beside?: RequestInit) => {
    const { pathname } = new URL(request.url), all = replies[pathname];
    if (!all) return (await import("../api/sample/fetch")).sampleFetch(request);
    asked.push({ path: pathname.slice("/v1/sign-in/".length), body: await request.clone().json(), referrer: (beside ? beside.referrerPolicy : request.referrerPolicy) ?? "", from: location.href });
    const reply = all.length > 1 ? all.shift()! : all[0]!;
    if (reply === "nothing") throw new TypeError("no line");
    return new Response(JSON.stringify(reply[1] ?? { error: "refused" }), { status: reply[0], headers: { "Content-Type": "application/json" } });
  });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  // Else it goes along with every address of the next app.
  (await import("../router")).router.history.destroy();
  for (const one of watching) one.disconnect();
  watching.clear();
  document.body.replaceChildren();
  Reflect.deleteProperty(navigator, "credentials");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** Loads the app at an address, in the order that main.tsx does. `twice`: with every effect ended and begun anew at first, as React does it while somebody works on the app. */
async function load(to = `/set-up#${SECRET}`, twice = false) {
  history.pushState(null, "", to);
  await import("../start");
  const at = location.pathname + location.search + location.hash;
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router"), import("./Begin")]), app = <QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>;
  await act(async () => (root = createRoot(box)).render(twice ? <StrictMode>{app}</StrictMode> : app));
  return at;
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); }, { timeout: 6_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => button(name)!.click());
const says = () => box.querySelector(".box")!.textContent;
const field = () => box.querySelector<HTMLInputElement>(".box input");
const everywhere = () => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, history.state, document.title, document.documentElement.outerHTML]);
async function called(name: string) {
  await sees(() => expect(field()).not.toBeNull());
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), name); field()!.dispatchEvent(new Event("input", { bubbles: true })); });
  await press("Go on");
}

test("the secret leaves the address before anything else, goes into the body of each step alone, and is gone once it is used", async () => {
  expect(await load()).toBe("/set-up");
  await called(" Ines ");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  expect(everywhere()).not.toContain(SECRET);
  const { secretNow } = await import("../gate/returned"), { anyOnlyHere } = await import("../shell/onlyHere");
  // A newer version must not take the page away with it.
  expect([secretNow(), anyOnlyHere()]).toEqual([SECRET, true]);
  await press("Make my passkey");
  await sees(() => expect(location.pathname).toBe("/panel/set-up"));
  expect(asked.map(({ path, body }) => [path, body])).toEqual([
    ["set-up", { secret: SECRET }], ["set-up-passkey", { secret: SECRET, name: "Ines" }],
    ["set-up-session", { secret: SECRET, ceremony: "CEREMONY", credential: expect.objectContaining({ type: "public-key" }) }],
  ]);
  expect(asked.every(({ referrer, from }) => referrer === "no-referrer" && !from.includes(SECRET))).toBe(true);
  await sees(() => expect([secretNow(), anyOnlyHere(), everywhere().includes(SECRET)]).toEqual([null, false, false]));
});

test.each<[string, string, Reply | null, string, string[]]>([
  ["without a secret", "/set-up", null, "Open the whole link that was printed when Nora was installed", []],
  ["that was used, is too old or is made up", `/set-up#${SECRET}`, [401], "This link opens nothing.", ["Sign in"]],
  ["that is no secret at all", `/set-up#${SECRET}`, [400], "This link opens nothing.", ["Sign in"]],
  ["while she can't look", `/set-up#${SECRET}`, [503], "Nora can't say right now whether this link is good.", ["Ask again"]],
  ["with the network gone", `/set-up#${SECRET}`, "nothing", "Nora can't say right now whether this link is good.", ["Ask again"]],
  ["to a Nora who has no such page yet", `/set-up#${SECRET}`, [404, { error: "not_found" }], "This Nora can't be set up in a browser yet.", []],
])("a link %s says so, and what leads on", async (_which, to, reply, why, ways) => {
  if (reply) replies["/v1/sign-in/set-up"] = [reply];
  await load(to);
  await sees(() => expect(says()).toContain(why));
  expect([[...box.querySelectorAll(".box button, .box a[href='/sign-in']")].map((b) => b.textContent), field(), asked.length]).toEqual([ways, null, reply ? 1 : 0]);
});

test("where nobody could say whether it is good the same link is asked for again", async () => {
  replies["/v1/sign-in/set-up"] = [[503], [200, { name: "Nora" }]];
  await load();
  await sees(() => expect(button("Ask again")).toBeDefined());
  await press("Ask again");
  await sees(() => expect(document.activeElement).toBe(field()));
  expect([field() !== null, asked.map((a) => a.body)]).toEqual([true, [{ secret: SECRET }, { secret: SECRET }]]);
});

test("another link that is pasted over the page takes the place of the first, and leaves the address as well", async () => {
  replies["/v1/sign-in/set-up"] = [[401], [200, { name: "Nora" }]];
  await load();
  await sees(() => expect(says()).toContain("This link opens nothing."));
  await act(async () => { history.replaceState(null, "", "/set-up#ANOTHER"); dispatchEvent(new Event("hashchange")); });
  await sees(() => expect(field()).not.toBeNull());
  expect([asked.at(-1)!.body, location.hash]).toEqual([{ secret: "ANOTHER" }, ""]);
});

test("without a name nothing is asked of Nora, and the field says why", async () => {
  await load();
  await called("  ");
  expect([box.querySelector("[role=alert]")?.textContent, field()!.getAttribute("aria-invalid"), document.activeElement === field(), asked.length]).toEqual(["She has to call you something.", "true", true, 1]);
});

test("a passkey window that is closed asks for nothing of Nora, and can be opened again", async () => {
  create.mockRejectedValueOnce(new DOMException("closed", "NotAllowedError"));
  await load();
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await press("Make my passkey");
  await sees(() => expect(box.querySelector(".box [role=status]")?.textContent).toBeTruthy());
  expect([asked.some((a) => a.path === "set-up-session"), button("Make my passkey")!.disabled]).toEqual([false, false]);
  await press("Change the name");
  expect(field()!.value).toBe("Ines");
});

test("the passkey that was made is sent once more where Nora did not answer, for the device makes it only once", async () => {
  replies["/v1/sign-in/set-up-session"] = ["nothing", [200, {}]];
  await load();
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await press("Make my passkey");
  await sees(() => expect(button("Send it once more")).toBeDefined());
  // The name went into it, so it can be changed no more.
  expect(button("Change the name")).toBeUndefined();
  await press("Send it once more");
  await sees(() => expect(location.pathname).toBe("/panel/set-up"));
  const [first, again] = asked.filter((a) => a.path === "set-up-session").map((a) => a.body);
  expect([create.mock.calls.length, again]).toEqual([1, first]);
});

/** Goes as far as the last step and takes it. */
async function makes(name = "Ines") {
  await load();
  await called(name);
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await press("Make my passkey");
}
test.each<[string, Reply]>([["answers so", [401]], ["was given to somebody else meanwhile", [409]]])("a last step without an answer that then %s may have gone through, and only where that can be it is said", async (_how, reply) => {
  replies["/v1/sign-in/set-up-session"] = ["nothing", reply];
  await makes();
  await sees(() => expect(button("Send it once more")).toBeDefined());
  await press("Send it once more");
  await sees(() => expect(box.querySelector(".box a[href='/sign-in']")).not.toBeNull());
  expect([says()!.includes("Then the passkey you just made is already yours to sign in with."), says()!.includes("Somebody else was first"), await kept()]).toEqual([reply[0] === 401, reply[0] === 409, null]);
});

test("a last step that is refused at its first try has done nothing, and nobody is sent to sign in with what was made", async () => {
  replies["/v1/sign-in/set-up-session"] = [[401]];
  await makes();
  await sees(() => expect(says()).toContain("This link opens nothing."));
  expect(says()).not.toContain("may have gone through");
});

test.each<[string, Reply]>([["she doesn't take", [403, { error: "refused" }]], ["she can't read", [400]]])("a passkey that %s leaves the link as good as it was, and another one is made with a beginning of its own", async (_which, reply) => {
  replies["/v1/sign-in/set-up-session"] = [reply, [200, {}]];
  replies["/v1/sign-in/set-up-passkey"] = [[200, { ceremony: "FIRST", options: {} }], [200, { ceremony: "SECOND", options: {} }]];
  await makes();
  await sees(() => expect([box.querySelector("[role=alert]")?.textContent, document.activeElement]).toEqual([expect.stringContaining("The link is still good"), field()]));
  expect([field()!.value, await kept()]).toEqual(["Ines", SECRET]);
  await press("Go on");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  expect(box.querySelector("[role=alert]")).toBeNull();
  await press("Make my passkey");
  await sees(() => expect(location.pathname).toBe("/panel/set-up"));
  expect([create.mock.calls.length, asked.filter((a) => a.path === "set-up-session").map((a) => (a.body as { ceremony: string }).ceremony)]).toEqual([2, ["FIRST", "SECOND"]]);
});

test("a page that isn't open at her own address says so, and not that the link is over or that she is away", async () => {
  replies["/v1/sign-in/set-up"] = [[403, { error: "forbidden" }]];
  await load();
  await sees(() => expect(says()).toContain("Nora takes this at her own address alone."));
  expect([button("Ask again"), box.querySelector(".box a[href='/sign-in']")]).toEqual([undefined, null]);
});

test("a name is sent as Nora takes it, however it was pasted", async () => {
  await load();
  await sees(() => expect(field()!.maxLength).toBe(64));
  await called("\tInes \u0007 Au ");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  expect([asked.at(-1)!.body, box.querySelector("h2")!.textContent]).toEqual([{ secret: SECRET, name: "Ines   Au" }, "Now your passkey, Ines   Au"]);
});

test("whoever was not the first is told so, and nobody is signed in by it", async () => {
  replies["/v1/sign-in/set-up-session"] = [[409, { error: "another_was_first" }]];
  await load();
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await press("Make my passkey");
  await sees(() => expect(says()).toContain("Somebody else was first and looks after this Nora now."));
  expect([location.pathname, button("Make my passkey"), box.querySelector(".box a[href='/sign-in']") !== null]).toEqual(["/set-up", undefined, true]);
});

test.each([[true, "Open the link in another one."], [false, "https"]])("a browser that makes no passkeys is told so before a name is asked (secure: %s)", async (secure, why) => {
  vi.stubGlobal("PublicKeyCredential", undefined);
  vi.stubGlobal("isSecureContext", secure);
  await load();
  await sees(() => expect(box.querySelector(".box .note")?.textContent).toContain(why));
  expect(field()).toBeNull();
});

const kept = async () => (await import("../gate/returned")).secretNow();
const go = async (to: "/privacy" | "/sign-in" | "/set-up") => { const { router } = await import("../router"); await act(async () => router.navigate({ to })); };
const NOTHING = "Open the whole link that was printed when Nora was installed";
test.each<[string, () => Promise<unknown>, () => Promise<unknown>]>([
  ["by a way to another page", () => go("/privacy"), () => go("/set-up")],
  ["for the sign-in", () => go("/sign-in"), () => go("/set-up")],
  ["with Back", () => act(async () => history.back()), () => act(async () => history.forward())],
])("whoever comes to the page after it was left %s finds nothing of the link there", async (_how, leave, back) => {
  history.pushState(null, "", "/terms");
  await load();
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await leave();
  await sees(() => expect([location.pathname === "/set-up", box.querySelector(".cp-begin")]).toEqual([false, null]));
  expect(await kept()).toBeNull();
  await back();
  await sees(() => expect(says()).toContain(NOTHING));
  expect([location.pathname, field(), button("Make my passkey"), asked.map((a) => a.path)]).toEqual(["/set-up", null, undefined, ["set-up", "set-up-passkey"]]);
});

test("a page that the browser kept as it was left has nothing of the link either", async () => {
  await load();
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await act(async () => dispatchEvent(new Event("pagehide")));
  expect([says().includes(NOTHING), button("Make my passkey"), await kept(), asked.length]).toEqual([true, undefined, null, 2]);
});

test.each<[string, Reply, string | null]>([
  ["is forgotten where the link was refused", [401], null], ["is forgotten where this Nora has no such page", [404, { error: "not_found" }], null], ["stays where nobody could say, to be asked again", [503], SECRET],
])("the secret %s", async (_which, reply, stays) => {
  replies["/v1/sign-in/set-up"] = [reply];
  await load();
  await sees(() => expect(box.querySelector(".box [role=status]")?.textContent).toMatch(/opens nothing|can't/));
  expect(await kept()).toBe(stays);
  await go("/privacy");
  await go("/set-up");
  await sees(() => expect(says()).toContain(NOTHING));
  expect([await kept(), asked.length]).toEqual([null, 1]);
});

test("a link that was refused at a later step is forgotten as well", async () => {
  replies["/v1/sign-in/set-up-passkey"] = [[401]];
  await load();
  await called("Ines");
  await sees(() => expect(says()).toContain("This link opens nothing."));
  expect(await kept()).toBeNull();
});

test("the texts to read open in a tab of their own, so that nobody half way through loses anything", async () => {
  await load();
  await sees(() => expect(field()).not.toBeNull());
  expect([...box.querySelectorAll(".legal a")].map((a) => [a.getAttribute("href"), a.getAttribute("target"), a.getAttribute("rel"), a.textContent])).toEqual([
    ["/privacy", "_blank", "noopener", "Privacy, opens in a new tab"], ["/terms", "_blank", "noopener", "Terms, opens in a new tab"],
  ]);
});

test("it goes through while React begins each effect twice", async () => {
  await load(undefined, true);
  await called("Ines");
  await sees(() => expect(button("Make my passkey")).toBeDefined());
  await press("Make my passkey");
  await sees(() => expect(location.pathname).toBe("/panel/set-up"));
  expect([asked.every((a) => (a.body as { secret: string }).secret === SECRET), await kept()]).toEqual([true, null]);
});
