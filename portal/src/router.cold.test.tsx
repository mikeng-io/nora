// The app opened at an address, by itself in this file: a router that another test used before has a page already.
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, onTestFinished, test, vi } from "vitest";
import { newCache } from "./api/cache";
import { talk } from "./conversation/state";
import { router } from "./router";
import { onceDone } from "./testWait";

test("opened at an old address that asks for the conversation, the app leads on and opens it", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  const box = document.body.appendChild(document.createElement("div")), root = createRoot(box);
  onTestFinished(async () => { await act(async () => root.unmount()); document.body.replaceChildren(); vi.unstubAllGlobals(); });
  router.history.push("/zh-Hant/status?talk");
  await act(async () => root.render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await vi.waitFor(() => onceDone(() => expect([location.pathname + location.search, talk.open.get(), box.querySelector("main h1")?.textContent]).toEqual(["/health", true, "Health"])), { timeout: 10_000 });
}, 60_000);
