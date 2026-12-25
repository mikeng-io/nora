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
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.resetModules();
});

/** The whole portal, over the sample or over Nora, who tells of these features; null is an installation that cannot be read, "late" one that does not answer. */
async function open(data: "sample" | "api", features?: readonly string[] | null | "late") {
  vi.stubEnv("VITE_NORA_DATA", data);
  vi.resetModules();
  const [{ router }, { newCache }, { sampleFetch }, { session }, { jump }] = await Promise.all([import("../router"), import("../api/cache"), import("../api/sample/fetch"), import("../shell/session"), import("../shell/Jump")]);
  let told = features, held = 0;
  if (data === "api") vi.stubGlobal("fetch", async (asked: Request) => {
    const answer = await sampleFetch(asked);
    if (!asked.url.endsWith("/v1/system/installations")) return answer;
    if (told === "late") { held++; return new Promise<Response>(() => {}); }
    if (told === null) return new Response(JSON.stringify({ error: "unavailable" }), { status: 503 });
    const said = await answer.json();
    said.payload.items[0].features = told;
    return new Response(JSON.stringify(said), { headers: { "Content-Type": "application/json" } });
  });
  session.set({ ...session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  const client = newCache();
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>));
  return { jump, client, held: () => held, tells: (now: readonly string[] | "late") => { told = now; }, go: (to: string) => act(async () => void (await router.navigate({ to: to as never }))) };
}
const heads = (within: string) => [...box.querySelectorAll(`${within} h2`)].map((h) => h.textContent);
const found = () => [...document.querySelectorAll(".jump li .jn")].map((n) => n.textContent);
async function look(words: string) {
  const field = document.querySelector<HTMLInputElement>(".jump input")!;
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, words); field.dispatchEvent(new Event("input", { bubbles: true })); });
}

/** What comes upon the gallery on the map's page, on somebody's, in «Go to» and at its own address. */
async function comesUpon({ jump, client, go }: Awaited<ReturnType<typeof open>>, there: boolean) {
  await go("/circle");
  await vi.waitFor(() => onceDone(() => expect([client.isFetching(), heads(".panel").length > 1, heads(".panel").includes("Pictures")]).toEqual([0, true, there])), SLOW);
  await go("/people/person-theo");
  await vi.waitFor(() => onceDone(() => expect([heads("main").includes("Rooms you share"), heads("main").includes("Pictures")]).toEqual([true, there])), SLOW);
  await act(async () => jump.set(true));
  await look("pictures");
  await vi.waitFor(() => onceDone(() => expect([found().length > 0, found().includes("Pictures")]).toEqual([true, there])), SLOW);
  await act(async () => jump.set(false));
  await go("/pictures");
  await vi.waitFor(() => onceDone(() => expect([box.querySelector("main h1")?.textContent, box.querySelectorAll("main").length]).toEqual([there ? "Pictures" : "There is no page here", 1])), SLOW);
}

test("over the sample the gallery can be come upon", async () => comesUpon(await open("sample"), true), 60_000);

test.each([["is switched on", ["gallery"], true], ["is switched off, or its record cannot be read", [], false], ["is told by a Nora that knows no features", undefined, false]] as const)("over Nora, where the gallery %s", async (_, features, there) => comesUpon(await open("api", features), there), 60_000);

test("where nothing can be told of the installation there is no gallery, nor while it is asked again", async () => {
  // Only what is done again and again goes by this clock.
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const over = await open("api", null);
  await comesUpon(over, false);
  over.tells("late");
  await act(async () => { vi.advanceTimersByTime(60_000); });
  await vi.waitFor(() => onceDone(() => expect(over.held()).toBe(1)), SLOW);
  expect(box.querySelector("main h1")?.textContent).toBe("There is no page here");
}, 60_000);

test("an app that is open already follows the switch within a minute, on the very page and with nobody loading it anew", async () => {
  // Only what is done again and again goes by this clock.
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const { go, tells } = await open("api", []);
  await go("/pictures");
  const says = (title: string) => vi.waitFor(() => onceDone(() => expect(box.querySelector("main h1")?.textContent).toBe(title)), SLOW);
  await says("There is no page here");
  for (const [features, title] of [[["gallery"], "Pictures"], [[], "There is no page here"]] as const) {
    tells(features);
    await act(async () => { vi.advanceTimersByTime(60_000); });
    await says(title);
  }
}, 60_000);
