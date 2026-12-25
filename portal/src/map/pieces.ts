// The city's tiles are pieces of one large file. The browser's own cache hands out one piece of a file at a time, and Safari's keeps none,
// so pieces go past it and each is kept on the device by itself. The file is named after what is in it, so none is ever old.
import type { Source } from "pmtiles";

const KEPT = "map-";
/** What the page asked of the map before the app was there (asker.js in the head of the built page). */
const early = globalThis as { noraMap?: Promise<Response> | undefined };
/** How far that first piece goes, which is what the tiles' reader asks for first. */
const FIRST = 16_384;

/** Lets go of what is kept of every map but this one; of all when somebody signs out, since it shows where they looked. A browser may have no such store, or refuse it. */
export async function forgetMaps(but?: string) {
  try { for (const name of await caches.keys()) if (name.startsWith(KEPT) && name !== but) await caches.delete(name); } catch { /* nothing is kept */ }
}
async function store(url: string): Promise<Cache | null> {
  await forgetMaps(KEPT + url);
  try { return await caches.open(KEPT + url); } catch { return null; }
}

export function pieces(url: string): Source {
  let kept: Promise<Cache | null> | undefined;
  const going = new Map<string, Promise<ArrayBuffer>>();
  async function get(name: string, offset: number, length: number, signal?: AbortSignal) {
    const cache = await (kept ??= store(url)), held = await cache?.match(name).catch(() => undefined);
    if (held) return held.arrayBuffer();
    const ask = () => fetch(url, { cache: "no-store", headers: { range: `bytes=${offset}-${offset + length - 1}` }, signal: signal ?? null });
    const first = offset === 0 && length === FIRST ? early.noraMap : undefined;
    if (first) early.noraMap = undefined;
    const answer = await (first?.catch(ask) ?? ask());
    if (answer.status !== 206) throw new Error(`the map answered ${answer.status}`);
    const data = await answer.arrayBuffer();
    void cache?.put(name, new Response(data)).catch(() => {});
    return data;
  }
  return {
    getKey: () => url,
    async getBytes(offset, length, signal) {
      const name = `${url}?${offset}-${length}`, mine = () => get(name, offset, length, signal);
      // The map and its shadows want the same piece at once. Who asked first may give up on it, and then the other asks.
      const got = going.get(name)?.catch(mine) ?? mine();
      going.set(name, got);
      try { return { data: await got }; } finally { if (going.get(name) === got) going.delete(name); }
    },
  };
}
