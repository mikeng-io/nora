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
const GAME = { name: "Lantern Hall", url: "https://game.example/enter" };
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
async function open(apps: object[] | null) {
  names(apps);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: "/game" })));
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 10_000 });
const menu = () => [...box.querySelectorAll(".rail a.nav")].map((a) => a.textContent);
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

test("the page leads to each app that is named, in the same tab, and says what it is told", async () => {
  await open([GAME, { name: "Quiz", url: "https://quiz.example/" }]);
  await sees(() => expect([...box.querySelectorAll<HTMLAnchorElement>(".main .list a")].map((a) => [a.textContent, a.href, a.target])).toEqual([["Enter Lantern Hall", GAME.url, ""], ["Enter Quiz", "https://quiz.example/", ""]]));
  expect(box.querySelector(".main")!.textContent).toContain("It is told your name and a number made for it alone");
  expect([document.title, box.querySelector("iframe")]).toEqual(["Game · Nora", null]);
  expect(menu()).toContain("Game");
  expect(await found("Game")).toContain("Game");
});

test("where none is named there is no such page, and nothing leads to one", async () => {
  await open([]);
  await sees(() => expect(box.querySelector(".main h1")?.textContent).toBe("There is no page here"));
  expect(menu()).toContain("Music");
  expect([menu().includes("Game"), (await found("Game")).includes("Game"), (await found("Music")).includes("Music")]).toEqual([false, false, true]);
});

test("where Nora cannot say, the page says that and is not taken for one that does not exist", async () => {
  await open(null);
  await sees(() => expect(box.querySelector(".main .note")?.textContent).toContain("The game can't be read right now."));
  expect([box.querySelector(".main h1")?.textContent, menu().includes("Game")]).toEqual(["Game", false]);
}, 15_000); // An answer without a time is asked for again, which takes seconds.
