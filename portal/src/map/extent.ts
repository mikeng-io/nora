/** West, south, east, north. */
export type Extent = [number, number, number, number];
/** The map this build was made with, by the name of its folder; null where there was none. */
declare const __MAP__: { at: string; detail: Extent } | null;
/** Where its files are. They are named after what is in them, so each is kept for good. */
export const BASEMAP = `${location.origin}/basemap/${__MAP__?.at}`;
/** Where the map has streets, buildings and hills, as written when its tiles were fetched. */
export async function extent(): Promise<Extent> {
  if (!__MAP__) throw new Error("built without the map");
  return __MAP__.detail;
}
/** The middle of it, where the map opens until there is somebody to look at. */
export const middleOf = ([w, s, e, n]: Extent): [number, number] => [(w + e) / 2, (s + n) / 2];
