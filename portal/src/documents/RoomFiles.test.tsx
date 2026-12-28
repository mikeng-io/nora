import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { listen } from "../api/changes";
import { AT_ONCE } from "../api/client";
import { demo } from "../api/demo";
import { ago, nothing, ok, page, people, rooms } from "../api/sample/common";
import * as sample from "../api/sample/files";
import * as merged from "../api/sample/merged";
import { t } from "../i18n";
import { askAgain, present } from "../shell/session";
import DocumentsPage from "./DocumentsPage";
import FilePage from "./FilePage";
import { RoomFiles } from "./RoomFiles";

const HIKERS = rooms.hikers.id, LIST = `/documents?tab=files&room=${HIKERS}`;
let box: HTMLElement, root: Root, client: QueryClient, stream: { onmessage: (e: { data: string }) => void }, stop = () => {};
/** The pages at their addresses, and one that shows only the newest few as a room's own page does. */
async function open(address: string) {
  const top = createRootRoute({ staticData: { called: "lost.title" }, component: Outlet }), at = { getParentRoute: () => top, staticData: { called: "files.tab" as const } };
  const list = createRoute({ ...at, path: "/documents", component: () => { const { tab, room } = list.useSearch() as { tab?: "files"; room?: string }; return <DocumentsPage tab={tab ?? "documents"} room={room} />; } });
  const few = createRoute({ ...at, path: "/few", component: () => <RoomFiles unit={rooms.hikers.unit} room={HIKERS} few={5} /> });
  const sent = createRoute({ ...at, path: "/files/$id", validateSearch: () => ({ tab: undefined, room: undefined, sort: undefined, page: undefined }), component: () => <FilePage id={(sent.useParams() as { id: string }).id} /> });
  const router = createRouter({ routeTree: top.addChildren([list, few, sent]), history: createMemoryHistory({ initialEntries: [address] }) });
  client = newCache();
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  return router;
}
/** Looks only once the page has settled: what throws inside of `act` takes the redraw that waits there with it. */
const shows = (what: () => void) => vi.waitFor(async () => { await act(async () => {}); what(); }, { timeout: 4_000 });
const names = () => [...box.querySelectorAll(".filename")].map((b) => b.textContent!);
const notes = () => [...box.querySelectorAll(".note.bad span")].map((n) => n.textContent);
const further = () => box.querySelector<HTMLButtonElement>(".further");
const press = () => act(async () => further()!.click());
const lose = () => act(async () => stream.onmessage({ data: '{"contract":"files","collection":"attachments","kind":"access_changed"}' }));
type Item = NonNullable<ReturnType<typeof sample.attachmentItem>["payload"]>;
const file = (id: string, hours: number, more: Partial<Item> = {}): Item => ({ id, name: `${id}.pdf`, sent_at: ago(hours), sent_by: people.mei, source: { kind: "room", room: { id: HIKERS, name: "Sunday hikers" } }, blob: { key: id, hash: "0".repeat(64), media_type: "application/pdf", size: 1_000 }, ...more });
const listed = (items: Item[], next_cursor: string | null = null, complete = true) => ok({ ...page(items), complete, next_cursor });
const unread = () => ({ ...nothing(), outcome: "unavailable" }) as never;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("EventSource", class { static CLOSED = 2; onmessage = () => {}; constructor() { stream = this as never; } close() {} });
  vi.stubGlobal("fetch", async () => new Response(null, { status: 206 }));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  stop();
  stop = () => {};
  await act(async () => { root.unmount(); demo.answers.set("now"); });
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("what people sent in a room stands with what Nora made for it, newest first, and an empty page is not the end", async () => {
  const asked = vi.spyOn(sample, "attachmentList");
  await open(LIST);
  await shows(() => expect(names().slice(0, 4)).toEqual(["ridge-walk-kit-list.pdf", "peak-trail.pdf", "birdsong-at-the-reservoir.wav", "the-view-from-the-ridge.png"]));
  expect(asked.mock.results.map((r) => r.value.payload.items.length)).toContain(0);
  const before = names().length;
  expect([...box.querySelectorAll("thead th[scope=col]")].map((th) => th.textContent)).toEqual(["Name", "Kind", "Size", "From", "Day"]);
  const rowCells = (i: number) => [...box.querySelectorAll("tbody tr")[i]!.querySelectorAll("td")].map((td) => td.textContent);
  expect([rowCells(0)[0], rowCells(0)[2], rowCells(1)[0], rowCells(1)[2]]).toEqual(["PDF", "sent by Mei", "PDF", "made by Nora"]);
  await press();
  await shows(() => expect([names().at(-1), further()]).toEqual(["sunday-walk-1.gpx", null]));
  expect([new Set(names()).size, names().length > before]).toEqual([names().length, true]);
  // The button is gone, so the keyboard stands on the first of those that came.
  expect(document.activeElement).toBe(box.querySelectorAll("tbody a")[before]);
});

test("a list that goes on without end is asked for a few pages at a time, and is not called empty", async () => {
  let n = 0;
  const asked = vi.spyOn(sample, "attachmentList").mockImplementation(() => listed([], String(++n)));
  vi.spyOn(sample, "files").mockReturnValue(ok(page([])));
  await open(LIST);
  await shows(() => expect(box.textContent).toContain(t("files.soFar")));
  expect([asked.mock.calls.length, box.textContent!.includes(t("room.noFiles"))]).toEqual([AT_ONCE, false]);
  await press();
  await shows(() => expect(asked).toHaveBeenCalledTimes(2 * AT_ONCE));
  expect(asked.mock.calls.at(-1)![0].cursor).toBe(String(2 * AT_ONCE - 1));
});

test("where no sent file was found yet, what Nora made stands, it is said that others may come between, and none of it goes when they do", async () => {
  const hers = ["peak-trail.pdf", "the-view-from-the-ridge.png", "two-notes.wav"];
  vi.spyOn(sample, "attachmentList").mockImplementation(({ cursor }) => (Number(cursor ?? 0) < AT_ONCE ? listed([], String(Number(cursor ?? 0) + 1)) : listed(Array.from({ length: 10 }, (_, i) => file(`late-${i}`, 22 + i / 100)), "on")));
  await open(LIST);
  await shows(() => expect([names(), box.textContent!.includes(t("files.between"))]).toEqual([hers, true]));
  await press();
  await shows(() => expect(names().length).toBe(13));
  expect([names()[0], names()[1], names().slice(-2), document.activeElement?.textContent]).toEqual([hers[0], "late-0.pdf", hers.slice(1), expect.stringContaining("late-0.pdf")]);
});

test("whoever may see a room but not its files is told so, and an empty room says that pictures are not listed", async () => {
  vi.spyOn(sample, "files").mockReturnValue(ok(page([])));
  const sent = vi.spyOn(sample, "attachmentList").mockReturnValue(nothing());
  await open("/few");
  await shows(() => expect(box.textContent).toBe(t("room.filesHidden")));
  await act(async () => root.unmount());
  sent.mockReturnValue(listed([]));
  await open("/few");
  await shows(() => expect(box.textContent).toBe(`${t("room.noFiles")} ${t("files.noPictures")}`));
});

test("a sent file whose bytes are kept back is not said to be gone while it is still listed", async () => {
  vi.stubGlobal("fetch", async () => new Response(null, { status: 404 }));
  await open("/files/came-0");
  await shows(() => expect([box.querySelector(".nothing")?.textContent, box.querySelector("a[download]")]).toEqual([t("file.notGiven"), null]));
  await act(async () => root.unmount());
  // It was taken back after the page had read it.
  const item = vi.spyOn(sample, "attachmentItem").mockReturnValueOnce(ok(file("came-0", 5))).mockReturnValue(nothing());
  await open("/files/came-0");
  await shows(() => expect([box.querySelector(".nothing")?.textContent, box.querySelector("h1")?.textContent]).toEqual([t("file.notThere"), t("file.notThere")]));
  expect(item).toHaveBeenCalledTimes(2);
});

test("a list with something missing says so, never that there is more or nothing", async () => {
  vi.spyOn(sample, "attachmentList").mockReturnValue(listed([], null, false));
  vi.spyOn(sample, "files").mockReturnValue(ok(page([])));
  await open(LIST);
  await shows(() => expect(box.textContent).toContain(t("files.partly")));
  expect([further(), box.textContent!.includes(t("room.noFiles")), box.textContent!.includes(t("read.partly"))]).toEqual([null, false, false]);
});

test("while older ones are still to come, what Nora made before those waits for its place", async () => {
  vi.spyOn(sample, "attachmentList").mockImplementation(({ cursor }) => (cursor ? listed([file("old", 500)]) : listed(Array.from({ length: 20 }, (_, i) => file(`new-${i}`, 1 + i / 100)), "next")));
  await open(LIST);
  await shows(() => expect(names().length).toBe(20));
  expect(names()).not.toContain("peak-trail.pdf");
  await press();
  await shows(() => expect(names().slice(20)).toEqual(["peak-trail.pdf", "the-view-from-the-ridge.png", "two-notes.wav", "old.pdf"]));
});

test("what one of the two cannot read leaves the other standing, and both together are said once", async () => {
  const made = vi.spyOn(sample, "files").mockImplementation(unread);
  await open(LIST);
  await shows(() => expect([notes(), names()[0]]).toEqual([[t("read.cantRead", { what: t("read.madeFiles") })], "ridge-walk-kit-list.pdf"]));
  await act(async () => root.unmount());
  vi.spyOn(sample, "attachmentList").mockImplementation(unread);
  await open(LIST);
  await shows(() => expect(notes()).toEqual([t("read.cantRead", { what: t("read.files") })]));
  await act(async () => root.unmount());
  made.mockRestore();
  await open(LIST);
  await shows(() => expect([notes(), names()[0]]).toEqual([[t("read.cantRead", { what: t("read.sentFiles") })], "peak-trail.pdf"]));
  expect(box.textContent).not.toContain(t("room.noFiles"));
});

test("a file's name is text and nothing else, and stands in no address", async () => {
  await open(LIST);
  await shows(() => expect(names()).toEqual(expect.arrayContaining(["<img src=x onerror=alert(1)>.html", "دليل المسار إلى القمة.pdf", t("file.unnamed")])));
  expect(box.querySelector("table img")).toBeNull();
  expect([...box.querySelectorAll("tbody a")].map((a) => new URL(a.getAttribute("href")!, location.origin).pathname).filter((to) => !/^\/files\/(came-\d+|file-\w+)$/.test(to))).toEqual([]);
  expect([...box.querySelectorAll(".filename")].every((b) => b.getAttribute("dir") === "auto")).toBe(true);
});

test("the newest few lead to all of them", async () => {
  const router = await open("/few");
  await shows(() => expect([names().length, further()]).toEqual([5, null]));
  await act(async () => box.querySelector<HTMLElement>(".show-all")!.click());
  await shows(() => expect([router.state.location.search, names().length > 5]).toEqual([{ tab: "files", room: HIKERS }, true]));
});

test("the papers are narrowed to a room and back, and a search stays within it", async () => {
  const router = await open("/documents"), all = merged.documents().payload!.items.length, titles = () => [...box.querySelectorAll(".leaf > a")].map((a) => a.textContent);
  const choose = (value: string) => act(async () => { const s = box.querySelector("select")!; s.value = value; s.dispatchEvent(new Event("change", { bubbles: true })); });
  await shows(() => expect([titles().length, box.querySelectorAll("option").length]).toEqual([all, 4]));
  await choose(HIKERS);
  await shows(() => expect(titles()).toEqual(["The Peak on Sunday"]));
  const search = vi.spyOn(merged, "documentSearch"), field = box.querySelector<HTMLInputElement>("#doc-search")!;
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "e"); field.dispatchEvent(new Event("input", { bubbles: true })); });
  await shows(() => expect(search.mock.calls.at(-1)?.slice(0, 3)).toEqual(["e", "active", HIKERS]));
  expect([...box.querySelectorAll(".tabs a")].map((a) => a.getAttribute("href"))).toEqual([`/documents?room=${HIKERS}`, `/documents?tab=files&room=${HIKERS}`]);
  await choose("");
  await shows(() => expect(router.state.location.search).toEqual({}));
});

test("a room that is not there for whoever opens the address shows nothing of it", async () => {
  await open("/documents?tab=files&room=room-else");
  await shows(() => expect(box.querySelector(".nothing")?.textContent).toBe(t("room.notThere")));
  expect([names(), box.querySelector("select")!.selectedOptions[0]!.textContent]).toEqual([[], t("read.room")]);
});

test("the files of a room that somebody has left go at once, from the list and from a page that shows one", async () => {
  for (const [address, there] of [[LIST, "tbody .filename"], ["/files/came-2", ".onefile audio"]] as const) {
    await open(address);
    stop = listen(client);
    await shows(() => expect(box.querySelector(there)).not.toBeNull());
    // Before Nora has answered again nothing of it stands there any more.
    demo.answers.set("late");
    await lose();
    await shows(() => expect([box.querySelector(there), !!box.querySelector(".tacked")]).toEqual([null, true]));
    const gone = [vi.spyOn(sample, "attachmentList"), vi.spyOn(sample, "attachmentItem"), vi.spyOn(sample, "files"), vi.spyOn(merged, "roomItem")];
    for (const read of gone) read.mockImplementation(() => nothing() as never);
    demo.answers.set("now");
    await lose();
    await shows(() => expect(box.querySelector(".nothing")?.textContent).toBe(t(address === LIST ? "room.notThere" : "file.notThere")));
    stop();
    await act(async () => root.unmount());
    for (const read of gone) read.mockRestore();
  }
  root = createRoot(box);
});

test("a file somebody sent has the page every file has: who sent it, a sound played there, anything else only kept", async () => {
  await open("/files/came-2");
  await shows(() => expect(box.querySelector(".onefile audio")?.getAttribute("src")).toBe("blob:file"));
  expect(box.textContent).toMatch(/Sent by Ravi in Sunday hikers, .*\./);
  expect(box.querySelector(".back")?.getAttribute("href")).toBe(LIST);
  await act(async () => root.unmount());
  // A page and a file of no type, which its sender did not name either.
  for (const [id, title, saved] of [["came-6", "<img src=x onerror=alert(1)>.html", "<img src=x onerror=alert(1)>.html"], ["came-8", t("file.unnamed"), ""]] as const) {
    await open(`/files/${id}`);
    await shows(() => expect(box.querySelector("a[download]")?.getAttribute("download")).toBe(saved));
    expect([box.querySelector("h1")?.textContent, box.querySelector("img, audio, video, iframe, a[target]"), box.textContent!.includes(t("file.onlyKept"))]).toEqual([title, null, true]);
    await act(async () => root.unmount());
  }
  root = createRoot(box);
});

test("a sound that is none after all can still be kept, and a file sent in another kind of place says no room", async () => {
  vi.spyOn(sample, "attachmentItem").mockReturnValue(ok(file("came-2", 3, { source: { kind: "direct" }, sent_by: null, blob: { key: "came-2", hash: "0".repeat(64), media_type: "audio/x-odd", size: 10 } })));
  await open("/files/came-2");
  await shows(() => expect(box.querySelector("audio")).not.toBeNull());
  expect(box.textContent).toMatch(/Sent by somebody, .*\./);
  // It is asked whether the bytes are there, and then it is tried once more.
  for (let tried = 0; tried < 2; tried++) {
    await shows(() => expect(box.querySelector("audio")).not.toBeNull());
    await act(async () => void box.querySelector("audio")!.dispatchEvent(new Event("error")));
  }
  await shows(() => expect(box.textContent).toContain(t("file.failed")));
  expect([box.querySelector("audio"), !!box.querySelector("a[download]")]).toEqual([null, true]);
});
