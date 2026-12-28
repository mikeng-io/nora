import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { Unavailable, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { ago, nothing, ok, page, people, rooms } from "../api/sample/common";
import { routes } from "../api/sample/fetch";
import { askAgain, present } from "../shell/session";
import { stirred } from "../thread/mood";
import { NoraPage } from "./NoraPage";
import { onceDone } from "../testWait";

vi.mock("../thread/Rosette", () => ({ Rosette: () => null }));
const health = vi.hoisted(() => ({ of: undefined as unknown }));
vi.mock("../api/sample/health", async (real) => { const its = await real<typeof import("../api/sample/health")>(); return { ...its, healthList: () => health.of ?? its.healthList() }; });

type Tool = Schemas["SystemTool"];
type Skill = Schemas["SystemSkill"];
const sample = routes.length;
let box: HTMLElement, root: Root, client: QueryClient;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  askAgain();
  present({ person: people.you, operator: false });
  client = newCache();
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); health.of = undefined; stirred.set(null); routes.splice(0, routes.length - sample); vi.useRealTimers(); vi.unstubAllGlobals(); });

async function show() {
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: NoraPage });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
  await vi.waitFor(async () => { await act(async () => { await new Promise((r) => setTimeout(r)); }); expect(client.isFetching()).toBe(0); });
}
const said = (what: string) => [...box.querySelectorAll(what)].map((e) => e.textContent);
/** From now on Nora answers a read of hers so. What it returns are the addresses that were asked for. */
function serves(what: "tools" | "skills", give: (unit: string | null) => object | null, status = 200) {
  const asked: string[] = [];
  routes.unshift(["GET", new RegExp(`^/v1/system/${what}$`), (_m, _r, url) => { asked.push(url.pathname + url.search); return new Response(JSON.stringify(give(url.searchParams.get("unit")) ?? nothing()), { status }); }]);
  return asked;
}
const some = <T,>(items: T[]) => ok({ ...page(items), complete: false }), away = () => ({ outcome: "unavailable", when: ago(0), payload: null });
const tool = (more: Partial<Tool> = {}): Tool => ({ id: "some_tool", title: "Some tool", group: "other", description: "Does something.", ...more });
const can = (tools: Partial<Tool>[]) => serves("tools", () => ok(page(tools.map(tool))));
const skill = (id: string, more: Partial<Skill> = {}): Skill => ({ id, title: id.replaceAll("-", " "), kind: "learned", when: `When ${id}.`, unit: "a", learned_at: ago(24 * 3), rests_on: 2, state: "new", ...more });
/** What she has in each unit, and what was written for her under no unit. */
const knows = (by: Record<string, Skill[] | null>) => serves("skills", (unit) => { const all = by[unit ?? "written"]; return all ? ok(page(all, "kind,id")) : null; });
const inRooms = (...of: [unit: string, name: string][]) => client.setQueryData(q.rooms.queryKey, ok(page(of.map(([unit, name], i) => ({ ...rooms.flat, id: `room-${i}`, unit, unit_name: `Group ${unit}`, name })), "id")));

test("what she can do is told in a few groups, each with a line only where she has what it speaks of", async () => {
  can([{ group: "social" }, { group: "web", id: "web_search" }, { group: "web", id: "web_fetch" }, { group: "places", id: "location_read" }, { group: "jobs" }, { group: "tomorrow" as never }]);
  await show();
  expect(said(".hung button")).toEqual(["Knows her way around", "Looks things upShe searches the web and reads what she finds.", "Works things out"]);
});

test("a public place is looked up only with a way to find one, and the web only by searching it", async () => {
  // As it is with shared locations on and routes off, and with nothing but the posts of others to read.
  can([{ group: "places", id: "place_read" }, { group: "places", id: "location_read" }, { group: "social", id: "social_read", description: "Reads what others post." }, { id: "math_run" }]);
  await show();
  expect(said(".hung button")).toEqual(["Knows her way around", "Works things out"]);
  // They are told all the same, with the rest.
  expect(said("#can-work li")).toEqual(["Reads what others post.", "Does something."]);
  await act(async () => root.unmount());
  client = newCache();
  can([{ group: "places", id: "place_read" }, { group: "places", id: "route_search" }]);
  await show();
  expect(said(".hung button")).toEqual(["Knows her way aroundShe looks up where something is and when it opens."]);
});

test("opened, it says each thing in the words it is served with, by its title where there are none, and never by the name of the code", async () => {
  can([{ group: "social", id: "social_search", description: "Searches a network." }, { group: "web", id: "web_fetch", description: "Reads a page." }, { group: "web", id: "web_search", title: "Search the web", description: null }, { group: "chat", id: "message_send" }]);
  await show();
  const web = box.querySelectorAll<HTMLButtonElement>(".hung button")[1]!, list = () => document.getElementById(web.getAttribute("aria-controls")!)!;
  expect([web.getAttribute("aria-expanded"), list().hasAttribute("inert")]).toEqual(["false", true]);
  await act(async () => web.click());
  expect([web.getAttribute("aria-expanded"), list().hasAttribute("inert")]).toEqual(["true", false]);
  expect([...list().querySelectorAll("li")].map((e) => e.textContent)).toEqual(["Reads a page.", "Search the web", "Searches a network."]);
  expect(box.textContent).not.toMatch(/web_search|social_search/);
  // One is open at a time.
  await act(async () => box.querySelector<HTMLButtonElement>(".hung button")!.click());
  expect(web.getAttribute("aria-expanded")).toBe("false");
});

test("what she learned stands under the group it belongs to, by when she uses it, with what it rests on", async () => {
  inRooms(["a", "Hikers"], ["b", "Flat"], ["b", "Garden"], ["c", "Work"]);
  knows({ a: [skill("ferry-times"), skill("navigation", { kind: "authored" })], b: [skill("split-bill", { when: null, title: "Split bill", state: "weakened", rests_on: 1 })], c: [], written: [skill("navigation", { kind: "authored", when: "Served." }), skill("rain-report", { kind: "authored", title: "Rain report", when: null })] });
  await show();
  expect(said(".sec")).toEqual(["Group a", "Group b"]);
  expect(said(".knotted li")).toEqual([
    "When ferry-times.ferry timesNewRests on 2 things she did or was told. Last changed 3 days ago.",
    "Split billFailed more than it workedRests on 1 thing she did or was told. Last changed 3 days ago.",
  ]);
  expect([...box.querySelectorAll(".knots")].map((k) => k.childElementCount)).toEqual([2, 1]);
  expect(box.querySelector(".nothing")).toBeNull();
  // Those that come with her have words here, any other its own.
  expect(said(".written li")).toEqual(["Planning a journeyWhen somebody plans how to get somewhere and when to leave.", "Rain report"]);
});

test("that she learned nothing is said once for all rooms, and only when each has answered", async () => {
  inRooms(["a", "Hikers"], ["b", "Flat"]);
  knows({ a: [], b: null, written: [skill("navigation", { kind: "authored" })] });
  await show();
  expect(said(".nothing")).toEqual(["There is no skill of her own to show you here yet. She learns one by doing the same thing more than once."]);
  await act(async () => root.unmount());
  client = newCache();
  inRooms(["a", "Hikers"], ["b", "Flat"]);
  serves("skills", (unit) => (unit === "b" ? away() : ok(page(unit ? [] : [skill("navigation", { kind: "authored" })]))));
  await show();
  expect([said(".nothing"), said(".note.bad")]).toEqual([[], ["What she learned here can't be read right now.Try again"]]);
  // What was written for her is another read, so it stands.
  expect(said(".written li").length).toBe(1);
});

test("where Nora serves none of it yet, she herself and the ways on are there, with one quiet line", async () => {
  for (const what of ["tools", "skills"] as const) serves(what, () => ({ error: "not_found" }), 404);
  await show();
  expect([said("h1"), said("h2"), said(".note, .nothing, .tacked"), said(".unserved")]).toEqual([["Nora"], [], [], ["What she can do and what she has learned can't be shown here yet."]]);
  expect([...box.querySelectorAll(".onward a")].map((a) => a.getAttribute("href"))).toEqual(["/you", "/status"]);
});

test("each read is made as Nora takes it: the tools with nothing more, and her skills once for everyone and once for each unit", async () => {
  inRooms(["a", "Hikers"], ["b", "Flat"], ["b", "Garden"]);
  const asked = [can([{}]), knows({ a: [], b: [], written: [] })];
  await show();
  expect(asked.map((a) => a.sort())).toEqual([["/v1/system/tools"], ["/v1/system/skills", "/v1/system/skills?unit=a", "/v1/system/skills?unit=b"]]);
});

test("what she can do and her skills fail each for itself, and can be asked for again", async () => {
  serves("tools", away);
  const skills = knows({ "unit-sample": [skill("ferry-times")], written: [skill("navigation", { kind: "authored" })] });
  await show();
  expect([said(".note.bad"), said(".hung button"), said(".knotted p")]).toEqual([["What she can do can't be read right now.Try again"], [], ["When ferry-times."]]);
  const tools = can([{ id: "math_run" }]), before = skills.length;
  await act(async () => box.querySelector<HTMLButtonElement>(".note.bad button")!.click());
  await vi.waitFor(() => onceDone(() => expect([said(".note.bad"), said(".hung b")]).toEqual([[], ["Works things out"]])));
  expect([tools.length, skills.length - before]).toEqual([1, 0]);
});

test("when what she can do is empty or unreadable, it says which instead of 'nothing here yet'", async () => {
  can([]);
  await show();
  expect(said(".blk:first-of-type .nothing")).toEqual(["Nora has no tools turned on here. Whoever runs Nora can turn them on."]);
  await act(async () => root.unmount());
  client = newCache();
  serves("tools", () => nothing());
  await show();
  expect(said(".blk:first-of-type .nothing")).toEqual(["What she can do can't be read here."]);
});

const MORE = "There is more than could be shown here.";
test("where only some could be told it is said so, and never that there is nothing", async () => {
  inRooms(["a", "Hikers"]);
  serves("tools", () => some([tool()]));
  serves("skills", () => some([skill("ferry-times")]));
  await show();
  const parts = () => [...box.querySelectorAll(".blk")].map((part) => [part.querySelector("h2")!.textContent, part.textContent!.includes(MORE), !!part.querySelector(".nothing")]);
  expect(parts()).toEqual([["What she can do", true, false], ["What she learned here", true, false], ["What she came with", true, false]]);
  // Where nothing of it came through, that is still not to say that there is none.
  await act(async () => root.unmount());
  client = newCache();
  inRooms(["a", "Hikers"]);
  for (const what of ["tools", "skills"] as const) serves(what, () => some([]));
  await show();
  expect(parts()).toEqual([["What she can do", true, false], ["What she learned here", true, false], ["What she came with", true, false]]);
  // A group of rooms that is missing may hold skills of hers as well.
  await act(async () => root.unmount());
  client = newCache();
  client.setQueryData(q.rooms.queryKey, { ...ok(page([{ ...rooms.flat, unit: "a" }], "id")), payload: { ...page([{ ...rooms.flat, unit: "a" }], "id"), complete: false } });
  can([{}]);
  knows({ a: [], written: [] });
  await show();
  expect(parts()).toEqual([["What she can do", false, false], ["What she learned here", true, false]]);
});

test("what she learns while the page is open comes to it by itself", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  inRooms(["a", "Hikers"]);
  knows({ a: [], written: [] });
  await show();
  expect(said(".knotted p")).toEqual([]);
  knows({ a: [skill("ferry-times")], written: [] });
  await act(async () => void vi.advanceTimersByTime(5 * 60_000));
  await vi.waitFor(() => onceDone(() => expect(said(".knotted p")).toEqual(["When ferry-times."])));
});

test("the thread is drawn anew in the very picture in which the page grows, so that it never leaves its knots", async () => {
  const told: (() => void)[] = [];
  vi.stubGlobal("ResizeObserver", class { constructor(tell: () => void) { told.push(tell); } observe() {} unobserve() {} disconnect() {} });
  let down = 0;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) { return { left: 0, top: this.matches(".cord") ? 0 : down, width: 100, height: 100 } as DOMRect; });
  await show();
  const way = () => box.querySelector(".cord path")!.getAttribute("d"), before = way();
  down = 40;
  told.forEach((tell) => tell());
  expect(way()).not.toBe(before);
});

const NEXT = '.hail a[href^="/threads/"]';
test("her next step is told once every group of rooms was read, with the way to its thread", async () => {
  await show();
  const next = box.querySelector<HTMLAnchorElement>(NEXT)!;
  expect(next.textContent).toMatch(/^Next: .*\d\d:\d\d Ask Theo/);
  expect(next.getAttribute("href")).toBe("/threads/thread-dinner");
  await act(async () => root.unmount());
  client = newCache();
  inRooms(["unit-sample", "Hikers"], ["b", "Flat"]);
  client.setQueryDefaults(["threads", "b", "all"], { enabled: false });
  await show();
  expect(box.querySelector(NEXT)).toBeNull();
});

test("why she cannot answer stands beside it and leads to Status, and while she is well nothing does", async () => {
  const part = (id: string, state: "ok" | "degraded" | "unavailable" | "unknown", reason: "not_asked" | null = null) => ({ id, state, reason, since: null, last_event_at: null, first_recorded_at: null });
  const why = async (...parts: ReturnType<typeof part>[]) => {
    health.of = ok(page(parts, "id"));
    client = newCache();
    await show();
    const told = [box.querySelector(".hail p")!.textContent, box.querySelector('.hail a[href="/status"]')?.textContent];
    await act(async () => root.unmount());
    return told;
  };
  expect(await why(part("model", "unavailable"), part("messages", "ok"))).toEqual(["Can't answer right now", "Her AI model is down."]);
  expect(await why(part("model", "degraded"), part("messages", "ok"))).toEqual(["Awake", "Her AI model is slow."]);
  // A part that has nothing to do with answering is told on Status alone.
  expect(await why(part("model", "ok"), part("files", "degraded"))).toEqual(["Awake", undefined]);
  expect(await why(part("model", "unknown"), part("messages", "unknown"))).toEqual(["State unknown", "Her AI model can't be checked."]);
  // Nobody has written since she started, and that is no news.
  expect(await why(part("model", "unknown", "not_asked"), part("messages", "ok"))).toEqual(["Takes messages", undefined]);
  // Somebody has, and it failed a moment ago.
  expect(await why(part("model", "unknown"), part("messages", "ok"))).toEqual(["State unknown", "Her AI model can't be checked."]);
  // While she is seen to answer she is awake, and what nobody could tell of a part is no longer said.
  stirred.set("spoke");
  expect(await why(part("model", "unknown"), part("messages", "ok"))).toEqual(["Awake", undefined]);
  stirred.set(null);
  // Where she gives no answer at all, what was read of her before is no reason.
  health.of = ok(page([part("model", "degraded")], "id"));
  client = newCache();
  await show();
  expect(box.querySelector('.hail a[href="/status"]')).not.toBeNull();
  await act(async () => { client.getQueryCache().find({ queryKey: q.health.queryKey })!.setState({ status: "error", error: new Unavailable() }); await new Promise((r) => setTimeout(r)); });
  expect([box.querySelector(".hail p")!.textContent, box.querySelector('.hail a[href="/status"]')]).toEqual(["Doesn't answer", null]);
});
