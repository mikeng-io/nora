import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { listen } from "../api/changes";
import { api } from "../api/client";
import { ok, page, people } from "../api/sample/common";
import MusicPage from "../music/MusicPage";
import { here } from "../music/speaker";
import { askAgain, present } from "../shell/session";
import { useAsks, useUnits } from "./data";
import { group, pick } from "./group";
import { ThreadPage } from "./ThreadPage";
import { ThreadsPage } from "./ThreadsPage";

vi.mock("../music/Dance", () => ({ Dance: () => null }));

const HIKERS = { id: "r1", platform: "signal", unit: "unit-sample", unit_name: "Hikers", unit_primary: true, name: "Sunday hikers" }, FLAT = { id: "r2", platform: "signal", unit: "unit-flat", unit_name: "The flat", unit_primary: false, name: "Flat 12" };
let box: HTMLElement, root: Root, client: QueryClient, stop: () => void;
let rooms: (typeof HIKERS)[], late: Promise<void> | null, stream: { onmessage: (e: { data: string }) => void };

/** The page over the sample, with rooms of its own, and Nora's notices. */
async function show(what: () => ReactNode) {
  const get = api.GET.bind(api) as (...asked: unknown[]) => unknown;
  vi.spyOn(api, "GET").mockImplementation(((path: string, ...asked: unknown[]) => path === "/v1/management/rooms"
    ? Promise.resolve(late).then(() => ({ data: ok(page(rooms, "name")), response: new Response() }))
    : get(path, ...asked)) as never);
  const top = createRootRoute({ staticData: { called: "Nora" } }), at = createRoute({ getParentRoute: () => top, path: "/", staticData: { called: "Nora" }, component: what });
  const router = createRouter({ routeTree: top.addChildren([at]), history: createMemoryHistory() });
  client = newCache();
  await act(async () => { await router.load(); (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>); });
  stop = listen(client);
}
const sees = (what: () => void) => vi.waitFor(() => act(async () => what()), { timeout: 8_000 });
/** A file is lost, and the rooms are not answered until what this gives is called. */
async function lose() {
  let answer = () => {};
  late = new Promise((go) => { answer = go; });
  await act(async () => { stream.onmessage({ data: '{"contract":"files","collection":"documents","kind":"access_changed"}' }); await new Promise((drawn) => setTimeout(drawn, 50)); });
  expect(client.getQueryData(["rooms"])).toBeUndefined();
  return () => act(async () => { answer(); await new Promise((drawn) => setTimeout(drawn, 50)); });
}
/** The groups by their names, as the menu and You say them. */
const Named = () => <p id="named">{useUnits().units.map((u) => u.name).join(" ")}</p>;
const tabs = () => [...box.querySelectorAll("nav.groups a")].map((a) => a.textContent);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  for (const seen of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(seen, class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("EventSource", class { static CLOSED = 2; onmessage = (_: { data: string }) => {}; constructor() { stream = this; } close() {} });
  askAgain();
  present({ person: people.you, operator: false });
  rooms = [HIKERS, FLAT];
  late = null;
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  stop();
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("on Threads the rows and the keyboard stay while the rooms are read again, no group is named meanwhile, and one that is lost goes with the answer", async () => {
  await show(() => <><ThreadsPage /><Named /></>);
  const named = () => box.querySelector("#named")!.textContent!.trim();
  await sees(() => expect([box.querySelectorAll(".threads .open").length > 1, tabs()]).toEqual([true, ["Hikers", "The flat"]]));
  const row = box.querySelectorAll<HTMLElement>(".threads .open")[1]!;
  row.focus();
  rooms = [HIKERS];
  expect(named()).toBe("Hikers The flat");
  const answer = await lose();
  expect([document.activeElement, tabs(), named(), box.querySelectorAll(".tacked").length]).toEqual([row, [], "", 0]);
  expect(box.textContent).not.toContain("unit-");
  await answer();
  await sees(() => expect(client.getQueryData(["rooms"])).toBeDefined());
  expect([document.activeElement, tabs(), named()]).toEqual([row, [], "Hikers"]);
});

test("on Music a half-typed search stays while the rooms are read again, and goes with its group only when that one is gone", async () => {
  await show(() => <MusicPage unit="unit-flat" />);
  const field = () => box.querySelector<HTMLInputElement>(".mus input");
  await sees(() => expect(field()).not.toBeNull());
  const typed = field()!;
  typed.focus();
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(typed, "paper bo"); typed.dispatchEvent(new Event("input", { bubbles: true })); });
  const stays = () => { expect([document.activeElement, field(), field()?.value]).toEqual([typed, typed, "paper bo"]); };
  let answer = await lose();
  stays();
  expect([tabs(), /Flat 12|The flat|unit-/.test(box.textContent!)]).toEqual([[], false]);
  await answer();
  await sees(() => expect(tabs()).toEqual(["Hikers", "The flat"]));
  stays();
  rooms = [HIKERS];
  answer = await lose();
  stays();
  await answer();
  await sees(() => expect(field()?.value).toBe(""));
  expect(typed.isConnected).toBe(false);
});

test("music that plays here opens its own group, and leaves the one that was chosen to Threads and the menu", async () => {
  group.set("unit-flat");
  here.set("unit-sample");
  await show(() => <MusicPage />);
  await sees(() => expect(box.querySelector(".groups [aria-current]")?.textContent).toBe("Hikers"));
  expect(group.get()).toBe("unit-flat");
  await act(async () => here.set(null));
});

test("the group chosen on one page is the one every other shows for as long as this person is here", async () => {
  const chosen = () => box.querySelector(".groups [aria-current]")?.textContent;
  await show(() => <ThreadsPage unit="unit-flat" />);
  await sees(() => expect(chosen()).toBe("The flat"));
  stop();
  await act(async () => root.unmount());
  await show(() => <MusicPage />);
  await sees(() => expect(chosen()).toBe("The flat"));
  const units = [{ id: "unit-sample", name: "" }, { id: "unit-flat", name: "" }];
  expect([pick(units, null, group.get())?.id, pick(units, "unit-sample", group.get())?.id, pick(units, "gone", "gone")?.id, pick([], null, null)]).toEqual(["unit-flat", "unit-sample", "unit-sample", undefined]);
  await act(async () => present({ person: people.theo, operator: false }));
  expect(group.get()).toBeNull();
});

test("Nora is asked about what is of the primary group alone, and nothing is said against it while the rooms do not tell", async () => {
  const Asks = () => { const asks = useAsks(); return <p id="asks">{[{ unit: "unit-sample" }, { unit: "unit-flat" }, { unit: null, room: { id: "r2" } }, { unit: null, room: { id: "gone" } }, { unit: "unknown" }].map((of) => (asks(of) ? "yes" : "no")).join(" ")}</p>; };
  let answer = () => {};
  late = new Promise((go) => { answer = go; });
  await show(() => <Asks />);
  const said = () => box.querySelector("#asks")!.textContent;
  expect(said()).toBe("yes yes yes yes yes");
  answer();
  await sees(() => expect(said()).toBe("yes no no yes yes"));
});

test("a thread offers to ask Nora about it only where it is of the primary group", async () => {
  const offers = () => [...box.querySelectorAll("button")].some((b) => b.textContent === "Ask Nora about this");
  await show(() => <ThreadPage id="thread-passport" />);
  await sees(() => expect([!!box.querySelector("h1"), offers()]).toEqual([true, true]));
  await act(async () => { client.setQueryData(["rooms"], ok(page([{ ...HIKERS, unit_primary: false }, FLAT], "name"))); });
  await sees(() => expect([!!box.querySelector("h1"), offers()]).toEqual([true, false]));
});
