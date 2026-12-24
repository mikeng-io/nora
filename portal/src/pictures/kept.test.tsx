import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { onceDone } from "../testWait";

let box: HTMLElement, root: Root;
const SLOW = { timeout: 10_000 };
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  for (const seen of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(seen, class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("EventSource", class { addEventListener() {} removeEventListener() {} close() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  Element.prototype.scrollIntoView = () => {};
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.resetModules();
});

/** The whole portal, over the sample or over Nora as she answers. */
async function open(data: "sample" | "api") {
  vi.stubEnv("VITE_NORA_DATA", data);
  vi.resetModules();
  const [{ router }, { newCache }, { sampleFetch }, { session }, { jump }] = await Promise.all([import("../router"), import("../api/cache"), import("../api/sample/fetch"), import("../shell/session"), import("../shell/Jump")]);
  if (data === "api") vi.stubGlobal("fetch", (asked: Request) => sampleFetch(asked));
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = newCache();
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>));
  return { jump, client, go: (to: string) => act(async () => void (await router.navigate({ to: to as never }))) };
}
const heads = (within: string) => [...box.querySelectorAll(`${within} h2`)].map((h) => h.textContent);
const found = () => [...document.querySelectorAll(".jump li .jn")].map((n) => n.textContent);
async function look(words: string) {
  const field = document.querySelector<HTMLInputElement>(".jump input")!;
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new Event("input", { bubbles: true })); });
}

test.each([["api", false], ["sample", true]] as const)("over %s data the gallery can be come upon: %s", async (data, there) => {
  const { jump, client, go } = await open(data);
  await go("/circle");
  await vi.waitFor(() => onceDone(() => expect([client.isFetching(), heads(".panel").length > 1, heads(".panel").includes("Pictures")]).toEqual([0, true, there])), SLOW);
  await act(async () => jump.set(true));
  await look("pictures");
  await vi.waitFor(() => onceDone(() => expect([found().length > 0, found().includes("Pictures")]).toEqual([true, there])), SLOW);
  await act(async () => jump.set(false));
  await go("/pictures");
  await vi.waitFor(() => onceDone(() => expect([box.querySelector("main h1")?.textContent, box.querySelectorAll("main").length]).toEqual([there ? "Pictures" : "There is no page here", 1])), SLOW);
}, 60_000);
