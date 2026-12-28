import { QueryClientProvider, useQuery, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { q } from "../api/queries";
import { routes } from "../api/sample/fetch";
import { ok, page, people } from "../api/sample/common";
import { Figure } from "../blocks/parts";
import { learn, setLanguage } from "../i18n";
import { clock } from "../time";
import { zone } from "../zone";
import { Clocks } from "./Clocks";
import { Frame } from "./Frame";
import { askAgain, present } from "./session";

const at = vi.hoisted(() => ({ ms: Date.parse("2026-10-25T08:00:00Z") }));
vi.mock("../now", () => ({ nowMs: () => at.ms, now: () => new Date(at.ms), pace: () => 1, useNow: () => at.ms }));

const home = zone.get(), served = routes.find(([, path]) => path.test("/v1/system/installations"))!, answer = served[2];
let box: HTMLElement, root: Root, client: QueryClient;
/** The device is in a place, and Nora names her zone when `tell` is called, or cannot. */
function away(device: string) {
  vi.stubEnv("TZ", device);
  zone.set(device);
  let resolve!: (answer: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  served[2] = () => promise;
  return (timezone: string | null) => act(async () => {
    resolve(new Response(JSON.stringify(timezone === null ? { outcome: "unavailable", when: "2026-10-25T08:00:00Z", payload: null } : ok(page([{ id: "installation", timezone, map_seconds: null }]))), { status: timezone === null ? 503 : 200, headers: { "Content-Type": "application/json" } }));
  });
}
/** Until her answer was read and what is drawn of it stands, however long this machine takes for that. */
async function read() {
  await vi.waitFor(async () => { await act(async () => {}); const came = client.getQueryState(q.installation.queryKey)!; expect(came.dataUpdatedAt > 0 || came.fetchFailureCount > 0).toBe(true); });
  // What reads it is told a turn later.
  await act(async () => { await new Promise((go) => setTimeout(go)); });
}
const draw = (what: ReactNode, holds = newCache()) => act(async () => { client = holds; (root = createRoot(box)).render(<QueryClientProvider client={client}>{what}</QueryClientProvider>); });
const line = () => box.querySelector(".clocks")?.textContent ?? null;

beforeAll(async () => { await learn("zh-Hant-HK"); await learn("zh-Hans"); });
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  localStorage.clear();
  setLanguage("en");
  askAgain();
  present({ person: people.you, operator: true });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  served[2] = answer;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  zone.set(home);
});

test("where the device's clock shows another time the page says once whose times these are, in the reader's language, and nothing before Nora said so", async () => {
  const tell = away("America/New_York");
  await draw(<Clocks />);
  expect([line(), zone.get()]).toEqual([null, "America/New_York"]);
  await tell("Asia/Hong_Kong");
  await read();
  expect([line(), zone.get()]).toEqual(["Shown in Hong Kong Standard Time", "Asia/Hong_Kong"]);
  const said = async (l: "zh-Hant-HK" | "zh-Hans") => { await act(async () => root.unmount()); setLanguage(l); await draw(<Clocks />); return line(); };
  expect([await said("zh-Hant-HK"), await said("zh-Hans")]).toEqual(["以香港標準時間顯示", "按香港标准时间显示"]);
});

test("a device whose clock shows the same time is told nothing, though its zone has another name", async () => {
  const tell = away("Asia/Singapore");
  await draw(<Clocks />);
  await tell("Asia/Hong_Kong");
  await read();
  expect([line(), zone.get()]).toEqual([null, "Asia/Hong_Kong"]);
});

test("a read that holds no answer, only yes or no, is passed over, and those after it are told anew", async () => {
  const tell = away("Europe/London"), had = newCache(), held = { payload: { items: [] } };
  had.setQueryData(["file-bytes", "a"], true);
  had.setQueryData(["after"], held);
  await draw(<Clocks />, had);
  await tell("Asia/Hong_Kong");
  await read();
  expect([line(), had.getQueryData(["file-bytes", "a"])]).toEqual(["Shown in Hong Kong Standard Time", true]);
  expect(had.getQueryData(["after"])).not.toBe(held);
});

test.each([["cannot say", null], ["names a zone that this browser does not know", "Nowhere/Known"]])("when Nora %s the device's own clock is shown, and nothing is claimed", async (_, named) => {
  const tell = away("America/New_York");
  await draw(<Clocks />);
  await tell(named);
  await read();
  expect([line(), zone.get(), localStorage.getItem("nora.zone")]).toEqual([null, "America/New_York", null]);
});

test.each(["Asia/Hong_Kong", "Europe/London", "America/New_York", "Pacific/Kiritimati"])("on a device in %s a thread and the countdown of a document tell one time for one dinner, also when Nora answers late", async (device) => {
  vi.stubGlobal("matchMedia", (media: string) => ({ media, matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  // Like any page it draws what it read, and that stays the same.
  const Dinner = () => useQuery(q.rooms).data && <><p id="thread">{clock("2026-10-25T11:30:00Z")}</p><Figure props={{ label: "Until dinner", date: "2026-10-25", time: "11:30" }} /></>;
  const tell = away(device);
  const top = createRootRoute({ staticData: { called: "Nora" } }), frame = createRoute({ getParentRoute: () => top, id: "frame", staticData: { called: "Nora" }, component: Frame });
  const router = createRouter({ routeTree: top.addChildren([frame.addChildren([createRoute({ getParentRoute: () => frame, path: "/", staticData: { called: "Nora" }, component: Dinner })])]), history: createMemoryHistory() });
  await act(async () => { await router.load(); });
  await draw(<RouterProvider router={router as never} />);
  await vi.waitFor(() => expect(box.querySelector("#thread")).toBeTruthy());
  const page = box.querySelector("#thread");
  await tell("Europe/London");
  await vi.waitFor(() => expect(box.querySelector("#thread")?.textContent).toBe("11:30"));
  expect(box.querySelector(".bk-figure")!.textContent).toMatch(/3 h.*30.*11:30/);
  // Corrected where it stands, never drawn a second time.
  expect(box.querySelector("#thread")).toBe(page);
});

test("a countdown that nothing else draws again follows the zone by itself", async () => {
  away("Asia/Hong_Kong");
  await draw(<Figure props={{ label: "Until dinner", date: "2026-10-25", time: "19:30" }} />);
  const left = () => box.querySelector(".bk-figure b")!.textContent!.match(/^\d+ h \d+ min/)?.[0];
  const before = left();
  await act(async () => zone.set("Europe/London"));
  expect([before, left()]).toEqual(["3 h 30 min", "11 h 30 min"]);
});
