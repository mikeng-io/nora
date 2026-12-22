import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { live } from "../api/changes";
import { q } from "../api/queries";
import { sampleMusic } from "../api/sample/music";
import { music, type Music } from "./data";
import MusicPage from "./MusicPage";

vi.mock("./Dance", () => ({ Dance: () => null }));

let player: Music["player"];
const list = vi.fn(async () => {
  const read = sampleMusic.lists("u");
  return { ...read, payload: { ...read.payload.items[0]!, player } };
});
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  list.mockClear();
  vi.spyOn(music, "list").mockImplementation(((unit: string) => ({ queryKey: ["music", unit], queryFn: list })) as never);
  live.set(true);
});
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); live.set(false); });

/** How often the page reads the list again in twelve seconds, once it has opened. */
async function reads() {
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at);
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }] } } as never);
  await act(async () => root.render(<QueryClientProvider client={client}><MusicPage /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
  list.mockClear();
  await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
  await act(async () => root.unmount());
  at.remove();
  return list.mock.calls.length;
}

test("with notices the list is read again only while a device plays, because nothing tells of one that falls quiet", async () => {
  player = null;
  expect(await reads()).toBe(0);
  player = { person: { id: "theo", name: "Theo" }, quiet: false, id: "p" } as unknown as Music["player"];
  expect(await reads()).toBe(1);
}, 20_000);
