import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { Unavailable, Unserved } from "../api/client";
import { demo } from "../api/demo";
import { ok, page, people } from "../api/sample/common";
import { routes } from "../api/sample/fetch";
import { held } from "../api/sample/merged";
import { sampleProposed } from "../api/sample/proposed";
import { Panel } from "../circle/Panel";
import Conversation from "../conversation/Conversation";
import { talk } from "../conversation/state";
import { unsent } from "../conversation/unsent";
import { t } from "../i18n";
import MusicPage from "../music/MusicPage";
import { Held } from "../threads/ReadNotice";
import { ThreadsPage } from "../threads/ThreadsPage";
import { tied } from "../thread/poses";
import { YouPage } from "../you/YouPage";
import { askAgain, present } from "./session";

let box: HTMLElement, root: Root;
async function show(what: () => ReactNode) {
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: what });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
}
const sees = (check: () => void) => vi.waitFor(() => act(async () => check()), 5_000);
/** Nora's answers to these paths for one test, before those of the sample. */
let own = 0;
const answers = (path: RegExp, give: (url: URL) => object) => { own++; routes.unshift(["GET", path, (_m, _r, url) => new Response(JSON.stringify(give(url)))]); };
const press = (button: Element | null) => act(async () => (button as HTMLElement).click());

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const Watch = class { observe() {} unobserve() {} disconnect() {} };
  vi.stubGlobal("ResizeObserver", Watch);
  vi.stubGlobal("IntersectionObserver", Watch);
  Object.assign(HTMLElement.prototype, { scrollTo: () => {}, scrollIntoView: () => {} });
  askAgain();
  present({ person: people.you, operator: true });
  demo.answers.set("nothing");
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.answers.set("now"); talk.open.set(false); });
  routes.splice(0, own);
  own = 0;
  vi.restoreAllMocks();
  document.body.replaceChildren();
  localStorage.clear();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

test("with no thread yet, the page leads to the conversation", async () => {
  talk.open.set(false);
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.querySelector(".begins h2")?.textContent).toBe(t("threads.none")));
  await press(box.querySelector(".begins button"));
  expect(talk.open.get()).toBe(true);
});

test("an example goes into the message box and no further, another takes its place, and neither replaces somebody's own words", async () => {
  await show(() => <Conversation onClose={() => {}} />);
  await sees(() => expect(box.querySelectorAll(".examples button").length).toBe(3));
  const say = () => box.querySelector<HTMLTextAreaElement>("#say")!, examples = () => box.querySelector<HTMLElement>(".examples")!;
  for (const example of examples().children) {
    await press(example);
    expect([say().value, document.activeElement, unsent.get().waiting]).toEqual([example.textContent, say(), []]);
    expect(examples().hasAttribute("inert")).toBe(false);
  }
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(say(), "my own"); say().dispatchEvent(new Event("input", { bubbles: true })); });
  expect([say().value, examples().hasAttribute("inert")]).toEqual(["my own", true]);
});

test("a list of which only a part came is not said to be empty, though that part is", async () => {
  const part = (complete: boolean) => ({ outcome: "ok", payload: { items: [], complete } });
  await show(function Two() {
    const [some, all] = [false, true].map((complete) => useQuery({ queryKey: [complete], queryFn: () => part(complete) }));
    return <><div id="some"><Held read={some!} what="This">{() => null}</Held></div><div id="all"><Held read={all!} what="This">{() => null}</Held></div></>;
  });
  await sees(() => expect(box.querySelectorAll("#all .nothing").length).toBe(1));
  expect([box.querySelectorAll("#some .nothing").length, box.querySelector("#some")!.textContent]).toEqual([0, t("read.partly")]);
});

test("the map says what brings people onto it only where all was read, and promises plans and places only where they can be shown", async () => {
  const empty = async () => { await show(() => <Panel />); await sees(() => expect(box.textContent).toContain("Sunday hikers")); return [...box.querySelectorAll(".nothing p")].map((p) => p.textContent); };
  expect(await empty()).toEqual([t("circle.nothing"), t("circle.nothingPlanned")]);
  const places = vi.spyOn(sampleProposed, "mapPlaces");
  for (const [error, said] of [[new Unserved(), [t("circle.nothing")]], [new Unavailable(), []]] as const) {
    await act(async () => root.unmount());
    places.mockRejectedValue(error);
    expect(await empty()).toEqual(said);
  }
});

const room = (unit: string) => ({ id: `room-${unit}`, platform: "signal", unit, name: `Room of ${unit}` });
const none = () => t("you.noneHere");
test.each([
  ["nothing is believed in either", [] as string[], ["Nora gets to know you as you talk."], 0],
  ["something is believed in one", ["b"], [], 1],
])("whoever is in two circles sees the empty page once, and only for both: %s", async (_, full, large, small) => {
  demo.answers.set("now");
  answers(/management\/rooms$/, () => ok(page([room("a"), room("b")])));
  answers(/graph\/claims$/, (url) => ok(page(full.includes(url.searchParams.get("unit")!) ? held().slice(0, 1) : [])));
  await show(() => <YouPage view="beliefs" show={() => {}} />);
  await sees(() => expect([[...box.querySelectorAll(".begins h2")].map((h) => h.textContent), box.querySelectorAll(".slip").length]).toEqual([large, full.length]));
  expect([box.textContent!.split(none()).length - 1, box.textContent!.includes("Room of a")]).toEqual([small, !!full.length]);
});

test.each([["Threads", () => <ThreadsPage />], ["Music", () => <MusicPage />], ["You", () => <YouPage view="beliefs" show={() => {}} />]])("rooms that came only in part and none of them do not say on %s that there is none", async (_, draw) => {
  answers(/management\/rooms$/, () => ok({ ...page([]), complete: false }));
  await show(draw);
  await sees(() => expect(box.textContent).toContain(t("read.partly")));
  expect(box.querySelector(".begins")).toBeNull();
});

test("the ribbon is told when the drawing that it begins in goes", async () => {
  await show(() => <ThreadsPage />);
  await sees(() => expect(box.querySelector(".begins")).not.toBeNull());
  const before = tied.get();
  await act(async () => root.unmount());
  expect(tied.get()).toBeGreaterThan(before);
});
