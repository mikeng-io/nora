/** West, south, east, north. */
export type Extent = [number, number, number, number];
let area: Promise<Extent> | undefined;
/** Where the map has streets, buildings and hills, as written when its tiles were fetched. */
export function extent(): Promise<Extent> {
  area ??= fetch("/basemap/area.json").then((r) => r.json() as Promise<{ detail: Extent }>).then((a) => a.detail);
  area.catch(() => { area = undefined; });
  return area;
}
