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
  await act(async () => void (await router.navigate({ to: "/health" })));
}
const sees = (is: () => void) => vi.waitFor(async () => { await act(async () => {}); is(); });
const menu = () => [...box.querySelectorAll(".rail a.nav")].map((a) => a.textContent);
/** Types a word into «Go to». */
const find = (word: string) => act(async () => {
  const field = box.querySelector<HTMLInputElement>(".jumpin input")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, word);
  field.dispatchEvent(new Event("input", { bubbles: true }));
});

const APPS = [GAME, { name: "Quiz", url: "https://quiz.example/" }];

test("the menu leads straight to each app that is named, in a tab of its own, and says so", async () => {
  await open(APPS);
  await sees(() => expect([...box.querySelectorAll<HTMLAnchorElement>(".rail a.nav[target]")].map((a) => [a.textContent, a.href, a.target, a.rel])).toEqual([
    ["Lantern Hall opens in a new tab", GAME.url, "_blank", "noopener"], ["Quiz opens in a new tab", "https://quiz.example/", "_blank", "noopener"]]));
  expect(menu().slice(menu().indexOf("Music")).slice(0, 4)).toEqual(["Music", "Lantern Hall opens in a new tab", "Quiz opens in a new tab", "Documents"]);
  expect(box.querySelector("iframe")).toBeNull();
});

test("«Go to» finds an app by its name and opens it beside the portal", async () => {
  const opened = vi.fn();
  vi.stubGlobal("open", opened);
  await open(APPS);
  await sees(() => expect(menu().join()).toContain("Quiz"));
  await act(async () => jump.set(true));
  await find("Lantern");
  await act(async () => [...box.querySelectorAll<HTMLElement>("#jump-list li")].find((li) => li.textContent!.startsWith("Lantern Hall"))!.click());
  expect(opened.mock.calls).toEqual([[GAME.url, "_blank", "noopener"]]);
  expect(router.state.location.pathname).toBe("/health");
});

test.each([["names none", []], ["cannot be asked", null]])("where the installation %s, nothing leads to an app", async (_, apps) => {
  await open(apps);
  await sees(() => expect(menu()).toContain("Music"));
  expect(box.querySelectorAll(".rail a[target]")).toHaveLength(0);
});

test("apps with non-HTTPS or script URLs are withheld from the menu", async () => {
  await open([GAME, { name: "Unsafe", url: "javascript:alert(1)" }, { name: "Plain", url: "http://plain.example/" }]);
  await sees(() => expect([...box.querySelectorAll<HTMLAnchorElement>(".rail a.nav[target]")].map((a) => a.href)).toEqual([GAME.url]));
});
