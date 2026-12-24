import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { sampleMusic } from "../api/sample/music";
import { music } from "./data";
import { Finder, SEARCH } from "./Finder";

let root: Root, at: HTMLElement, answer: (words: string) => Promise<unknown>;
const add = vi.fn<(song: string, first?: boolean) => Promise<boolean>>();
/** Until the words have rested and the answer to them is there. */
const wait = async () => { for (const ms of [460, 20, 20]) await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const field = () => document.getElementById(SEARCH) as HTMLInputElement;
const rows = () => [...at.querySelectorAll(".found .song")];
async function type(words: string) {
  await act(async () => {
    field().focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), words);
    field().dispatchEvent(new Event("input", { bubbles: true }));
  });
}
const press = (key: string, more?: KeyboardEventInit) => act(async () => { (document.activeElement ?? document.body).dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...more })); });

beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  answer = async (words) => sampleMusic.find(words);
  vi.spyOn(music, "found").mockImplementation(((unit: string, words: string) => ({ queryKey: ["music-found", unit, words], queryFn: () => answer(words), retry: false })) as never);
  add.mockReset().mockResolvedValue(true);
  at = document.body.appendChild(document.createElement("div"));
  root = createRoot(at);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { networkMode: "always" } } })}><Finder unit="u" add={add} busy /></QueryClientProvider>));
});
afterEach(async () => { await act(async () => root.unmount()); at.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });

test("what is found stays while the next words are looked for, and says nothing was found only when that is so", async () => {
  await type("tide");
  await wait();
  expect(rows().map((r) => r.querySelector("b")!.textContent)).toEqual(["Paper Boats", "Smoke and Lemon"]);
  let come = () => {};
  answer = (words) => new Promise((done) => { come = () => done(sampleMusic.find(words)); });
  await type("nothing like it");
  await wait();
  expect([rows().length, at.querySelector(".finder")!.className, at.querySelector("ul")!.className]).toEqual([2, "finder looking", "stale"]);
  await act(async () => come());
  await wait();
  expect([rows().length, at.querySelector(".found")!.textContent, at.querySelector(".finder")!.className]).toEqual([0, "Nothing came back for that. Try other words, or try again.", "finder"]);
});

test("words that nobody has answered yet are given neither the other words' nothing nor their silence", async () => {
  // As the app asks: with no way to Nora the asking waits, and is not answered.
  vi.mocked(music.found).mockImplementation(((unit: string, words: string) => ({ queryKey: ["music-found", unit, words], queryFn: () => answer(words), retry: false, networkMode: "online" })) as never);
  const seen = () => [rows().length, at.querySelector(".found")!.textContent, at.querySelector(".finder")!.className];
  onlineManager.setOnline(true);
  await type("nothing like it");
  await wait();
  expect(seen()).toEqual([0, "Nothing came back for that. Try other words, or try again.", "finder"]);
  try {
    onlineManager.setOnline(false);
    await type("tide");
    await wait();
    expect(seen()).toEqual([0, "Looking for songs", "finder looking"]);
  } finally {
    await act(async () => onlineManager.setOnline(true));
  }
  await wait();
  expect(rows().length).toBe(2);
});

test("a song is added once, first when that is asked, and may be added again when it was not done", async () => {
  await type("tide");
  await wait();
  add.mockResolvedValueOnce(false);
  const take = () => rows()[0]!.querySelector<HTMLButtonElement>(".take")!;
  await act(async () => take().click());
  expect(take().getAttribute("aria-disabled")).toBe("false");
  await act(async () => take().click());
  await act(async () => take().click());
  await act(async () => rows()[1]!.querySelector<HTMLButtonElement>(".ib")!.click());
  expect(add.mock.calls).toEqual([["sample-0", false], ["sample-0", false], ["sample-3", true]]);
});

test("Escape closes what was found from wherever the focus is, and the arrows go through it", async () => {
  await type("tide");
  await wait();
  await press("ArrowDown");
  await press("ArrowDown");
  expect(document.activeElement).toBe(rows()[1]!.querySelector(".take"));
  await press("ArrowUp");
  await press("ArrowUp");
  expect(document.activeElement).toBe(field());
  await act(async () => (document.activeElement as HTMLElement).blur());
  await press("Escape");
  expect([rows().length, document.activeElement]).toEqual([0, field()]);
  await act(async () => field().click());
  expect(rows().length).toBe(2);
});

test("the arrows and Escape are left to the characters being composed", async () => {
  await type("tide");
  await wait();
  // Safari ends composing before it sends the key, and marks it by its number alone.
  for (const as of [{ isComposing: true }, { keyCode: 229 }]) for (const key of ["ArrowDown", "Escape"]) await press(key, as);
  expect([rows().length, document.activeElement]).toEqual([2, field()]);
  // The field would empty itself, so that is prevented.
  const escape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true, isComposing: true });
  await act(async () => { field().dispatchEvent(escape); });
  expect(escape.defaultPrevented).toBe(true);
});

test.each(["a press on the bare page", "the Tab key"])("an answer that comes after %s has left the search does not take the focus", async (by) => {
  await type("tide");
  await wait();
  await type("weather");
  await press("ArrowDown");
  const elsewhere = document.body.appendChild(document.createElement("button"));
  if (by === "the Tab key") await act(async () => elsewhere.focus());
  else await act(async () => { document.body.dispatchEvent(new Event("pointerdown", { bubbles: true })); (document.activeElement as HTMLElement).blur(); });
  const at = document.activeElement;
  await wait();
  expect([at === field(), document.activeElement === at]).toEqual([false, true]);
  elsewhere.remove();
});

test("whoever is on a song when other songs replace it goes on from the field", async () => {
  await type("tide");
  await wait();
  await type("weather");
  await press("ArrowDown");
  expect(document.activeElement).toBe(rows()[0]!.querySelector(".take"));
  await wait();
  expect(rows().map((r) => r.querySelector("b")!.textContent)).not.toContain("Paper Boats");
  expect(document.activeElement).toBe(field());
});

test("a press outside closes what was found, the arrow opens it again, and Clear begins anew", async () => {
  await type("tide");
  await wait();
  expect(at.querySelector("[role=status]")!.textContent).toBe("2 songs found");
  await act(async () => document.body.dispatchEvent(new Event("pointerdown", { bubbles: true })));
  expect([rows().length, at.querySelector("[role=status]")!.textContent]).toEqual([0, ""]);
  await press("ArrowDown");
  expect(rows().length).toBe(2);
  await act(async () => at.querySelector<HTMLButtonElement>("[aria-label=Clear]")!.click());
  expect([rows().length, field().value, document.activeElement]).toEqual([0, "", field()]);
});

test("a search that cannot be done says so", async () => {
  answer = async () => { throw new Error("away"); };
  await type("tide");
  await wait();
  expect(rows().length).toBe(0);
  expect(at.querySelector(".found")!.textContent).not.toBe("");
  expect(at.querySelector(".found")!.textContent).not.toContain("Nothing came back");
});

test("a song shows its picture over its cloth once it is there, and its cloth without one", async () => {
  await type("tide");
  await wait();
  const [first, second] = rows().map((r) => r.querySelector(".cloth")!);
  expect(first!.querySelector("svg")).not.toBeNull();
  expect(first!.querySelector(".pic")!.className).toBe("pic");
  await act(async () => { first!.querySelector(".pic")!.dispatchEvent(new Event("load")); });
  expect(first!.querySelector(".pic")!.className).toBe("pic there");
  expect([second!.querySelector(".pic"), second!.querySelector("svg") !== null]).toEqual([null, true]);
});

test("the tick of an added song goes when what was found is closed", async () => {
  await type("tide");
  await wait();
  const take = () => rows()[0]!.querySelector<HTMLButtonElement>(".take")!;
  await act(async () => take().click());
  expect(take().getAttribute("aria-disabled")).toBe("true");
  await press("Escape");
  await act(async () => field().click());
  expect(take().getAttribute("aria-disabled")).toBe("false");
});

test("one letter is looked for once Enter is pressed, and one Chinese character by itself", async () => {
  const asked: string[] = [];
  answer = async (words) => (asked.push(words), sampleMusic.find(words));
  await type("e");
  await wait();
  expect(asked).toEqual([]);
  await press("Enter");
  await wait();
  expect(asked).toEqual(["e"]);
  await type("海");
  await wait();
  expect(asked).toEqual(["e", "海"]);
});

test("letters that still make a character are not looked for", async () => {
  const asked: string[] = [];
  answer = async (words) => (asked.push(words), sampleMusic.find(words));
  await act(async () => { field().dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true })); });
  await type("hoi");
  await wait();
  expect(asked).toEqual([]);
  await type("海港");
  await act(async () => { field().dispatchEvent(new CompositionEvent("compositionend", { bubbles: true })); });
  await wait();
  expect(asked).toEqual(["海港"]);
});

test("Enter asks the same words again after an answer with nothing in it", async () => {
  let times = 0;
  answer = async () => (times++, sampleMusic.find("nothing like it"));
  await type("nothing like it");
  await wait();
  expect(times).toBe(1);
  await press("Enter");
  await wait();
  expect(times).toBe(2);
});
