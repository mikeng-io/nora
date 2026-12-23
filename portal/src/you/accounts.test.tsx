// Linking and unlinking, in the build that asks Nora: what is said before anybody agrees, and that nothing counts before she says so.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("glisse", () => ({ SegmentedControl: () => null, Modal: ({ open, children }: { open: boolean; children: ReactNode }) => (open ? <div role="dialog">{children}</div> : null) }));

const WHEN = "2026-12-01T00:00:00Z", CODE = "7K2M-9QXD-4TBH";
type Reply = { status?: number; body: object };
let providers: string[], root: Root, box: HTMLElement, sent: Record<string, unknown>[], held: { accounts: object[]; links: object[]; proofs: object[] }, replies: Reply[], client: QueryClient, session: (typeof import("../shell/session"))["session"], draw: () => Promise<void>;
const later = (ms: number) => new Date(Date.now() + ms).toISOString();

beforeEach(async () => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  sent = []; replies = []; providers = [];
  held = { accounts: [signal], links: [], proofs: [] };
  const { api } = await import("../api/client");
  vi.spyOn(api, "GET").mockImplementation((async (path: string) => ({ data: { outcome: "ok", when: WHEN, payload: { items: held[path.split("/").at(-1) as keyof typeof held], complete: true, next_cursor: null, order: "id" } }, response: new Response() })) as never);
  vi.spyOn(api, "POST").mockImplementation((async (path: string, { body }: { body: Record<string, unknown> }) => {
    if (path === "/v1/sign-in/ways") return { data: { code_platforms: [], passkey: false, providers }, response: new Response() };
    sent.push(body);
    const { status = 200, body: said } = replies.shift()!, response = new Response(null, { status });
    return status < 400 ? { data: said, response } : { error: said, response };
  }) as never);
  const [{ Accounts }, { ProofAsked }, sessions] = await Promise.all([import("./Accounts"), import("../shell/proof"), import("../shell/session")]);
  session = sessions.session;
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  draw = async () => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    document.body.append((box = document.createElement("div")));
    root = createRoot(box);
    await act(async () => root.render(<QueryClientProvider client={client}><Accounts /><ProofAsked /></QueryClientProvider>));
    await sees(() => expect(box.querySelectorAll(".rows > li")).toHaveLength(held.accounts.length));
  };
});
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

const signal = { id: "a-1", platform: "signal", label: "…4821", can: ["link", "unlink"], reason: null };
const link = (over: object = {}, mine = false, theirs = false) => ({
  id: "l-1", revision: "r-1", state: "open", asked: { platform: "whatsapp", label: "…0932", yours: false, approved: theirs }, brought: { platform: "signal", label: "…4821", yours: true, approved: mine },
  effect: { survivor: "brought", joins_access: true, joins_private_conversation: true, ends_other_sign_ins: true }, opened_at: WHEN, until: later(600_000), ...over,
});
const theirsStays = { effect: { survivor: "asked", joins_access: true, joins_private_conversation: true, ends_other_sign_ins: true } };
const done = (payload: object = {}): Reply => ({ body: { outcome: "complete", payload } });
const refused = (reason: string): Reply => ({ body: { outcome: "rejected", payload: { reason } } });
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 4_000 });
const button = (name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent === name);
const press = (name: string) => act(async () => button(name)!.click());
const alert = () => box.querySelector("[role=alert].danger")?.textContent;
const give = async (code: string) => {
  await act(async () => {
    const field = box.querySelector("form input")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, code);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
};
const kept = () => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, history.state, document.title]);

test("a code is shown until it lapses, is there again after a walk through other pages, and is kept nowhere", async () => {
  replies = [done({ code: CODE, until: later(1_500) })];
  await draw();
  await press("Link another");
  await press("Show a code");
  await sees(() => expect(box.querySelector(".linkcode")?.textContent).toBe(CODE));
  expect(kept()).not.toContain(CODE);
  // Whoever shows one need not enter one, though they may choose to.
  expect([box.querySelector("form"), !!button("Enter one from there instead")]).toEqual([null, true]);
  await act(async () => root.unmount());
  box.remove();
  await draw();
  await press("Link another");
  expect(box.querySelector(".linkcode")?.textContent).toBe(CODE);
  // A timer draws it, so nothing of the test's own may hold the drawing back.
  await vi.waitFor(() => expect(box.textContent).toContain("That code is over."), { timeout: 4_000 });
  expect([box.innerHTML.includes(CODE), !!button("Show a new code")]).toEqual([false, true]);
});

test("a code of one person is never shown to the next on the same page", async () => {
  replies = [done({ code: CODE, until: later(600_000) })];
  await draw();
  await press("Link another");
  await press("Show a code");
  await sees(() => expect(box.innerHTML).toContain(CODE));
  await act(async () => session.set({ ...session.get(), person: "person-other" }));
  expect(box.innerHTML).not.toContain(CODE);
});

test("a code that was brought opens a request, which links nothing and says what will be so before anybody agrees", async () => {
  replies = [refused("no_such_code"), done({ link: "l-1" })];
  await draw();
  await press("Link another");
  await give("wrong");
  await sees(() => expect(alert()).toContain("That code does not work."));
  held.links = [link()];
  await give(` ${CODE} `);
  await sees(() => expect(document.activeElement?.id).toBe("l-l-1"));
  const said = box.querySelector(".request")!.textContent!;
  for (const each of ["Link Signal …4821 with WhatsApp …0932?", "You stay who you are to Nora", "Nobody chooses this", "whatever either could", "one private conversation", "The other account is signed out everywhere, and its passkeys", "Unlinking later does not take this apart", "Nothing is linked yet"]) expect(said).toContain(each);
  expect([sent.at(-1), box.querySelector("form"), kept().includes(CODE), box.textContent!.includes("Linked.")]).toEqual([expect.objectContaining({ kind: "link", subject: "a-1", code: CODE }), null, false, false]);
});

test("whoever does not stay is told that they are signed out here and lose what they prove themselves with", async () => {
  held.links = [link(theirsStays)];
  await draw();
  await sees(() => expect(box.querySelector(".request")).not.toBeNull());
  const said = box.querySelector(".request")!.textContent!;
  expect([said.includes("Nora goes on with the person she knows as WhatsApp …0932"), said.includes("You are signed out everywhere, here too, and your passkeys and authenticator app end")]).toEqual([true, true]);
});

test("agreeing names what was looked at, and while the other has not agreed nothing is said to be linked", async () => {
  held.links = [link()];
  replies = [done({ state: "waiting" })];
  await draw();
  await sees(() => expect(button("Agree")).toBeDefined());
  held.links = [link({}, true)];
  await press("Agree");
  await sees(() => expect(box.textContent).toContain("Nothing is linked until the other account agrees too"));
  expect([sent[0], button("Agree"), box.textContent!.includes("Linked."), session.get().person]).toEqual([expect.objectContaining({ kind: "approve_link", subject: "l-1", revision: "r-1" }), undefined, false, "person-you"]);
});

test("what changed meanwhile is not agreed to, and has to be looked at again", async () => {
  held.links = [link()];
  replies = [refused("stale_revision"), done({ state: "waiting" })];
  await draw();
  await sees(() => expect(button("Agree")).toBeDefined());
  held.links = [link({ ...theirsStays, revision: "r-2" })];
  await press("Agree");
  await sees(() => expect(box.textContent).toContain("Look again before you decide."));
  await sees(() => expect(box.textContent).toContain("Nora goes on with the person she knows as"));
  expect(button("Agree")).toBeDefined();
  await press("Agree");
  expect(sent.map((s) => s.revision)).toEqual(["r-1", "r-2"]);
});

test("the last yes links: who stays is told so, and who does not is signed out", async () => {
  held.links = [link({}, false, true)];
  replies = [done({ state: "linked" }), done({ state: "linked" })];
  await draw();
  await sees(() => expect(button("Agree")).toBeDefined());
  held.links = [];
  await press("Agree");
  await sees(() => expect(box.textContent).toContain("Linked. The other account is yours now."));
  expect(session.get().person).toBe("person-you");
  held.links = [link(theirsStays, false, true)];
  await act(async () => void (await client.invalidateQueries({ queryKey: ["links"] })));
  await sees(() => expect(button("Agree")).toBeDefined());
  await press("Agree");
  await sees(() => expect(session.get().person).toBeNull());
});

test("a yes that Nora could not carry out yet is told as written down, not as done and not as lost", async () => {
  held.links = [link({}, false, true)];
  replies = [{ body: { outcome: "incomplete" } }];
  await draw();
  await sees(() => expect(button("Agree")).toBeDefined());
  held.links = [link({ state: "finishing" }, true, true)];
  await press("Agree");
  await sees(() => expect(box.textContent).toMatch(/Nora is linking them now.*Your yes is written down\./));
  expect([box.textContent!.includes("Linked."), button("Don't link")]).toEqual([false, undefined]);
});

test("unlinking says first that it signs them out everywhere, and only Nora's word that it is done does", async () => {
  replies = [refused("account_not_proved"), done()];
  await draw();
  await press("Unlink");
  expect([sent, document.activeElement?.textContent]).toEqual([[], "Keep it"]);
  expect(box.querySelector(".leave")!.textContent).toMatch(/^This signs you out everywhere, here too\..*the only account she knows you by/);
  await press("Sign out and unlink");
  await sees(() => expect(alert()).toContain("sign in with it"));
  expect(session.get().person).toBe("person-you");
  await press("Unlink");
  await press("Sign out and unlink");
  await sees(() => expect(session.get().person).toBeNull());
  expect(sent.map((s) => [s.kind, s.subject])).toEqual([["unlink", "a-1"], ["unlink", "a-1"]]);
});

test("an account that cannot be linked has no button, and says why; what holds for all of them is said once", async () => {
  held.accounts = [{ ...signal, can: ["unlink"], reason: "linking_not_set_up" }, { ...signal, id: "a-2", can: [], reason: "linking_not_set_up" }, { ...signal, id: "a-3", can: [], reason: "account_not_proved" }, { ...signal, id: "a-4", can: null, reason: null }, { id: "a-5", platform: "discord", label: null }];
  await draw();
  const rows = [...box.querySelectorAll(".rows > li")];
  expect(rows.map((r) => [...r.querySelectorAll("button")].map((b) => b.textContent))).toEqual([["Unlink"], [], [], [], []]);
  expect(box.textContent!.split("Linking accounts is not set up on this Nora.")).toHaveLength(2);
  expect([rows[2]!.textContent, rows[3]!.textContent, rows[4]!.textContent]).toEqual(["Signal…4821To do more with it here, sign in with it", "Signal…4821Nora can't tell right now what can be done with it", "Discord"]);
});

test("an account that wants a sign-in of its own leads there only where Nora offers that platform's, and comes back to this page", async () => {
  held.accounts = [{ id: "a-5", platform: "discord", label: "ines.k", can: [], reason: "account_not_proved" }, { ...signal, can: [], reason: "account_not_proved" }];
  await draw();
  expect(button("Sign in with it")).toBeUndefined();
  await act(async () => root.unmount());
  box.remove();
  providers = ["discord"];
  await draw();
  await sees(() => expect([...box.querySelectorAll("button")].map((b) => b.textContent)).toEqual(["Sign in with it"]));
  const { leaving } = await import("../gate/Provider"), to = vi.spyOn(leaving, "to").mockImplementation(() => {});
  replies = [{ body: { ceremony: "c-1", url: "https://discord.example/go" } }];
  await press("Sign in with it");
  await sees(() => expect(to.mock.calls).toEqual([["https://discord.example/go"]]));
  expect(JSON.parse(sessionStorage.getItem("nora/provider")!)).toEqual({ provider: "discord", ceremony: "c-1", next: "/you?view=control", inside: true });
  sessionStorage.clear();
});

test("whoever looks after something proves themselves first, and then may link", async () => {
  held.accounts = [{ ...signal, can: [], reason: "second_factor_needed" }];
  held.proofs = [{ id: "second_factor:x", kind: "second_factor" }];
  replies = [{ body: { until: WHEN } }];
  await draw();
  await sees(() => expect(button("Confirm it's me")).toBeDefined());
  await press("Confirm it's me");
  await sees(() => expect(box.querySelector("[role=dialog] form")).not.toBeNull());
  held.accounts = [signal];
  await give("123456");
  await sees(() => expect(button("Link another")).toBeDefined());
  expect(sent).toEqual([{ kind: "second_factor", code: "123456" }]);
});
