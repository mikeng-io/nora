import { addProtocol, AJAXError, setWorkerUrl } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { PMTiles, Protocol, ResolvedValueCache } from "pmtiles";

// A bundler moves the library away from its worker, so the worker is named where the build put it.
setWorkerUrl(workerUrl);

/** The city's tiles, one file on the portal's own origin, shared by the map and the shadows.
    The library's usual cache keeps a failed read for good; this one keeps only what arrived. */
export const tiles = new PMTiles(`${location.origin}/basemap/city.pmtiles`, new ResolvedValueCache());
const protocol = new Protocol({ errorOnMissingTile: true });
protocol.add(tiles);
/** Past the detailed area there is only the world's outline. A tile that is not there says so, and the map draws the coarser one. */
addProtocol("pmtiles", (request, stop) => (protocol.tile(request, stop) as Promise<{ data: ArrayBuffer }>).catch((e: Error) => {
  throw e.message === "Tile not found." ? new AJAXError(404, e.message, request.url, new Blob()) : e;
}));

/** West, south, east, north. */
export type Extent = [number, number, number, number];
let area: Promise<Extent> | undefined;
/** Where the map has streets, buildings and hills, as written when its tiles were fetched. */
export function extent(): Promise<Extent> {
  area ??= fetch("/basemap/area.json").then((r) => r.json() as Promise<{ detail: Extent }>).then((a) => a.detail);
  area.catch(() => { area = undefined; });
  return area;
}

export * from "maplibre-gl";
