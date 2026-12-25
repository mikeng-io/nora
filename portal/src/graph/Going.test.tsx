import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ThreadItem } from "../api/client";
import { sampleThreads } from "../api/sample/threads";
import { Going, useMatters } from "./Going";

let read: { items: ThreadItem[]; error: unknown; all: boolean; partly: boolean };
vi.mock("../threads/data", async (original) => ({ ...(await original<object>()), useThreads: () => read }));
vi.mock("@tanstack/react-router", () => ({ Link: ({ children, to }: { children: React.ReactNode; to: string }) => <a href={to}>{children}</a> }));

let box: HTMLElement, root: Root;
beforeEach(() => { vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true); document.body.append((box = document.createElement("div"))); root = createRoot(box); });
afterEach(async () => { await act(async () => root.unmount()); document.body.replaceChildren(); vi.unstubAllGlobals(); });

function Page({ every }: { every: boolean }) {
  const { shown, known } = useMatters();
  return <Going matters={shown} every={!!known && every} waits={known === undefined} lit={undefined} light={() => {}} open={() => {}} />;
}
async function shows(now: Partial<typeof read>, every = true) {
  read = { items: sampleThreads(), error: null, all: true, partly: false, ...now };
  await act(async () => root.render(<Page every={every} />));
  return { names: box.querySelectorAll("li").length, way: box.querySelector("a")?.textContent };
}

test("the way to Threads has a number only where all of those it leads to were read", async () => {
  const many = sampleThreads().length;
  expect(await shows({})).toEqual({ names: 4, way: `All ${many} threads` });
  for (const now of [{ partly: true }, { all: false }, { all: false, error: new Error() }]) expect(await shows(now)).toEqual({ names: 4, way: "To Threads" });
  expect(await shows({}, false)).toEqual({ names: 4, way: "To Threads" });
});

test("no matter is named any more once the list is let go of", async () => {
  expect((await shows({})).names).toBe(4);
  expect((await shows({ items: [], all: false })).names).toBe(0);
});
