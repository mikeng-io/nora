import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { api, needsProof } from "../api/client";
import type { Done, ProofWay } from "../api/proposed";
import { leaving } from "../gate/Provider";
import { ProofAsked, withProof } from "./proof";
import { present, session } from "./session";

vi.mock("@portal/ui/dialog", () => import("./inPlace"));
vi.mock("glisse", () => ({
  SegmentedControl: () => null,
}));

const THEM = { person: { id: "person-you", name: "Ines" }, operator: false };
let root: Root, box: HTMLElement, shown: object[], ways: object | null;
/** How the proof that is shown is answered. */
let reply: { status?: number; body?: object };
beforeAll(() => import("./ProofWindow"));
beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  shown = []; reply = {}; ways = { code_platforms: ["signal"], passkey: true, providers: [] };
  const post = api.POST.bind(api) as (...a: unknown[]) => Promise<unknown>;
  vi.spyOn(api, "POST").mockImplementation((async (path: string, init: { body: object }) => {
    if (path === "/v1/sign-in/ways") return ways ? { data: ways, response: new Response() } : { error: { error: "unavailable" }, response: new Response(null, { status: 503 }) };
    if (path === "/v1/sign-in/provider") return { data: { ceremony: "c-1", url: "https://discord.example/go" }, response: new Response() };
    if (path !== "/v1/sign-in/proof") return post(path, init);
    shown.push(init.body);
    const { status = 200, body = { until: "2026-12-01T00:00:00Z" } } = reply, response = new Response(null, { status });
    return status < 400 ? { data: body, response } : { error: body, response };
  }) as never);
  present(THEM);
  root = createRoot((box = document.createElement("div")));
  await act(async () => root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ProofAsked /></QueryClientProvider>));
});
afterEach(async () => { await act(async () => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const press = (name: string) => act(async () => [...box.querySelectorAll("button")].find((b) => b.textContent === name)!.click());
/** Without the test's own hold on the drawing, which a check that fails meanwhile would lose. */
const sees = (is: () => void) => vi.waitFor(is, { timeout: 8_000 });
/** Something that is done once it is proved, and how it ended. */
async function ask(steps: ProofWay[] = ["passkey"], more: Partial<Done> = {}) {
  const asked = { times: 0, end: null as Done | null };
  await act(async () => { void withProof(async (): Promise<Done> => (asked.times++ ? { outcome: "complete" } : { outcome: "denied", reason: "needs_proof", step: steps.includes("code") ? "sign_in" : "second_factor", steps, ...more })).then((end) => { asked.end = end; }); });
  return asked;
}
const buttons = () => [...box.querySelectorAll("button")].map((b) => b.textContent);

test("a passkey that Nora takes lets it go on, in the session that is there and with no other", async () => {
  const asked = await ask();
  await press("Use your passkey");
  await sees(() => expect(asked.end).toEqual({ outcome: "complete" }));
  expect([asked.times, shown, session.get()]).toMatchObject([2, [{ kind: "passkey", ceremony: "ceremony-sample" }], { person: "person-you", sure: true }]);
});

test("one that she refuses, or cannot check, lets nothing go on, and the question stands", async () => {
  const asked = await ask();
  reply = { status: 403, body: { error: "refused" } };
  await press("Use your passkey");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not accept that passkey."));
  reply = { status: 503, body: { error: "unavailable" } };
  await press("Use your passkey");
  await sees(() => expect(box.querySelector("[role=alert]")?.textContent).toBe("Nora did not answer. Try again."));
  expect([asked.times, asked.end, session.get().person]).toEqual([1, null, "person-you"]);
});

test("a session that ended meanwhile ends the page, and nothing goes on", async () => {
  const asked = await ask();
  reply = { status: 401, body: { error: "unauthorized" } };
  await press("Use your passkey");
  await sees(() => expect(session.get().person).toBeNull());
  expect(asked.times).toBe(1);
});

test("a second question takes the place of the first, which ends without its proof", async () => {
  const first = await ask(), second = await ask();
  await sees(() => expect(first.end).toEqual({ outcome: "denied", reason: "left" }));
  await press("Use your passkey");
  await sees(() => expect(second.end).toEqual({ outcome: "complete" }));
  expect([first.times, second.times]).toEqual([1, 2]);
});

test("what one person was asked is gone with their page, and is never put to the next", async () => {
  const asked = await ask();
  expect(box.querySelector("[role=dialog]")).not.toBeNull();
  await act(async () => root.unmount());
  root = createRoot(box);
  await act(async () => present({ ...THEM, person: { id: "person-other", name: "Theo" } }));
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><ProofAsked /></QueryClientProvider>));
  expect(box.querySelector("[role=dialog]")).toBeNull();
  await sees(() => expect(asked.end).toEqual({ outcome: "denied", reason: "left" }));
  expect([asked.times, shown]).toEqual([1, []]);
});

test("what is answered only once their page is gone is not asked of the next either", async () => {
  let answer = (_: Done) => {}, end: Done | null = null;
  void withProof(() => new Promise<Done>((go) => { answer = go; })).then((e) => { end = e; });
  await act(async () => root.unmount());
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><ProofAsked /></QueryClientProvider>));
  await act(async () => answer({ outcome: "denied", reason: "needs_proof", step: "second_factor", steps: ["passkey"] }));
  await sees(() => expect(end).toEqual({ outcome: "denied", reason: "left" }));
  expect(box.querySelector("[role=dialog]")).toBeNull();
});

test("once their page is gone, nothing looks for the keyboard any more", async () => {
  const pressed = document.body.appendChild(document.createElement("button"));
  pressed.focus();
  const asked = await ask();
  pressed.disabled = true; // It cannot take the keyboard yet, so it is tried again and again.
  pressed.blur();
  await press("Leave it as it is");
  await sees(() => expect(asked.end).not.toBeNull());
  const looks = vi.spyOn(Document.prototype, "activeElement", "get");
  await sees(() => expect(looks).toHaveBeenCalled());
  await act(async () => root.unmount());
  looks.mockClear();
  await new Promise((go) => setTimeout(go, 200));
  expect(looks).not.toHaveBeenCalled();
  pressed.remove();
});

test("each way that Nora names is offered and no other, and where she wants something stronger by then that is", async () => {
  await ask(["code"]);
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  expect(buttons()).not.toContain("Use your passkey");
  await ask(["second_factor"]);
  expect([box.querySelector("#acct"), !!box.querySelector("[autocomplete=one-time-code]"), buttons().includes("Use your passkey")]).toEqual([null, true, false]);
  reply = { status: 403, body: { error: "fresh_proof_required", step: "second_factor", steps: ["passkey"] } };
  await act(async () => {
    const field = box.querySelector("input")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "１２３ 456");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  await sees(() => expect(buttons()).toEqual(["Use your passkey", "Leave it as it is"]));
  expect(shown).toEqual([{ kind: "second_factor", code: "123456" }]);
});

test("whoever has no passkey yet and looks after something types the code from whoever runs Nora, and a wrong one is said", async () => {
  await ask(["host_code"], { atHost: true });
  expect([box.textContent, buttons()]).toEqual([expect.stringContaining("Code from whoever runs this Nora"), ["It's me", "Leave it as it is"]]);
  reply = { status: 403, body: { error: "refused" } };
  const types = async (code: string) => {
    await act(async () => {
      const field = box.querySelector("input")!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, code);
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  };
  await types("ｋ7pqr-m2xyz");
  await sees(() => expect(box.querySelector("[role=alert]")!.textContent).toContain("Ask them for a new one."));
  expect(shown).toEqual([{ kind: "host_code", code: "K7PQR-M2XYZ" }]);
});

test("where there is no way it says so and offers nothing but to leave; where the ways cannot be read, to try again", async () => {
  await ask([], { atHost: true });
  expect([box.textContent, buttons()]).toEqual([expect.stringContaining("has to set up the first one with you"), ["Leave it as it is"]]);
  await ask([]);
  expect([box.textContent, buttons()]).toEqual([expect.stringContaining("There is no way to confirm here that it's you."), ["Leave it as it is"]]);
  ways = null;
  await ask(["code"]);
  await sees(() => expect(box.textContent).toContain("The ways to sign in can't be read right now."));
  expect(box.querySelector("#acct")).toBeNull();
});

test("somebody who has only Discord signs in with it again: back to the same page, with nothing done meanwhile", async () => {
  const to = vi.spyOn(leaving, "to").mockImplementation(() => {}), was = location.href;
  history.replaceState(null, "", "/you?view=control");
  ways = { code_platforms: [], passkey: false, providers: ["discord"] };
  const asked = await ask(["code"]);
  await sees(() => expect(buttons()).toEqual(["Sign in with Discord", "Leave it as it is"]));
  expect(box.textContent).not.toContain("There is no way");
  const about = [...box.querySelectorAll("button")][0]!.getAttribute("aria-describedby")!;
  expect([...box.querySelectorAll("p")].find((p) => p.id === about)!.textContent).toBe("Discord signs in whoever it knows in this browser, so check there that the account is yours. You come back to this page. What you wanted to do is not done then, so press it again.");
  await press("Sign in with Discord");
  await sees(() => expect(to.mock.calls).toEqual([["https://discord.example/go"]]));
  expect(JSON.parse(sessionStorage.getItem("nora/provider")!)).toEqual({ provider: "discord", ceremony: "c-1", next: "/you?view=control", inside: true, again: true });
  expect([asked.times, asked.end, shown]).toEqual([1, null, []]);
  sessionStorage.clear();
  history.replaceState(null, "", was);
});

const DISCORD = "Sign in with Discord", LEAVE = "Leave it as it is", NO_WAY = "There is no way to confirm here that it's you.";
test.each([
  ["codes are off and there is Discord", { step: "sign_in", steps: [] }, { code_platforms: [], passkey: false, providers: ["discord"] }, [DISCORD, LEAVE], "Show that it is you."],
  ["she names no code, whatever the ways say", { step: "sign_in", steps: [] }, { code_platforms: ["signal"], passkey: true, providers: ["discord"] }, [DISCORD, LEAVE], "Show that it is you."],
  ["codes are off and there is nothing else", { step: "sign_in", steps: [] }, { code_platforms: [], passkey: true, providers: [] }, [LEAVE], NO_WAY],
  ["they need something stronger and have none", { step: "second_factor", steps: [], reason: "set_up_at_host" }, { code_platforms: ["signal"], passkey: true, providers: ["discord"] }, [LEAVE], "has to set up the first one with you"],
])("as Nora words it where %s", async (_, refusal, there, offered, words) => {
  ways = there;
  await ask([], needsProof({ error: "fresh_proof_required", ...refusal })!);
  await sees(() => expect([buttons(), box.textContent]).toEqual([offered, expect.stringContaining(words)]));
  expect([box.querySelector("#acct"), box.textContent!.includes(NO_WAY)]).toEqual([null, words === NO_WAY]);
});

test("Discord stands beside the code where both would do, and is not offered to somebody who has something stronger", async () => {
  ways = { code_platforms: ["signal"], passkey: true, providers: ["discord"] };
  await ask(["code"]);
  await sees(() => expect([!!box.querySelector("#acct"), buttons().includes("Sign in with Discord")]).toEqual([true, true]));
  await ask(["passkey", "second_factor"]);
  expect(buttons()).toEqual(["Use your passkey", "It's me", "Leave it as it is"]);
});

test("while no app can send a code it is said so, and that it is asked again by itself; Discord still does", async () => {
  ways = { code_platforms: [], codes_unavailable: true, passkey: true, providers: [] };
  await ask(["code"]);
  await sees(() => expect(box.textContent).toContain("This asks again by itself. Nothing was changed."));
  expect([buttons(), box.querySelector("form"), box.textContent!.includes(NO_WAY)]).toEqual([[LEAVE], null, false]);
  await act(async () => root.unmount());
  ways = { ...ways, providers: ["discord"] };
  root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><ProofAsked /></QueryClientProvider>));
  await ask(["code"]);
  await sees(() => expect(buttons()).toEqual([DISCORD, LEAVE]));
});

test("the question can be left at every step", async () => {
  const asked = await ask();
  await press("Leave it as it is");
  await sees(() => expect(asked.end).toEqual({ outcome: "denied", reason: "left" }));
  const again: { end: Done | null } = { end: null };
  await act(async () => { void withProof(async () => ({ outcome: "denied", reason: "needs_proof", step: "sign_in" })).then((end) => { again.end = end; }); });
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  localStorage.setItem("nora/country", "HK");
  await act(async () => {
    const field = box.querySelector<HTMLInputElement>("#acct")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "+12025550123");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  await sees(() => expect(box.querySelector("#code")).not.toBeNull());
  // Whoever is asked here is signed in already.
  expect(box.textContent).not.toContain("You stay signed in");
  await press("Leave it as it is");
  await sees(() => expect(again.end).toEqual({ outcome: "denied", reason: "left" }));
});
