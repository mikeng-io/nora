import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import contract from "../../contract/v1.json";
import { api } from "../api/client";
import { demo } from "../api/demo";
import * as files from "../api/sample/files";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { t } from "../i18n";
import { askAgain, present } from "../shell/session";
import { onPhone } from "../shell/phone";
import DocumentsPage from "./DocumentsPage";
import FilePage from "./FilePage";

/** The documents that the sample has and nobody put away. */
const ACTIVE = merged.documents().payload!.items.length;
/** How Nora answers when a file's bytes are asked for. */
const bytes = (status: number) => vi.stubGlobal("fetch", async () => new Response(null, { status }));
let box: HTMLElement, root: Root, near: (() => void)[];
type Tab = "archived" | "files" | undefined;
async function open(address: string) {
  const top = createRootRoute({ staticData: { called: "lost.title" }, component: Outlet });
  const list = createRoute({ getParentRoute: () => top, path: "/documents", staticData: { called: "nav.documents" }, component: () => <DocumentsPage tab={(list.useSearch() as { tab?: Tab }).tab ?? "documents"} /> });
  const page = createRoute({ getParentRoute: () => top, path: "/documents/$id", staticData: { called: "nav.documents" }, component: () => "the document" });
  const file = createRoute({ getParentRoute: () => top, path: "/files/$id", staticData: { called: "files.tab" }, component: () => <FilePage id={(file.useParams() as { id: string }).id} /> });
  const router = createRouter({ routeTree: top.addChildren([list, page, file]), history: createMemoryHistory({ initialEntries: [address] }) });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  return { go: (to: string) => act(async () => { router.history.push(to); }) };
}
/** Looks only once the page has settled: what throws inside of `act` takes the redraw that waits there with it. */
const shows = (what: () => void) => vi.waitFor(async () => { await act(async () => {}); what(); }, { timeout: 5_000 });
const titles = () => [...box.querySelectorAll(".leaf > a")].map((a) => a.textContent);
const type = (words: string) => act(async () => {
  const input = box.querySelector<HTMLInputElement>("#doc-search")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, words);
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

beforeEach(() => {
  near = [];
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("IntersectionObserver", class { constructor(seen: (e: object[]) => void) { near.push(() => seen([{ isIntersecting: true }])); } observe() {} disconnect() {} });
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("scrollTo", () => {});
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
  bytes(206);
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.offline.set(false); onPhone.set(false); });
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("a document is read for its preview only when somebody comes near it", async () => {
  const read = vi.spyOn(merged, "documentItem");
  await open("/documents");
  await shows(() => expect(titles().length).toBe(ACTIVE));
  expect(read).not.toHaveBeenCalled();
  await act(async () => near[0]!());
  await shows(() => expect(box.querySelectorAll(".paper .doc").length).toBe(1));
  expect(read).toHaveBeenCalledTimes(1);
});

test("a preview that cannot be read is said in words, and nobody is told that a document is theirs alone", async () => {
  vi.spyOn(merged, "documentItem").mockReturnValue({ ...merged.documentItem("doc-hill")!, outcome: "unavailable", payload: null });
  await open("/documents");
  await shows(() => expect(titles().length).toBe(ACTIVE));
  await act(async () => near.forEach((come) => come()));
  await shows(() => expect(box.querySelectorAll(".leaf > .small")[2]!.textContent).toMatch(/^[^·]+ · The preview can't be read$/));
});

test("one character is a search, and it is still there when a result was opened, but not for the next person", async () => {
  const { go } = await open("/documents");
  await shows(() => expect(titles().length).toBe(ACTIVE));
  await type("K");
  await shows(() => expect(titles()).toEqual(["The Peak on Sunday", "Kyoto in March"]));
  await go("/documents/doc-kyoto");
  await shows(() => expect(box.textContent).toBe("the document"));
  await go("/documents");
  await shows(() => expect([box.querySelector<HTMLInputElement>("#doc-search")!.value, titles().length]).toEqual(["K", 2]));
  await act(async () => { askAgain(); present({ person: people.theo, operator: false }); });
  expect(box.querySelector<HTMLInputElement>("#doc-search")!.value).toBe("");
});

test("more results are asked for, and a part is never taken for all or for none", async () => {
  const all = merged.documents().payload!.items;
  const search = vi.spyOn(merged, "documentSearch").mockImplementation(() => ({ ...merged.documents(), payload: { items: search.mock.calls.length > 1 ? all.slice(1) : all.slice(0, 1), order: "relevance", complete: true, next_cursor: search.mock.calls.length > 1 ? null : "more" } }));
  await open("/documents");
  await type("e");
  await shows(() => expect(titles().length).toBe(1));
  await act(async () => box.querySelector<HTMLElement>(".further")!.click());
  await shows(() => expect([titles().length, box.querySelector(".further")]).toEqual([ACTIVE, null]));
  search.mockReturnValue({ ...merged.documents(), payload: { items: [], order: "relevance", complete: false, next_cursor: null } });
  await type("nowhere");
  await shows(() => expect(box.textContent).toContain(t("read.partly")));
  expect(box.textContent).not.toContain(t("documents.noneFound"));
});

test("what was put away is out of the list and in one of its own", async () => {
  await open("/documents");
  await shows(() => expect(titles().length).toBe(ACTIVE));
  expect(titles()).not.toContain("Who cleans what");
  await act(async () => [...box.querySelectorAll<HTMLElement>("[data-slot=toggle-group-item]")].find((b) => b.textContent === "Archived")!.click());
  await shows(() => expect(titles()).toEqual(["Who cleans what"]));
  expect(box.querySelector(".tabs [aria-current]")?.textContent).toBe("Documents");
});

/** The page of a file of this type, with what stands on it that shows something, or opens it in a tab of its own. */
async function fileOf(media_type: string) {
  const { payload, ...rest } = files.fileItem("file-view")!;
  vi.spyOn(files, "fileItem").mockReturnValue({ ...rest, payload: { ...payload!, media_type } });
  await open("/files/file-view");
  await shows(() => expect(box.querySelector(".onefile a[download]")).not.toBeNull());
  return [box.querySelector(".onefile :is(img, audio, video, iframe, object, embed)")?.tagName, !!box.querySelector(".onefile a[target]")];
}

test("a file in the list leads to its page, which gives it to keep; desktop is a real sortable table and phone is a list", async () => {
  await open("/documents?tab=files");
  await shows(() => expect(box.querySelector("table")).not.toBeNull());
  expect([...box.querySelectorAll("thead th[scope=col]")].map((th) => th.textContent)).toEqual(["Name", "Kind", "Size", "Room", "Day"]);
  const link = [...box.querySelectorAll<HTMLAnchorElement>("tbody th[scope=row] a")].find((a) => a.getAttribute("href") === "/files/file-view");
  expect(link?.textContent).toContain("the-view-from-the-ridge.png");
  // Sorting by Size puts the largest file first.
  await act(async () => [...box.querySelectorAll<HTMLButtonElement>("thead th button")].find((b) => b.textContent === "Size")!.click());
  await shows(() => expect(box.querySelector("tbody th[scope=row]")?.textContent).toContain("every-photograph-of-the-flat"));
  // On a phone the same rows stand as a list, with no table and clean row addresses.
  await act(async () => onPhone.set(true));
  await shows(() => expect([box.querySelector("table"), box.querySelectorAll(".cp-lines li a").length]).toEqual([null, 5]));
  expect([...box.querySelectorAll<HTMLAnchorElement>(".cp-lines li a")].map((a) => a.getAttribute("href"))).toContain("/files/file-view");
  await act(async () => onPhone.set(false));
  await shows(() => expect(box.querySelector("table")).not.toBeNull());
  await act(async () => [...box.querySelectorAll<HTMLAnchorElement>("tbody th[scope=row] a")].find((a) => a.getAttribute("href") === "/files/file-view")!.click());
  await shows(() => expect(box.querySelector<HTMLAnchorElement>("a[download]")?.download).toBe("the-view-from-the-ridge.png"));
});

test("only a plain picture opens in a tab of its own, and what may hold a script is never shown at all", async () => {
  const sent = Object.keys(contract.paths["/v1/files/blobs/{key}"].get.responses["200"].content), said: Record<string, unknown> = {};
  for (const type of new Set([...sent, "text/html", "application/xhtml+xml"])) { said[type] = await fileOf(type); await act(async () => root.unmount()); }
  const only = (tag: string | undefined, tab: boolean) => Object.keys(said).filter((type) => JSON.stringify(said[type]) === JSON.stringify([tag, tab])).sort();
  expect(only("IMG", true)).toEqual(["image/gif", "image/jpeg", "image/png", "image/webp"]);
  expect([...only("AUDIO", false), ...only("VIDEO", false)]).toEqual(sent.filter((type) => /^(audio|video)/.test(type)).sort());
  expect(only(undefined, false)).toEqual(expect.arrayContaining(["application/pdf", "application/xhtml+xml", "image/svg+xml", "text/html"]));
  expect(only("IMG", true).length + only("AUDIO", false).length + only("VIDEO", false).length + only(undefined, false).length).toBe(Object.keys(said).length);
  // The last page is closed already.
  root = createRoot(box);
}, 60_000);

const picture = () => box.querySelector(".onefile img"), lose = () => act(async () => void picture()!.dispatchEvent(new Event("error")));
const buttons = () => [!!box.querySelector(".onefile a[target]"), !!box.querySelector("a[download]")];

test("a picture that did not load is tried once more when its bytes are there, and then no more", async () => {
  await open("/files/file-view");
  await shows(() => expect(picture()).not.toBeNull());
  await lose();
  await shows(() => expect([!!picture(), buttons()]).toEqual([true, [true, true]]));
  await lose();
  await shows(() => expect(box.textContent).toContain(t("file.failed")));
  expect([picture(), buttons()]).toEqual([null, [false, true]]);
});

test("a picture whose bytes could not be asked for comes after Try again", async () => {
  await open("/files/file-view");
  await shows(() => expect(picture()).not.toBeNull());
  bytes(503);
  await lose();
  await shows(() => expect(box.textContent).toContain(t("read.cantRead", { what: t("read.file") })));
  expect([picture(), buttons()]).toEqual([null, [false, true]]);
  bytes(206);
  await act(async () => box.querySelector<HTMLElement>(".note.bad button")!.click());
  await shows(() => expect([!!picture(), box.querySelector(".note.bad")]).toEqual([true, null]));
});

test("a file whose bytes are gone says so and offers nothing, a picture as well as one that is only to keep", async () => {
  await open("/files/file-view");
  await shows(() => expect(picture()).not.toBeNull());
  bytes(404);
  await lose();
  await shows(() => expect(box.textContent).toContain(t("file.notThere")));
  expect(buttons()).toEqual([false, false]);
  for (const id of ["file-trail", "file-photos"]) {
    await act(async () => root.unmount());
    await open(`/files/${id}`);
    await shows(() => expect(box.textContent).toContain(t("file.notThere")));
    expect(buttons()).toEqual([false, false]);
  }
});

test("a file that is gone says so with a heading, and one that cannot be read is not said to be gone", async () => {
  await open("/files/abc123def456");
  await shows(() => expect(box.querySelector("h1")?.textContent).toBe(t("file.notThere")));
  await act(async () => root.unmount());
  demo.offline.set(true);
  await open("/files/file-trail");
  await shows(() => expect(box.querySelector(".note.bad span")?.textContent).toBe(t("read.cantRead", { what: t("read.file") })));
  expect([box.querySelector("h1")?.textContent, box.textContent!.includes(t("file.notThere"))]).toEqual([t("read.file"), false]);
});

test("the active tab stays marked when sort, page or over stand in the address", async () => {
  for (const address of ["/documents?tab=files&sort=-size", "/documents?tab=files&page=2", "/documents?tab=files&over=filters"]) {
    await open(address);
    await shows(() => expect(box.querySelector("table")).not.toBeNull());
    expect([...box.querySelectorAll(".tabs [aria-current=page]")].map((a) => a.textContent)).toEqual(["Files"]);
    await act(async () => root.unmount());
  }
  root = createRoot(box);
});

test("the way back from a file keeps the list's order, page and room, also when the file is gone", async () => {
  await open("/documents?tab=files");
  await shows(() => expect(box.querySelector("table")).not.toBeNull());
  await act(async () => [...box.querySelectorAll<HTMLButtonElement>("thead th button")].find((b) => b.textContent === "Size")!.click());
  await shows(() => expect(box.querySelector("tbody th[scope=row]")?.textContent).toContain("every-photograph-of-the-flat"));
  await act(async () => [...box.querySelectorAll<HTMLAnchorElement>("tbody th[scope=row] a")].find((a) => a.getAttribute("href") === "/files/file-view")!.click());
  await shows(() => expect(box.querySelector(".back")).not.toBeNull());
  const backUrl = new URL(box.querySelector<HTMLAnchorElement>(".back")!.getAttribute("href")!, location.origin);
  expect([backUrl.pathname, backUrl.searchParams.get("tab"), backUrl.searchParams.get("sort")]).toEqual(["/documents", "files", "-size"]);
  // Also on the missing/unreadable branch (line 42), room, order and page are kept from where the reader came.
  await act(async () => root.unmount());
  const top = createRootRoute({ staticData: { called: "lost.title" }, component: Outlet });
  const list = createRoute({ getParentRoute: () => top, path: "/documents", staticData: { called: "nav.documents" }, component: () => "list" });
  const file = createRoute({ getParentRoute: () => top, path: "/files/$id", staticData: { called: "files.tab" }, component: () => <FilePage id={(file.useParams() as { id: string }).id} /> });
  const router = createRouter({ routeTree: top.addChildren([list, file]), history: createMemoryHistory({ initialEntries: ["/documents?tab=files&room=room-hikers&sort=-size&page=2"] }) });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router as never} /></QueryClientProvider>));
  await act(async () => { await router.navigate({ to: "/files/$id", params: { id: "abc123def456" }, state: { from: { path: "/documents", view: { tab: "files", room: "room-hikers", sort: "-size", page: 2 } } } as never }); });
  await shows(() => expect(box.querySelector("h1")?.textContent).toBe(t("file.notThere")));
  const goneBack = new URL(box.querySelector<HTMLAnchorElement>(".back")!.getAttribute("href")!, location.origin);
  expect([goneBack.pathname, goneBack.searchParams.get("tab"), goneBack.searchParams.get("room"), goneBack.searchParams.get("sort"), goneBack.searchParams.get("page")]).toEqual(["/documents", "files", "room-hikers", "-size", "2"]);
});

test("a file is not called unreadable while the second of its two reads is still under way", async () => {
  const real = api.GET.bind(api) as (...a: unknown[]) => Promise<unknown>;
  let finish!: (value: unknown) => void;
  vi.spyOn(api, "GET").mockImplementation((async (path: string, ...rest: unknown[]) => {
    if (path === "/v1/files/attachments/{id}") return { error: { outcome: "unavailable" }, response: new Response(null, { status: 503 }) };
    if (path === "/v1/files/exports/{id}") return new Promise((resolve) => { finish = resolve; });
    return real(path, ...rest);
  }) as never);
  await open("/files/file-view");
  await shows(() => expect(finish).toBeTypeOf("function"));
  expect([box.querySelector(".note.bad"), !!box.querySelector(".tacked")]).toEqual([null, true]);
  await act(async () => finish({ data: files.fileItem("file-view"), response: new Response() }));
  await shows(() => expect(box.querySelector("h1")?.textContent).toBe("the-view-from-the-ridge.png"));
  expect(box.querySelector(".note.bad")).toBeNull();
});

test("document previews keep their own headings out of the page outline", async () => {
  await open("/documents");
  await shows(() => expect(titles().length).toBe(ACTIVE));
  await act(async () => near.forEach((go) => go()));
  await shows(() => expect(box.querySelector(".paper .bk-title")).not.toBeNull());
  expect(box.querySelectorAll(".paper :is(h1, h2, h3, h4, h5, h6)")).toHaveLength(0);
  expect([...box.querySelectorAll("h1")].map((h) => h.textContent)).toEqual([t("documents.title")]);
});
