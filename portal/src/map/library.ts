import { addProtocol, setWorkerUrl } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { PMTiles, Protocol } from "pmtiles";

// A bundler moves the library away from its worker, so the worker is named where the build put it.
setWorkerUrl(workerUrl);

/** The city's tiles, one file on the portal's own origin, shared by the map and the shadows. */
export const tiles = new PMTiles(`${location.origin}/basemap/city.pmtiles`);
const protocol = new Protocol();
protocol.add(tiles);
addProtocol("pmtiles", protocol.tile);

/** West, south, east, north. */
export type Extent = [number, number, number, number];
/** How far the tiles reach, as the file itself says, so another city is only another file. */
export async function extent(): Promise<Extent> {
  const h = await tiles.getHeader();
  return [h.minLon, h.minLat, h.maxLon, h.maxLat];
}

export * from "maplibre-gl";
