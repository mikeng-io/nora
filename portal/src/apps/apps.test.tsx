import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "../api/cache";
import { routes } from "../api/sample/fetch";
import { router } from "../router";
import { jump } from "../shell/Jump";

let box: HTMLElement, root: Root;
const served = routes.find(([, path]) => path.test("/v1/system/installations"))!, answer = served[2];
const FIRST = { id: "first", name: "Paper Boats", url: "https://first.example/enter" }, SECOND = { id: "second", name: "Tide Table", url: "https://second.example/" };
/** An installation that names these apps, or a Nora that cannot say. */
const names = (apps: object[] | null) => { served[2] = async (...asked) => { const said = await (await answer(...asked)).json(); return apps ? new Response(JSON.stringify({ ...said, payload: { ...said.payload, items: [{ ...said.payload.items[0], apps }] } })) : new Response(JSON.stringify({ error: "unavailable" }), { status: 503 }); }; };
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  for (const watcher of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(watcher, class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  Element.prototype.scrollIntoView = () => {};
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => (jump.set(false), root.unmount()));
  served[2] = answer;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});
async function open(apps: object[] | null, id = "first") {
  names(apps);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: "/apps/$id", params: { id } })));
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 10_000 });
const menu = () => [...box.querySelectorAll(".rail a.nav")].map((a) => a.textContent);
const shown = () => box.querySelector<HTMLIFrameElement>(".main iframe");
/** What «Go to» finds for the word. */
const found = async (word: string) => {
  await act(async () => jump.set(true));
  await act(async () => {
    const field = box.querySelector<HTMLInputElement>(".jumpin input")!;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, word);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  const names = [...box.querySelectorAll("#jump-list .jn")].map((n) => n.textContent);
  await act(async () => jump.set(false));
  return names;
};

test("each app that is named has a place under the name it is given, on one page that shows it from its own address", async () => {
  await open([FIRST, SECOND]);
  await sees(() => expect([box.querySelector(".main h1")?.textContent, shown()?.src, document.title]).toEqual(["Paper Boats", FIRST.url, "Paper Boats · Nora"]));
  const before = shown();
  // It has the keyboard once it is there, and nothing of it stays when another is opened.
  await act(async () => before!.dispatchEvent(new Event("load")));
  expect(document.activeElement).toBe(before);
  expect(menu().filter((name) => [FIRST.name, SECOND.name].includes(name!))).toEqual([FIRST.name, SECOND.name]);
  expect(box.querySelector(".rail [aria-current=page]")?.textContent).toBe(FIRST.name);
  expect(await found("Tide")).toContain(SECOND.name);
  await act(async () => [...box.querySelectorAll<HTMLElement>(".rail a.nav")].find((a) => a.textContent === SECOND.name)!.click());
  await sees(() => expect([location.pathname, shown()?.src, document.title]).toEqual(["/apps/second", SECOND.url, "Tide Table · Nora"]));
  expect([before!.isConnected, box.querySelectorAll("iframe").length]).toEqual([false, 1]);
});

test("an app may use forms, hold the pointer and fill the screen, and neither lead the portal away nor use what is the portal's", async () => {
  await open([FIRST]);
  await sees(() => expect(shown()).toBeTruthy());
  expect(shown()!.getAttribute("sandbox")!.split(" ").sort()).toEqual(["allow-forms", "allow-pointer-lock", "allow-popups", "allow-popups-to-escape-sandbox", "allow-same-origin", "allow-scripts"]);
  expect(shown()!.getAttribute("allow")).toBe("fullscreen; autoplay; clipboard-write; web-share; screen-wake-lock");
  // A frame does not tell that nothing came up in it, so the way to its own page is there from the start.
  const alone = box.querySelector<HTMLAnchorElement>(".main header a")!;
  expect([alone.textContent, alone.href]).toEqual(["Open on its own page", FIRST.url]);
});

test("the app takes the keyboard from nobody who is writing", async () => {
  await open([FIRST]);
  await sees(() => expect(shown()).toBeTruthy());
  const field = document.body.appendChild(document.createElement("input"));
  field.focus();
  await act(async () => shown()!.dispatchEvent(new Event("load")));
  expect(document.activeElement).toBe(field);
});

test("where none is named there is no such page, and nothing leads to one", async () => {
  await open([]);
  await sees(() => expect(box.querySelector(".main h1")?.textContent).toBe("There is no page here"));
  await sees(() => expect([shown(), menu()]).toEqual([null, ["Threads", "Circle", "Graph", "Music", "Documents", "You", "Manage", "Status", "Settings"]]));
});

test("where Nora cannot say, the page says that and is not taken for one that does not exist", async () => {
  await open(null);
  await sees(() => expect(box.querySelector(".main .note")?.textContent).toContain("The app can't be read right now."));
  expect([box.querySelector(".main h1")?.textContent, shown()]).toEqual(["The app", null]);
}, 15_000); // An answer without a time is asked for again, which takes seconds.
