import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { pieces } from "./pieces";

const CITY = `${location.origin}/basemap/1a2b/city.bin`;
let stores: Map<string, Map<string, Response>>;
const asks = vi.fn(async (_: string, { headers }: { headers: { range: string } }) => new Response(headers.range, { status: 206 }));
const read = async (from: number, length: number, source = pieces(CITY), signal?: AbortSignal) => new TextDecoder().decode((await source.getBytes(from, length, signal)).data);

beforeEach(() => {
  stores = new Map([["map-of-before", new Map()], ["app-1", new Map()]]);
  vi.stubGlobal("caches", {
    keys: async () => [...stores.keys()], delete: async (name: string) => stores.delete(name),
    match: async (name: string) => [...stores.values()].map((s) => s.get(name)).find(Boolean),
    open: async (name: string) => { const mine = stores.get(name) ?? new Map<string, Response>(); stores.set(name, mine); return { match: async (n: string) => mine.get(n)?.clone(), put: async (n: string, r: Response) => void mine.set(n, r) }; },
  });
  vi.stubGlobal("fetch", asks);
});
afterEach(() => { asks.mockClear(); delete (globalThis as { noraMap?: unknown }).noraMap; history.replaceState(null, "", "/"); document.head.replaceChildren(); vi.unstubAllGlobals(); });

test("a piece is asked for once and is then on the device, and what is kept of another map goes", async () => {
  expect(await read(10, 5)).toBe("bytes=10-14");
  expect(await read(10, 5)).toBe("bytes=10-14");
  expect(asks).toHaveBeenCalledTimes(1);
  expect(asks.mock.calls[0]![1]).toMatchObject({ cache: "no-store" });
  expect([...stores.keys()]).toEqual(["app-1", `map-${CITY}`]);
});

test("two who want the same piece at once share it, and where the first gives up the other asks", async () => {
  const source = pieces(CITY);
  expect(await Promise.all([read(0, 9, source), read(0, 9, source)])).toEqual(["bytes=0-8", "bytes=0-8"]);
  expect(asks).toHaveBeenCalledTimes(1);
  asks.mockRejectedValueOnce(new DOMException("", "AbortError"));
  const first = read(20, 5, source), other = read(20, 5, source);
  await expect(first).rejects.toThrow();
  expect(await other).toBe("bytes=20-24");
});

test("without a store on the device the map is read all the same, and an answer that is no piece of it is none", async () => {
  vi.stubGlobal("caches", undefined);
  expect(await read(1, 1)).toBe("bytes=1-1");
  asks.mockResolvedValueOnce(new Response("a page"));
  await expect(read(1, 1)).rejects.toThrow("200");
});

/** What stands in the head of the built page, opened at an address. */
const head = (at: string) => {
  history.replaceState(null, "", at);
  const map = { code: [["modulepreload", "script", "/assets/city-1.js"]], worker: "/assets/w.js", city: "/basemap/1a2b/city.bin" };
  new Function("MAP", readFileSync(join(import.meta.dirname, "../../mapper.js"), "utf8"))(map);
};
const ofCity = () => asks.mock.calls.filter(([url]) => url.endsWith("city.bin")).length;

test("where Circle is opened its first piece is asked for before the app is there, once, and not where the device has it", async () => {
  head("/threads/a");
  expect([asks.mock.calls.length, document.head.children.length]).toEqual([0, 0]);
  head("/circle");
  expect(document.head.querySelector("link")?.getAttribute("href")).toBe("/assets/city-1.js");
  expect(await read(0, 16_384)).toBe("bytes=0-16383");
  expect(ofCity()).toBe(1);
  head("/circle");
  expect(await read(0, 16_384)).toBe("bytes=0-16383");
  expect(ofCity()).toBe(1);
});
