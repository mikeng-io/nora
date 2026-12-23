import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { live } from "../api/changes";
import { q } from "../api/queries";
import { sampleMusic } from "../api/sample/music";
import { music, type Music } from "./data";
import MusicPage, { Played } from "./MusicPage";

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

test("what was played says how long it is, whose it is and who added it, and a press adds it again", async () => {
  const songs = [{ id: "a", title: "Paper Boats", artist: "The Low Tide", seconds: 48, added_by: { id: "theo", name: "Theo" } }, { id: "b", title: "Kettle", artist: null, seconds: 65, added_by: null }];
  vi.spyOn(music, "played").mockImplementation(((unit: string) => ({ queryKey: ["music-songs", unit], queryFn: async () => ({ payload: { items: songs } }) })) as never);
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at), add = vi.fn(async () => true);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { networkMode: "always" } } })}><Played unit="u" revision="" add={add} /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(20); });
  const told = [...at.querySelectorAll("button")].map((b) => [b.getAttribute("aria-label"), document.getElementById(b.getAttribute("aria-describedby")!)!.textContent]);
  expect(told).toEqual([["Play Paper Boats again", "The Low Tide0:48 · Theo"], ["Play Kettle again", "1:05 · Nora's pick"]]);
  await act(async () => at.querySelectorAll("button")[1]!.click());
  expect(add.mock.calls).toEqual([["b"]]);
  await act(async () => root.unmount());
  at.remove();
});

test("the song that plays, those that come next and those that were played all show their pictures", async () => {
  player = null;
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at);
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }] } } as never);
  vi.spyOn(music, "played").mockImplementation(((unit: string) => ({ queryKey: ["music-songs", unit], queryFn: async () => sampleMusic.songs() })) as never);
  await act(async () => root.render(<QueryClientProvider client={client}><MusicPage /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  const shown = (where: string) => [at.querySelectorAll(`${where} .cloth`).length, at.querySelectorAll(`${where} .pic`).length];
  // Of the two that come next in the sample, and the two played, every one has a picture.
  expect([shown(".mus-song"), shown(".strung"), shown(".shelf")]).toEqual([[1, 1], [2, 2], [2, 2]]);
  await act(async () => root.unmount());
  at.remove();
});
