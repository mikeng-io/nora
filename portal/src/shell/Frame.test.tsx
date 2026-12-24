import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { people } from "../api/sample/common";

// A window with room for the menu's words, which is asked for as soon as the page is loaded.
vi.hoisted(() => { globalThis.matchMedia = ((media: string) => ({ media, matches: media.startsWith("(min-width"), addEventListener: () => {}, removeEventListener: () => {} })) as never; });
import { newCache } from "../api/cache";
import { Frame } from "./Frame";
import { askAgain, present } from "./session";
import { onceDone } from "../testWait";

test("the menu says who is where beside every page but Circle, whose own list does", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  askAgain();
  present({ person: people.you, operator: true });
  const called = { staticData: { called: "Nora" as const } }, top = createRootRoute(called), frame = createRoute({ ...called, getParentRoute: () => top, id: "frame", component: Frame });
  const page = (path: string) => createRoute({ ...called, getParentRoute: () => frame, path, component: () => <p>{path}</p> });
  const router = createRouter({ routeTree: top.addChildren([frame.addChildren([page("/"), page("/circle")])]), history: createMemoryHistory() });
  const box = document.body.appendChild(document.createElement("div")), root = createRoot(box);
  await act(async () => { await router.load(); root.render(<QueryClientProvider client={newCache()}><RouterProvider router={router as never} /></QueryClientProvider>); });
  const menu = () => box.querySelector(".rail")!.textContent!;
  const now = (there: boolean) => vi.waitFor(() => onceDone(() => expect([menu().includes("Theo"), !!box.querySelector(".now")]).toEqual([there, there])), 5_000);
  await now(true);
  await act(async () => { await router.navigate({ to: "/circle" as never }); });
  await now(false);
  expect(menu()).toContain("Circle");
  await act(async () => { await router.navigate({ to: "/" as never }); });
  await now(true);
  await act(async () => root.unmount());
});
