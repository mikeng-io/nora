import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { demo } from "../api/demo";
import * as files from "../api/sample/files";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { t } from "../i18n";
import { askAgain, present } from "../shell/session";
import DocumentsPage from "./DocumentsPage";
import FilePage from "./FilePage";

let box: HTMLElement, root: Root, near: (() => void)[];
type Tab = "archived" | "files" | undefined;
async function open(address: string) {
  const top = createRootRoute({ staticData: { called: "lost.title" }, component: Outlet });
  const list = createRoute({ getParentRoute: () => top, path: "/documents", staticData: { called: "nav.documents" }, component: () => <DocumentsPage tab={(list.useSearch() as { tab?: Tab }).tab ?? "documents"} /> });
  const page = createRoute({ getParentRoute: () => top, path: "/documents/$id", staticData: { called: "nav.documents" }, component: () => "the document" });
  const file = createRoute({ getParentRoute: () => top, path: "/artifacts/$id", staticData: { called: "files.tab" }, component: () => <FilePage id={(file.useParams() as { id: string }).id} /> });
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
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => { root.unmount(); demo.offline.set(false); });
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("a document is read for its preview only when somebody comes near it", async () => {
  const read = vi.spyOn(merged, "documentItem");
  await open("/documents");
  await shows(() => expect(titles().length).toBe(3));
  expect(read).not.toHaveBeenCalled();
  await act(async () => near[0]!());
  await shows(() => expect(box.querySelectorAll(".paper .doc").length).toBe(1));
  expect(read).toHaveBeenCalledTimes(1);
});

test("a preview that cannot be read is said in words, and nobody is told that a document is theirs alone", async () => {
  vi.spyOn(merged, "documentItem").mockReturnValue({ ...merged.documentItem("doc-hill")!, outcome: "unavailable", payload: null });
  await open("/documents");
  await shows(() => expect(titles().length).toBe(3));
  await act(async () => near.forEach((come) => come()));
  await shows(() => expect(box.querySelectorAll(".leaf > .small")[2]!.textContent).toMatch(/^[^·]+ · The preview can't be read$/));
});

test("one character is a search, and it is still there when a result was opened, but not for the next person", async () => {
  const { go } = await open("/documents");
  await shows(() => expect(titles().length).toBe(3));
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
  await shows(() => expect([titles().length, box.querySelector(".further")]).toEqual([3, null]));
  search.mockReturnValue({ ...merged.documents(), payload: { items: [], order: "relevance", complete: false, next_cursor: null } });
  await type("nowhere");
  await shows(() => expect(box.textContent).toContain(t("read.partly")));
  expect(box.textContent).not.toContain(t("documents.noneFound"));
});

test("what was put away is out of the list and in one of its own", async () => {
  await open("/documents");
  await shows(() => expect(titles().length).toBe(3));
  expect(titles()).not.toContain("Who cleans what");
  await act(async () => [...box.querySelectorAll<HTMLElement>("[role=radio], .lg-segmented button")].find((b) => b.textContent === "Archived")!.click());
  await shows(() => expect(titles()).toEqual(["Who cleans what"]));
  expect(box.querySelector(".tabs [aria-current]")?.textContent).toBe("Documents");
});

test("a file in the list leads to its page, which gives it to keep and shows only what is safe to show", async () => {
  const { go } = await open("/documents?tab=files");
  await shows(() => expect(box.querySelector("a[href='/artifacts/file-view']")?.textContent).toContain("the-view-from-the-ridge.png"));
  await go("/artifacts/file-view");
  await shows(() => expect(box.querySelector(".onefile img")).not.toBeNull());
  expect(box.querySelector<HTMLAnchorElement>("a[download]")!.download).toBe("the-view-from-the-ridge.png");
  const view = files.fileItem("file-view")!;
  vi.spyOn(files, "fileItem").mockReturnValue({ ...view, payload: { ...view.payload!, media_type: "image/svg+xml", blob: { key: "file-view", hash: "1" } } });
  await go("/artifacts/file-drawing");
  await shows(() => expect(box.querySelector(".onefile")!.textContent).toContain(t("file.onlyKept")));
  expect([box.querySelector(".onefile img"), !!box.querySelector("a[download]")]).toEqual([null, true]);
});

test("a file that is gone says so, and one that cannot be read is not said to be gone", async () => {
  await open("/artifacts/abc123def456");
  await shows(() => expect(box.textContent).toContain(t("file.notThere")));
  await act(async () => root.unmount());
  demo.offline.set(true);
  await open("/artifacts/file-trail");
  await shows(() => expect(box.querySelector(".note.bad span")?.textContent).toBe(t("read.cantRead", { what: t("read.file") })));
  expect(box.textContent).not.toContain(t("file.notThere"));
});

test("a PDF is shown from bytes that are named one, and when they are gone there is nothing to download", async () => {
  Object.defineProperty(navigator, "pdfViewerEnabled", { value: true, configurable: true });
  const made: Blob[] = [];
  Object.assign(URL, { createObjectURL: (b: Blob) => { made.push(b); return "blob:own"; }, revokeObjectURL: () => {} });
  try {
    await open("/artifacts/file-trail");
    await shows(() => expect(box.querySelector("iframe")?.getAttribute("src")).toMatch(/^blob:own/));
    expect([made[0]!.type, !!box.querySelector("a[download]")]).toEqual(["application/pdf", true]);
    await act(async () => root.unmount());
    vi.stubGlobal("fetch", async () => new Response(null, { status: 404 }));
    await open("/artifacts/file-trail");
    await shows(() => expect(box.textContent).toContain(t("file.notThere")));
    expect([box.querySelector("iframe"), box.querySelector("a[download]")]).toEqual([null, null]);
  } finally { Reflect.deleteProperty(navigator, "pdfViewerEnabled"); }
});
