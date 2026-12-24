import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { people } from "../api/sample/common";
import { routes } from "../api/sample/fetch";
import { mediaItem } from "../api/sample/photos";
import { announce, sampleState } from "../api/sample/state";
import { t } from "../i18n";
import { askAgain, facesAsked, present } from "../shell/session";
import { useLiveChanges } from "../shell/live";
import { Control } from "../you/Control";
import { choosingOf, type Choosing } from "./data";
import { shownMarks, type Mark } from "./marks";
import PicturesPage from "./PicturesPage";
import { Strip } from "./Strip";

let box: HTMLElement, root: Root | undefined, client: QueryClient, router: ReturnType<typeof createRouter>, own = 0;
const MAYBE = "photo-7-0", YOURS = "photo-3-1", GONE = { outcome: "unavailable", when: "w", payload: null };
const read = async () => { for (let quiet = 0; quiet < 4;) { await act(async () => { await new Promise((r) => setTimeout(r)); }); quiet = client.isFetching() ? 0 : quiet + 1; } };
async function open(address: string) {
  const Live = () => (useLiveChanges(), null);
  const top = createRootRoute({ staticData: { called: "Nora" } });
  const wall = createRoute({ getParentRoute: () => top, path: "/pictures", staticData: { called: "Nora" }, validateSearch: choosingOf, component: function Wall() { return <><Live /><PicturesPage search={wall.useSearch() as Choosing} /></>; } });
  const you = createRoute({ getParentRoute: () => top, path: "/you", staticData: { called: "Nora" }, component: () => <><Live /><Control /></> });
  const own = createRoute({ getParentRoute: () => top, path: "/own", staticData: { called: "Nora" }, component: () => <Strip person={people.you.id} /> });
  router = createRouter({ routeTree: top.addChildren([wall, you, own]), history: createMemoryHistory({ initialEntries: [address] }) }) as never;
  client = newCache();
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
  await read();
}
/** Nora's own answer to a path for the rest of the test, before that of the sample; null leaves it to the sample. */
const answers = (method: string, path: RegExp, give: (request: Request) => Promise<object | null> | object | null) => {
  own++;
  const old = routes.find(([m, p]) => m === method && p.source === path.source)![2];
  routes.unshift([method, path, async (m, r, url) => { const said = await give(r.clone()); return said ? new Response(JSON.stringify(said), { status: (said as { outcome?: string }).outcome === "unavailable" ? 503 : 200 }) : old(m, r, url); }]);
};
const INTAKE = /^\/v1\/intake\/operations$/, MARKS = /^\/v1\/files\/media\/([^/]+)\/marks$/, ONE = /^\/v1\/files\/media\/([^/]+)$/, LIST = /^\/v1\/files\/media$/, SELF = /^\/v1\/management\/identities$/;
const all = (what: string) => [...box.querySelectorAll<HTMLElement>(what)];
const press = async (name: string, within = "") => { await act(async () => all(`${within} button`).find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!.click()); await read(); };
const said = () => box.querySelector(".offace")?.textContent ?? null;
const faces = () => all(".face").map((f) => [f.getAttribute("aria-label"), f.dataset.state]);
const chips = () => all(".known .chip").map((c) => c.textContent);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const Watch = class { observe() {} unobserve() {} disconnect() {} };
  vi.stubGlobal("ResizeObserver", Watch);
  vi.stubGlobal("IntersectionObserver", Watch);
  vi.stubGlobal("scrollTo", () => {});
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close() {} });
  sampleState.recognition = { state: "on", since: null };
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  routes.splice(0, own);
  own = 0;
  sampleState.faces.clear();
  sampleState.unlearned.clear();
  sampleState.recognition = { state: "unanswered", since: null };
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("a face carries a name only where the picture does, and a maybe is for nobody but its own person", () => {
  const box = { x: 0, y: 0, width: 0.1, height: 0.1 }, mark = (id: string, state: string, person: object | null, at: object | null = box) => ({ id, state, person, box: at, at_second: null }) as Mark;
  const { you, theo, mei } = people;
  const shown = shownMarks([mark("a", "recognised", theo), mark("b", "recognised", mei), mark("c", "maybe_you", mei), mark("d", "maybe_you", you), mark("e", "confirmed", theo), mark("f", "recognised", mei, null), mark("g", "later", theo), mark("h", "unnamed", null)], [theo], you.id);
  expect(shown.map((m) => [m.id, m.state, m.person?.id ?? null])).toEqual([["a", "recognised", theo.id], ["b", "unnamed", null], ["c", "unnamed", null], ["d", "maybe_you", you.id], ["e", "unnamed", null], ["g", "later", theo.id], ["h", "unnamed", null]]);
});

test("the faces of an opened picture stand at their places, and one that is picked is told of without a trace in the address", async () => {
  await open("/pictures?open=photo-5-0");
  expect(faces()).toEqual([["Theo", "recognised"], ["A face without a name", "unnamed"]]);
  expect(all(".face").every((f) => parseFloat(f.style.width) > 0)).toBe(true);
  expect(said()).toBeNull();
  await press("Theo", "figure");
  expect(said()).toBe("Nora recognises Theo here.");
  await press("A face without a name");
  expect([said()!.includes("This face has no name here."), all(".saysof button").map((b) => b.textContent), router.history.location.href]).toEqual([true, ["That's me"], "/pictures?open=photo-5-0"]);
});

test("that's me: named only once Nora says so, and then as their own word", async () => {
  let sent = 0;
  answers("POST", INTAKE, () => (sent++ ? null : GONE));
  await open(`/pictures?open=${MAYBE}`);
  expect([said()!.startsWith("This may be you. Only you are told so."), chips()]).toEqual([true, []]);
  await press("That's me");
  expect([faces(), said()!.includes(t("face.saidYes")), said()!.includes("Nora did not answer")]).toEqual([[["Maybe you", "maybe_you"]], false, true]);
  // Nothing is said again by itself.
  await act(async () => new Promise((r) => setTimeout(r, 50)));
  expect(sent).toBe(1);
  await press("That's me");
  expect([sent, faces(), said()!.startsWith("You said that this is you."), chips()]).toEqual([2, [["You", "confirmed"]], true, ["You"]]);
});

test("not me: the name is gone everywhere on the page, also where nothing can be read right after", async () => {
  await open("/pictures");
  const tile = () => all(".shot a").find((a) => a.getAttribute("href")!.includes(YOURS))!.getAttribute("aria-label")!.split(", with ")[1];
  expect(tile()).toContain("you");
  await act(async () => void (await router.navigate({ to: "/pictures", search: { open: YOURS } } as never)));
  await read();
  expect([chips(), said()!.startsWith("Nora recognises you here.")]).toEqual([["You", "Theo"], true]);
  answers("GET", ONE, () => GONE);
  answers("GET", MARKS, () => GONE);
  answers("GET", LIST, () => GONE);
  await press("Not me");
  expect([chips(), faces().map(([n]) => n), said()!.includes(t("face.saidNo")), tile()!.includes("you")]).toEqual([["Theo"], ["A face without a name", "Theo"], true, false]);
});

test("a not me that did not reach her leaves the name where it is", async () => {
  answers("POST", INTAKE, () => GONE);
  await open(`/pictures?open=${YOURS}`);
  await press("Not me");
  expect([chips(), said()!.includes(t("face.saidNo")), said()!.includes("Nora did not answer")]).toEqual([["You", "Theo"], false, true]);
});

test("whoever has not said yes is told why it is refused, and led to where they can", async () => {
  sampleState.recognition = { state: "unanswered", since: null };
  await open(`/pictures?open=${MAYBE}`);
  expect([faces(), said()]).toEqual([[["A face without a name", "unnamed"]], null]);
  await press("A face without a name");
  await press("That's me");
  expect([faces(), said()!.includes(t("face.needsYes")), box.querySelector(".offace a")?.getAttribute("href")]).toEqual([[["A face without a name", "unnamed"]], true, "/you?view=control"]);
  const asked = () => facesAsked.of(facesAsked.stay(people.you.id));
  expect(asked()).toBe(false);
  await act(async () => box.querySelector<HTMLElement>(".offace a")!.click());
  expect(asked()).toBe(true);
});

test("what they say after something else is a new word, never an earlier try that got no answer", async () => {
  const ids: [string, string][] = [];
  answers("POST", INTAKE, async (r) => { const { id, kind } = (await r.json()) as { id: string; kind: string }; ids.push([kind, id]); return ids.length === 1 ? GONE : null; });
  await open(`/pictures?open=${MAYBE}`);
  await press("That's me");
  await press("Not me");
  await press("A face without a name");
  await press("That's me");
  expect(ids.map(([kind]) => kind)).toEqual(["name_own_face", "refuse_name", "name_own_face"]);
  expect(new Set(ids.map(([, id]) => id)).size).toBe(3);
  expect(faces()).toEqual([["You", "confirmed"]]);
});

test("that she could not look is said in one quiet line, never that nobody is there; where nobody is recognised there is none", async () => {
  answers("GET", MARKS, () => ({ outcome: "ok", when: "w", payload: { items: [], order: "face", complete: false, next_cursor: null } }));
  await open("/pictures?open=photo-5-0");
  const known = () => box.querySelector(".known")!.textContent!;
  expect([known().split(t("face.notAll")).length - 1, chips(), all(".known .note").length]).toEqual([1, ["Theo"], 0]);
  await act(async () => root!.unmount());
  answers("GET", SELF, () => ({ outcome: "ok", when: "w", payload: { items: [{ id: people.you.id, name: "Ines", self: true, recognition: { state: "not_started", since: null } }] } }));
  await open("/pictures?open=photo-5-0");
  expect([known().includes(t("face.notAll")), chips(), all(".face").length]).toEqual([false, ["Theo"], 0]);
});

test("another picture is another face: what was picked and said of one is not carried on", async () => {
  // Both were read before, so neither has to come first.
  await open(`/pictures?open=photo-7-1`);
  await press("Newer picture");
  await press("That's me");
  await press("Older picture");
  expect([router.history.location.href, said()]).toEqual(["/pictures?open=photo-7-1", null]);
});

test("a picture is taken away from what was learned only after a second word, and the last one turns recognition off", async () => {
  await open("/you");
  const rows = () => all(".learned .row1 b").length;
  expect(rows()).toBe(2);
  await press("Remove", ".learned");
  expect([rows(), box.querySelector(".learned")!.textContent!.includes(t("faces.removeNote"))]).toEqual([2, true]);
  await press("Remove it");
  expect(rows()).toBe(1);
  await press("Remove", ".learned");
  await press("Remove it");
  expect([rows(), box.textContent!.includes(t("faces.wasLast")), box.textContent!.includes("Nora does not name you in pictures")]).toEqual([0, true, true]);
});

test("one that Nora did not take away stays, and a no shows no reference at all", async () => {
  answers("POST", INTAKE, () => GONE);
  await open("/you");
  await press("Remove", ".learned");
  await press("Remove it");
  expect([all(".learned .row1 b").length, box.querySelector(".learned .danger")?.textContent]).toEqual([2, "Nora did not answer. Try again."]);
  sampleState.recognition = { state: "off", since: null };
  await act(async () => announce("you"));
  await read();
  expect(box.querySelector(".learned")).toBeNull();
});

/** Gives the marks of a picture as the sample has them, changed for the rest of the test. */
const marked = async (change: (items: Mark[]) => Mark[]) => {
  answers("GET", MARKS, async () => { const { markList } = await import("../api/sample/photos"); const was = markList("photo-3-1"); return { ...was, payload: { ...was.payload!, items: change(was.payload!.items) } }; });
  await act(async () => void client.invalidateQueries({ queryKey: ["pictures", "marks"] }));
  await read();
};
const heard = () => box.querySelector(".known > p.sr")!.textContent;
const arrow = async (key: string) => { await act(async () => void document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }))); await read(); };
const focused = (name: string, within = "") => act(async () => all(`${within} button`).find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!.focus());

test("where the picked face is gone nothing takes its place, until one is picked again", async () => {
  await open(`/pictures?open=${YOURS}`);
  await press("Theo", "figure");
  expect([said(), heard()]).toEqual(["Nora recognises Theo here.", "Nora recognises Theo here."]);
  await marked((items) => items.filter((m) => m.person?.name !== "Theo"));
  expect([said(), all(".saysof button").length, heard()]).toEqual([t("face.lost"), 0, t("face.lost")]);
  await press("You", "figure");
  expect([said()!.startsWith("Nora recognises you here."), all(".saysof button").map((b) => b.textContent)]).toEqual([true, ["Not me"]]);
});

test("an answer about one face is not shown beside another, and stands again at its own", async () => {
  sampleState.recognition = { state: "unanswered", since: null };
  await open("/pictures?open=photo-5-0");
  await press("A face without a name");
  await press("That's me");
  const refused = () => [said()!.includes(t("face.needsYes")), !!box.querySelector(".offace a")];
  expect(refused()).toEqual([true, true]);
  await press("Theo", "figure");
  expect(refused()).toEqual([false, false]);
  await press("A face without a name");
  expect(refused()).toEqual([true, true]);
});

test("the arrows go on from a face, from what was said of it and from picture to picture", async () => {
  await open(`/pictures?open=${YOURS}`);
  const on = () => router.history.location.href.split("=")[1], inside = () => !!document.activeElement!.closest("dialog.look");
  await focused("You", "figure");
  await arrow("ArrowRight");
  const next = on();
  expect([next === YOURS, inside()]).toEqual([false, true]);
  await arrow("ArrowLeft");
  expect([on(), inside()]).toEqual([YOURS, true]);
  await focused("Not me");
  await press("Not me");
  expect([document.activeElement!.className, said()!.includes(t("face.saidNo"))]).toEqual(["offace", true]);
  await arrow("ArrowRight");
  expect([on(), inside()]).toEqual([next, true]);
  await arrow("ArrowLeft");
  expect([on(), inside()]).toEqual([YOURS, true]);
});

test("nothing is said of faces where she never looks for them, and where she could not look it is", async () => {
  let sought = false;
  answers("GET", MARKS, () => ({ outcome: "ok", when: "w", payload: { items: [], order: "face", next_cursor: null, complete: false } }));
  answers("GET", ONE, async (r) => { const id = new URL(r.url).pathname.split("/").at(-1)!, one = mediaItem(id); return { ...one, payload: { ...one.payload!, people: [], faces_sought: sought } }; });
  await open(`/pictures?open=${YOURS}`);
  expect(box.querySelector(".known")!.textContent).not.toContain(t("face.notAll"));
  await act(async () => root!.unmount());
  sought = true;
  await open(`/pictures?open=${YOURS}`);
  expect(box.querySelector(".known")!.textContent).toContain(t("face.notAll"));
});

test("after a no nothing is said of faces, unless one was found; a not me that cannot be taken back says so before", async () => {
  sampleState.recognition = { state: "off", since: null };
  await open("/pictures?open=photo-5-0");
  const quiet = () => ![t("face.notAll"), t("face.looking")].some((line) => box.querySelector(".known")!.textContent!.includes(line));
  answers("GET", MARKS, () => ({ outcome: "ok", when: "w", payload: { items: [], order: "face", complete: false, next_cursor: null } }));
  await act(async () => void client.invalidateQueries({ queryKey: ["pictures", "marks"] }));
  await read();
  expect(quiet()).toBe(true);
  // One that failed was a look all the same.
  answers("GET", MARKS, () => GONE);
  await act(async () => void client.invalidateQueries({ queryKey: ["pictures", "marks"] }));
  await read();
  expect(quiet()).toBe(false);
  await act(async () => root!.unmount());
  sampleState.recognition = { state: "on", since: null };
  await open(`/pictures?open=${YOURS}`);
  expect([said()!.includes("Not me"), said()!.includes(t("face.notMeNote")), quiet()]).toEqual([true, true, false]);
  await marked((items) => items);
  expect([said()!.includes("Not me"), said()!.includes(t("face.notMeNote"))]).toEqual([true, false]);
});

test("under one's own pictures one that was refused goes, also where nothing can be read right after", async () => {
  await open(`/pictures?person=${people.you.id}&open=${YOURS}`);
  const hangs = () => all(".shot a").some((a) => a.getAttribute("href")!.includes(YOURS));
  expect(hangs()).toBe(true);
  for (const path of [ONE, MARKS, LIST]) answers("GET", path, () => GONE);
  await press("Not me");
  expect([hangs(), said()!.includes(t("face.saidNo"))]).toEqual([false, true]);
});

test("the strip on one's own page lets go of a refused picture too, also where nothing can be read right after", async () => {
  await open("/own");
  const hangs = () => all(".strip a").some((a) => a.getAttribute("href")!.includes(YOURS));
  expect(hangs()).toBe(true);
  await act(async () => void (await router.navigate({ to: "/pictures", search: { open: YOURS } } as never)));
  await read();
  for (const path of [ONE, MARKS, LIST]) answers("GET", path, () => GONE);
  await press("Not me");
  await act(async () => void (await router.navigate({ to: "/own" } as never)));
  await read();
  expect([all(".strip a").length > 0, hangs()]).toEqual([true, false]);
});
