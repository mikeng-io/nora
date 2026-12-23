// What the portal offers: over the sample all that is drawn, and with Nora herself only what has something behind it.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

let box: HTMLElement, root: Root | undefined;
beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root?.unmount());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** A page as somebody signed in sees it, whose answers come from the sample in either build. */
async function open(to: string, real: boolean, search = {}) {
  if (real) {
    vi.stubEnv("VITE_NORA_DATA", "api");
    vi.stubGlobal("EventSource", class { close() {} });
    vi.stubGlobal("fetch", async (request: Request) => (await import("../api/sample/fetch")).sampleFetch(request));
  }
  const [{ router }, { newCache }, { QueryClientProvider }, { RouterProvider }] = await Promise.all([import("../router"), import("../api/cache"), import("@tanstack/react-query"), import("@tanstack/react-router")]);
  await act(async () => (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><RouterProvider router={router} /></QueryClientProvider>));
  await act(async () => void (await router.navigate({ to: to as never, search: search as never })));
}
const sees = (is: () => void) => vi.waitFor(() => act(async () => is()), { timeout: 4_000 });
const buttons = () => [...box.querySelectorAll("button")].map((b) => b.textContent);

const WAYS = ["Use a passkey", "Continue with Discord", "Continue with Telegram"];

test("the sample's sign-in asks which way", async () => {
  await open("/sign-in", false);
  await sees(() => expect(buttons()).toEqual(expect.arrayContaining(WAYS)));
  expect(box.querySelector("#acct")).toBeNull();
});

test("Nora's own sign-in begins with the one way there is, and offers no other", async () => {
  await open("/sign-in", true);
  await sees(() => expect(box.querySelector("#acct")).not.toBeNull());
  expect(buttons().filter((b) => WAYS.includes(b) || b === "Another way")).toEqual([]);
});

test("adding a passkey and notices to a device are offered only over the sample", async () => {
  const offered = async (real: boolean) => {
    await open("/you", real, { view: "control" });
    // The passkeys stand in the same card as the devices, and are drawn with it or not at all.
    await sees(() => expect(box.textContent).toContain("This device"));
    const passkey = [box.textContent!.includes("Passkeys"), buttons().includes("Add a passkey")];
    const { router } = await import("../router");
    await act(async () => void (await router.navigate({ to: "/settings" as never })));
    await sees(() => expect(box.textContent).toContain("Settings"));
    await sees(() => expect(box.querySelector("[aria-labelledby=moving]")).not.toBeNull());
    return [...passkey, !!box.querySelector("[aria-labelledby=notify]")];
  };
  expect(await offered(false)).toEqual([true, true, true]);
  await act(async () => root?.unmount());
  vi.resetModules();
  expect(await offered(true)).toEqual([false, false, false]);
});
