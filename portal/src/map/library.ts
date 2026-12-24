import { addProtocol, AJAXError, setWorkerUrl } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { PMTiles, Protocol, ResolvedValueCache } from "pmtiles";
import { CITY } from "./paper";
import { pieces } from "./pieces";

// A bundler moves the library away from its worker, so the worker is named where the build put it.
setWorkerUrl(workerUrl);

/** The city's tiles, one file on the portal's own origin, shared by the map and the shadows.
    The library's usual cache keeps a failed read for good; this one keeps only what arrived. */
export const tiles = new PMTiles(pieces(CITY), new ResolvedValueCache());
const protocol = new Protocol({ errorOnMissingTile: true });
protocol.add(tiles);
/** Past the detailed area there is only the world's outline. A tile that is not there says so, and the map draws the coarser one. */
addProtocol("pmtiles", (request, stop) => (protocol.tile(request, stop) as Promise<{ data: ArrayBuffer }>).catch((e: Error) => {
  throw e.message === "Tile not found." ? new AJAXError(404, e.message, request.url, new Blob()) : e;
}));

export { extent, type Extent } from "./extent";
export * from "maplibre-gl";
