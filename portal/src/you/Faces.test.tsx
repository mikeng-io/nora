import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { api } from "../api/client";
import { q } from "../api/queries";
import { people } from "../api/sample/common";
import { t } from "../i18n";
import { ProofAsked } from "../shell/proof";
import { askAgain, facesAsked, present, signedOut } from "../shell/session";
import { FacesAsked, facesLed } from "./Faces";
import { onceDone } from "../testWait";

vi.mock("@portal/ui/dialog", () => import("../shell/inPlace"));
vi.mock("glisse", () => ({
  SegmentedControl: () => null, Switch: () => null, Glass: "div",
}));

/** What waits for an answer on a page, or says there what happened. */
const BESIDE = ["undone", "drafts", "renewed", "leave", "forgets"];
let box: HTMLElement, root: Root | undefined, recognition: { state: string; since: null; told?: boolean; everywhere?: boolean; group_pictures?: boolean } | null, sent: string[], refuses: boolean, fails: boolean, unread: boolean, client: ReturnType<typeof newCache>, inView: boolean, seenWatch: ((visible: boolean, ratio?: number) => void)[], observed: Element[];
/** The pages under the question: a full one, and what a first day shows.
 * By default `q.recognition` has answered before the page shows (as on a second page); `late` simulates an answer arriving after the page already stands. */
async function open(at = "/", { late = false, visible = true }: { late?: boolean; visible?: boolean } = {}) {
  inView = visible;
  seenWatch = [];
  observed = [];
  client = newCache();
  if (!late) await client.prefetchQuery({ ...q.recognition, networkMode: "always" });
  const top = createRootRoute({ staticData: { called: "Nora" }, component: () => <><main><div className="off" /><Outlet /><FacesAsked /></main><ProofAsked /></> });
  const page = (path: string, what: ReactNode) => createRoute({ getParentRoute: () => top, path, staticData: { called: "Nora" }, component: () => what });
  const router = createRouter({ routeTree: top.addChildren([page("/", <><h1>Home</h1><a href="/x">A full page</a></>), page("/next", <><h1>Next</h1><a href="/x">Another page</a></>), page("/empty", null), page("/first", <div className="nothing begins">What will stand here</div>), page("/you", <><h1>You</h1><div hidden><div className="faceq" /></div></>), page("/you/control", <div className="faceq" />), page("/loading", <div className="tacked" />), page("/window", <><a href="/x">A page</a><dialog open>A picture</dialog></>), ...BESIDE.map((what) => page(`/${what}`, <><a href="/x">A page</a><p className={what} /></>))]), history: createMemoryHistory({ initialEntries: [at] }) });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
  await vi.waitFor(() => onceDone(() => expect(client.getQueryState(["recognition"])?.status).not.toBe("pending")), 5_000);
  await rest();
  return (to: string) => act(async () => { await router.navigate({ to: to as never }); await new Promise((go) => setTimeout(go, 20)); });
}
const rest = () => act(async () => { await new Promise((go) => setTimeout(go, 20)); });
const leave = async () => { await act(async () => root?.unmount()); root = undefined; };
const card = () => box.querySelector(".faceask");
const press = (name: string) => act(async () => { [...box.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!.click(); await new Promise((go) => setTimeout(go, 20)); });

// The code steps read this field's module when they are shown, which on a busy machine outlasts a wait.
beforeAll(() => import("../gate/PhoneField"), 30_000);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class {
    private readonly cb: (entries: { isIntersecting: boolean; intersectionRatio: number }[]) => void;
    constructor(cb: (entries: { isIntersecting: boolean; intersectionRatio: number }[]) => void) { this.cb = cb; }
    observe(el: Element) {
      observed.push(el);
      const tell = (visible: boolean, ratio = visible ? 1 : 0) => this.cb([{ isIntersecting: visible, intersectionRatio: ratio }]);
      seenWatch.push(tell);
      if (inView) tell(true, 1);
    }
    disconnect() {}
  });
  recognition = { state: "unanswered", since: null }; sent = []; refuses = fails = unread = false; inView = true; seenWatch = []; observed = [];
  signedOut(); askAgain();
  present({ person: people.you, operator: false });
  // All but the person themselves and their answers comes from the sample.
  const get = api.GET.bind(api) as (...a: unknown[]) => Promise<never>, post = api.POST.bind(api) as (...a: unknown[]) => Promise<never>;
  vi.spyOn(api, "GET").mockImplementation((async (path: string, ...rest: unknown[]) => path !== "/v1/management/identities" ? get(path, ...rest) : unread ? { error: { outcome: "unavailable", when: "2026-12-01T00:00:00Z" }, response: new Response(null, { status: 503 }) } : ({ data: { outcome: "ok", when: "2026-12-01T00:00:00Z", payload: { items: [{ id: people.you.id, name: "Ines", self: true, recognition }] } }, response: new Response() })) as never);
  vi.spyOn(api, "POST").mockImplementation((async (path: string, init: { body: { kind: string } }) => {
    if (path !== "/v1/management/operations") return post(path, init);
    const { body } = init;
    sent.push(body.kind);
    if (fails) return { error: { outcome: "unavailable" }, response: new Response(null, { status: 503 }) };
    if (refuses) return { error: { error: "fresh_proof_required", step: "sign_in" }, response: new Response(null, { status: 403 }) };
    recognition = body.kind === "acknowledge_recognition" ? { ...recognition!, told: true } : { state: body.kind === "turn_on_recognition" ? "on" : "off", since: null };
    return { data: { outcome: "complete" }, response: new Response() };
  }) as never);
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => { await leave(); box.remove(); signedOut(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test("whoever has not answered is asked, with a yes and a no that look the same", async () => {
  await open();
  expect(card()?.textContent).toContain(t("faces.title"));
  const [yes, no] = [...card()!.querySelectorAll(".yesno button")];
  expect([yes!.className, yes!.textContent, no!.textContent]).toEqual([no!.className, "Yes", "No"]);
  expect(card()!.contains(document.activeElement)).toBe(false);
});

test.each([["on"], ["off"], ["not_started"], [null]])("nobody is asked where the state is %s", async (state) => {
  recognition = state === null ? null : { state, since: null };
  await open();
  expect(card()).toBeNull();
});

test("closing it is no answer: nothing is sent, and a page loaded anew does not ask again until they sign in anew", async () => {
  await open();
  await press(t("faces.close"));
  expect([card(), sent]).toEqual([null, []]);
  await leave();
  await open();
  expect(card()).toBeNull();
  await leave();
  signedOut();
  present({ person: people.you, operator: false });
  await open();
  expect(card()).not.toBeNull();
});

test.each([["No", undefined], ["Yes", "held"]])("after a %s the pictures that were read with her names of them are %s", async (name, kept) => {
  await open();
  client.setQueryData(["pictures", "unit"], "held");
  await press(name);
  expect(client.getQueryData(["pictures", "unit"])).toBe(kept);
});

test("whoever was asked before the page was loaded is not asked again", async () => {
  facesAsked.keep(facesAsked.stay(people.you.id));
  await open();
  expect(card()).toBeNull();
});

test("a no is sent at once, and asks for no proof even where Nora would want one", async () => {
  refuses = true;
  await open();
  await press("No");
  expect([sent, box.querySelector("[role=dialog]")]).toEqual([["turn_off_recognition"], null]);
});

test("a yes asks for fresh proof, and is not said before it", async () => {
  refuses = true;
  await open();
  await press("Yes");
  expect(sent).toEqual(["turn_on_recognition"]);
  await vi.waitFor(() => onceDone(() => expect(box.querySelector("[role=dialog] #acct")).not.toBeNull()), 15_000);
  // One question at a time: its own waits meanwhile, and stands there again for whoever leaves the other.
  expect(card()!.matches("[hidden]")).toBe(true);
  await press(t("proof.leave"));
  await vi.waitFor(() => onceDone(() => expect([box.querySelector("[role=dialog]"), card()!.matches("[hidden]"), card()!.textContent!.includes(t("faces.title"))]).toEqual([null, false, true])), 15_000);
  expect(sent).toEqual(["turn_on_recognition"]);
});

test.each(BESIDE)("beside .%s it is not put, sends nothing, and comes on the next page", async (what) => {
  const go = await open(`/${what}`);
  expect([card(), sent, localStorage.getItem("nora/faces-asked")]).toEqual([null, [], null]);
  await go("/");
  expect([!!card(), sent]).toEqual([true, []]);
});

test.each([["Yes", "faces.saidYes", "faces.afterYes"], ["No", "faces.saidNo", "faces.afterNo"]] as const)("after a %s it says so on that page, and goes with it", async (name, title, after) => {
  const go = await open();
  await press(name);
  expect([card()?.textContent?.includes(t(title)), card()?.textContent?.includes(t(after)), card()!.querySelector(".yesno")]).toEqual([true, true, null]);
  await vi.waitFor(() => expect(card()!.contains(document.activeElement)).toBe(true), 15_000);
  await go("/you");
  expect(card()).toBeNull();
  await go("/");
  expect(card()).toBeNull();
});

test.each([[false], [true]])("an answer that did not reach her is not told as said, and the question stays with the fault (she cannot be read either: %s)", async (silent) => {
  await open();
  fails = true; unread = silent;
  await press("Yes");
  await rest();
  expect([card()?.textContent?.includes(t("faces.title")), card()?.textContent?.includes(t("act.unreached")), card()?.textContent?.includes(t("faces.saidYes"))]).toEqual([true, true, false]);
});

test("nobody is asked on what was read before, once it cannot be read again", async () => {
  await open();
  unread = true;
  await act(async () => { await client.invalidateQueries({ queryKey: ["recognition"] }); });
  await rest();
  expect([client.getQueryState(["recognition"])?.status, card()]).toEqual(["error", null]);
});

test("Escape in the card closes it like its cross, and closes nothing else", async () => {
  await open();
  let prevented = false;
  const on = (e: Event) => { prevented = e.defaultPrevented; };
  document.addEventListener("keydown", on);
  await act(async () => { card()!.querySelector(".yesno button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true })); });
  document.removeEventListener("keydown", on);
  expect([card(), sent, prevented]).toEqual([null, [], true]);
});

test("under You it waits only where the question itself is seen", async () => {
  const go = await open("/you/control");
  expect(card()).toBeNull();
  await go("/you");
  expect(card()).not.toBeNull();
});

test("signing out takes the note that they were asked off the device", async () => {
  facesAsked.keep(facesAsked.stay(people.you.id));
  expect(localStorage.getItem("nora/faces-asked")).not.toBeNull();
  signedOut();
  expect(localStorage.getItem("nora/faces-asked")).toBeNull();
});

test("it never stands beside what a first day shows, nor before the page is there, and is not counted as put until it is seen", async () => {
  const go = await open("/first");
  expect([card(), localStorage.getItem("nora/faces-asked")]).toEqual([null, null]);
  await go("/loading");
  expect(card()).toBeNull();
  await go("/");
  await vi.waitFor(() => onceDone(() => expect([!!card(), localStorage.getItem("nora/faces-asked")?.split(" ")[0]]).toEqual([true, people.you.id])), 2_000);
  await go("/first");
  expect(card()).toBeNull();
});

test("it never comes into a page that stands already: a late answer waits for the next page", async () => {
  const go = await open("/", { late: true });
  expect([card(), localStorage.getItem("nora/faces-asked")]).toEqual([null, null]);
  await go("/next");
  await vi.waitFor(() => onceDone(() => expect([!!card(), localStorage.getItem("nora/faces-asked")?.split(" ")[0]]).toEqual([true, people.you.id])), 2_000);
});

test("it waits while a page has no content of its own yet, then appears after the page arrives", async () => {
  await open("/empty");
  expect([card(), localStorage.getItem("nora/faces-asked")]).toEqual([null, null]);
  // The lazy page arrives in <main>.
  await act(async () => {
    const page = document.createElement("div");
    page.className = "in";
    page.innerHTML = "<h1>Nora's API</h1><p>Endpoints</p>";
    box.querySelector("main")!.appendChild(page);
    await new Promise((go) => setTimeout(go, 20));
  });
  await vi.waitFor(() => onceDone(() => expect([!!card(), localStorage.getItem("nora/faces-asked")?.split(" ")[0]]).toEqual([true, people.you.id])), 2_000);
});

test("it counts as asked only once the row with Yes and No is in view, not when 2 px peek in", async () => {
  await open("/", { visible: false });
  expect([!!card(), observed.at(-1)?.className, localStorage.getItem("nora/faces-asked")]).toEqual([true, "yesno", null]);
  // 2 px peeking into view does not count as asked.
  await act(async () => { seenWatch.forEach((tell) => tell(true, 0.05)); await new Promise((go) => setTimeout(go, 350)); });
  expect(localStorage.getItem("nora/faces-asked")).toBeNull();
  // Without coming into view, reloading does not think they were already asked.
  await leave();
  await open("/", { visible: false });
  expect([!!card(), localStorage.getItem("nora/faces-asked")]).toEqual([true, null]);
  await act(async () => { seenWatch.forEach((tell) => tell(true, 1)); });
  await vi.waitFor(() => onceDone(() => expect(localStorage.getItem("nora/faces-asked")?.split(" ")[0]).toBe(people.you.id)), 2_000);
});

test("closing at the foot does not send focus to an off-screen link at the top", async () => {
  await open("/");
  const topLink = box.querySelector<HTMLElement>("main a")!;
  vi.spyOn(topLink, "getBoundingClientRect").mockReturnValue({ top: -200, bottom: -160, left: 0, right: 100, width: 100, height: 40, x: 0, y: -200, toJSON: () => ({}) });
  await press(t("faces.close"));
  await act(async () => { await new Promise((go) => requestAnimationFrame(() => go(undefined))); });
  expect(document.activeElement).not.toBe(topLink);
  expect(document.activeElement).toBe(box.querySelector("main"));
});

test("under an open window it is not put, waits for the next page, and goes when another opens", async () => {
  const go = await open("/window");
  expect([card(), facesAsked.of(facesAsked.stay(people.you.id))]).toEqual([null, false]);
  const turn = (to: boolean) => act(async () => { box.querySelector("dialog")!.toggleAttribute("open", to); await new Promise((ok) => setTimeout(ok, 20)); });
  // Closing the dialog does not jump the card into the standing page.
  await turn(false);
  expect([card(), facesAsked.of(facesAsked.stay(people.you.id))]).toEqual([null, false]);
  await go("/");
  expect(card()).not.toBeNull();
  const dialog = box.querySelector("main")!.appendChild(document.createElement("dialog"));
  await act(async () => { dialog.toggleAttribute("open", true); await new Promise((ok) => setTimeout(ok, 20)); });
  expect(card()).toBeNull();
});

test("whoever was led to the question under You does not meet it again on the next page", async () => {
  const go = await open("/you/control");
  await act(async () => facesLed(people.you.id));
  await go("/");
  expect(card()).toBeNull();
});

test("whoever is included is told so and asked nothing, with a way to turn it off beside it", async () => {
  recognition = { state: "included", since: null, told: false };
  await open();
  const words = card()!.textContent!;
  expect([t("faces.included"), t("faces.includedHow"), t("faces.includedOff")].every((w) => words.includes(w))).toBe(true);
  expect([words.includes(t("faces.title")), sent]).toEqual([false, []]);
  await press(t("you.recognition.offConfirm"));
  expect([sent, box.querySelector("[role=dialog]"), card()!.textContent!.includes(t("faces.afterNo"))]).toEqual([["turn_off_recognition"], null, true]);
});

test.each([["faces.understood"], ["faces.done"]] as const)("closed by %s it is told once: not on another device, nor after signing in anew", async (by) => {
  recognition = { state: "included", since: null, told: false };
  await open();
  await press(t(by));
  expect([card(), sent]).toEqual([null, ["acknowledge_recognition"]]);
  await leave();
  signedOut();
  localStorage.clear(); // Another device knows nothing of this one.
  present({ person: people.you, operator: false });
  await open();
  expect([card(), sent]).toEqual([null, ["acknowledge_recognition"]]);
});

test("where Nora could not note that they were told, they are told again when they next sign in", async () => {
  recognition = { state: "included", since: null, told: false };
  fails = true;
  await open();
  await press(t("faces.understood"));
  await leave();
  await open();
  expect(card()).toBeNull();
  await leave();
  signedOut();
  present({ person: people.you, operator: false });
  await open();
  expect(card()).not.toBeNull();
});

test("on a first day, when every page is still empty, they are told all the same, and nobody is asked", async () => {
  await open("/first");
  expect(card()).toBeNull();
  await leave();
  signedOut();
  present({ person: people.you, operator: false });
  recognition = { state: "included", since: null, told: false };
  await open("/first");
  expect(card()!.textContent).toContain(t("faces.included"));
});

test("somebody who is also in a group open to anyone is asked about that one beside being told", async () => {
  recognition = { state: "included", since: null, told: false, everywhere: false };
  await open();
  expect(card()!.textContent).toContain(t("faces.partly"));
  await press(t("faces.yesThere"));
  expect([sent, card()!.textContent!.includes(t("faces.saidYes"))]).toEqual([["turn_on_recognition"], true]);
});

test("where she names people in group chats too, the question and the notice say so", async () => {
  recognition = { state: "unanswered", since: null, group_pictures: true };
  await open();
  expect(card()!.textContent).toContain(t("faces.chats"));
  await leave();
  signedOut();
  present({ person: people.you, operator: false });
  recognition = { state: "included", since: null, told: false, group_pictures: true };
  await open();
  expect(card()!.textContent).toContain(t("faces.chats"));
});

test("whoever said yes to posts alone is told that group chats came to it, with a way to turn it off beside it", async () => {
  recognition = { state: "on", since: null, told: false, group_pictures: true };
  await open();
  const words = card()!.textContent!;
  expect([words.includes(t("faces.chatsNew")), words.includes(t("faces.includedHow")), sent]).toEqual([true, false, []]);
  expect([...card()!.querySelectorAll(".yesno button")].map((b) => b.textContent)).toEqual([t("you.recognition.offConfirm"), t("faces.understood")]);
  await press(t("faces.understood"));
  expect([card(), sent]).toEqual([null, ["acknowledge_recognition"]]);
});
