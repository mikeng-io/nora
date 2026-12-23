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
});
