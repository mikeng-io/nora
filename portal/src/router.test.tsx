import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { newCache } from "./api/cache";
import { router } from "./router";

let box: HTMLElement, root: Root;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("the tab follows the portal's own addresses, and an unknown one is not called after a place", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const lost = "There is no page here · Nora";
  for (const [to, name] of [["/privacy", "Privacy · Nora"], ["/nowhere", lost], ["/settings", "Settings · Nora"], ["/documents/a/b", lost], ["/nora", "Nora"], ["/status", "Status · Nora"], ["/pictures", "Pictures · Nora"], ["/settings/more", lost], ["/terms", "Terms · Nora"]]) {
    await act(async () => void (await router.navigate({ to: to as never })));
    await vi.waitFor(() => act(async () => expect([to, document.title]).toEqual([to, name])));
  }
  // Whatever page is open, the menu marks what is wrong with her, and only where that is told.
  await act(async () => void (await router.navigate({ to: "/nora" })));
  await vi.waitFor(() => act(async () => expect([...document.querySelectorAll(".lamp")].map((m) => m.parentElement!.getAttribute("href"))).toEqual(["/status"])));
});

test("whoever narrows the pictures stays where they are, and a name on an opened one leads to the top of another wall", async () => {
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  const put = vi.fn(), go = async (search: object, from: number) => { vi.stubGlobal("scrollY", from); await act(async () => void (await router.navigate({ to: "/pictures", search }))); await vi.waitFor(() => act(async () => expect(router.state.status).toBe("idle"))); return put.mock.lastCall?.[1]; };
  vi.stubGlobal("scrollTo", put);
  await go({}, 0);
  expect(await go({ person: "a" }, 120)).toBe(120);
  expect(await go({ person: "a", open: "x" }, 900)).toBe(900);
  expect(await go({ person: "b" }, 900)).toBe(0);
  // Back from there the wall that was left is where it was, and the next name leads to the top again.
  expect([await go({ person: "a", open: "x" }, 40), await go({ person: "a" }, 900), await go({ person: "a", open: "y" }, 900)]).toEqual([900, 900, 900]);
  expect(await go({ person: "b" }, 900)).toBe(0);
});
