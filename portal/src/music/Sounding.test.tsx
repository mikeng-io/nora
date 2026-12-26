import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn(), useRouter: () => ({ preloadRoute: () => {} }) }));
vi.mock("./speaker", async (real) => ({ ...(await real<typeof import("./speaker")>()), press: vi.fn() }));

import { Places } from "../shell/Places";
import { SoundKey, SoundMark } from "./Sounding";
import { here, local, press } from "./speaker";

let root: Root, at: HTMLElement;
const entry = { id: "e", song: "s", title: "Sounding Here", artist: null, seconds: 60, picture: "none", added_by: null };
const show = (page: React.ReactNode) => act(async () => root.render(<QueryClientProvider client={new QueryClient()}>{page}</QueryClientProvider>));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  at = document.body.appendChild(document.createElement("div"));
  root = createRoot(at);
});
afterEach(async () => { await act(async () => root.unmount()); at.remove(); here.set(null); local.set(null); vi.unstubAllGlobals(); });

const mark = () => document.querySelector(".mus-sounds")?.getAttribute("aria-label") ?? null;
const key = () => at.querySelector<HTMLButtonElement>(".mus-key");

test("the menu says while this device sounds, and the key beside it pauses and resumes", async () => {
  await show(<><SoundMark /><SoundKey /></>);
  expect([mark(), key()]).toEqual([null, null]);
  await act(async () => { here.set("u"); local.set({ entry, paused: false }); });
  expect([mark(), key()!.getAttribute("aria-label")]).toEqual(["Playing on this device", "Pause"]);
  await act(async () => key()!.click());
  await act(async () => local.set({ entry, paused: true }));
  // Nothing sounds, and what was paused from here can be resumed from here.
  expect([mark(), key()!.getAttribute("aria-label")]).toEqual([null, "Resume"]);
  await act(async () => key()!.click());
  expect(vi.mocked(press).mock.calls).toEqual([[true], [false]]);
});

test("the Music row of the phone's menu has the mark", async () => {
  here.set("u");
  local.set({ entry, paused: false });
  await show(<Places path="/" manages={false} />);
  await act(async () => at.querySelector<HTMLButtonElement>("[aria-haspopup=menu]")!.click());
  expect([...at.ownerDocument.querySelectorAll("[role=menuitem]")].filter((r) => r.querySelector(".mus-sounds")).map((r) => r.textContent)).toEqual(["Music"]);
});
