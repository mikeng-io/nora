import { DARK, LIGHT, layers, type Flavor } from "@protomaps/basemaps";
import { Map as MapLibre, addProtocol, setWorkerUrl, type StyleSpecification } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { Protocol } from "pmtiles";
import { theme } from "../shell/theme";
import { UNIT_METRES, toLngLat, toUnits } from "./sampleCity";

/** What the map engine asks of the streets drawn under it. */
export type Basemap = {
  /** Move to the engine's camera: a point in engine units and pixels per unit. */
  view(x: number, y: number, k: number): void;
  /** Hear the camera a person moves by hand; `moving` is false once they let go. */
  onUser(cb: (x: number, y: number, k: number, moving: boolean) => void): void;
  destroy(): void;
};

/** Metres around the earth at the equator, as Web Mercator's tiles measure them. */
const EARTH = 40075016.686;
const TILE = 512;
const ATTRIBUTION = '<a href="https://protomaps.com">Protomaps</a> © <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>';

let registered = false;
function register() {
  if (registered) return;
  // A bundler moves the library away from its worker, so the worker is named where the build put it.
  setWorkerUrl(workerUrl);
  addProtocol("pmtiles", new Protocol().tile);
  registered = true;
}

/** Protomaps' flavours in the portal's paper and night colours, without shop and venue icons. */
function flavor(dark: boolean): Flavor {
  const base = dark ? DARK : LIGHT;
  const paper = dark
    ? { background: "#11131B", earth: "#1A1E29", water: "#11131B", park_a: "#1B2629", park_b: "#1B2629", wood_a: "#1B2629", wood_b: "#1B2629", minor_a: "#2D344B", minor_b: "#2D344B" }
    : { background: "#E6E2D8", earth: "#FAF9F4", water: "#E6E2D8", park_a: "#EEF0E4", park_b: "#EEF0E4", wood_a: "#EEF0E4", wood_b: "#EEF0E4", minor_a: "#FFFFFF", minor_b: "#FFFFFF" };
  return { ...base, ...paper, pois: undefined };
}

/** Labels the people and places on top would collide with: the city's own name, house numbers, road signs. */
const CROWDED = new Set(["places_locality", "places_region", "places_country", "address_label", "roads_oneway", "roads_shields"]);

/** The small map is a glance, so it draws streets and water and no words. */
function style(dark: boolean, words: boolean): StyleSpecification {
  const here = location.origin;
  return {
    version: 8,
    glyphs: `${here}/basemap/fonts/{fontstack}/{range}.pbf`,
    sprite: `${here}/basemap/sprites/${dark ? "dark" : "light"}`,
    sources: {
      streets: { type: "vector", url: `pmtiles://${here}/basemap/hongkong.pmtiles`, attribution: ATTRIBUTION },
    },
    layers: layers("streets", flavor(dark), { lang: "en" }).filter((l) => (words ? !CROWDED.has(l.id) : l.type !== "symbol")),
  };
}

const night = matchMedia("(prefers-color-scheme: dark)");
const isDark = () => (theme.get() === "auto" ? night.matches : theme.get() === "dark");

const zoomOf = (k: number, lat: number) => Math.log2((k * EARTH * Math.cos((lat * Math.PI) / 180)) / (TILE * UNIT_METRES));
const kOf = (zoom: number, lat: number) => (2 ** zoom * TILE * UNIT_METRES) / (EARTH * Math.cos((lat * Math.PI) / 180));

/**
 * The streets of Hong Kong under the map engine, from tiles, fonts and icons the portal
 * serves itself. The engine owns the camera; the basemap follows it, and hands back the
 * camera a person drags or zooms to.
 */
export function mountBasemap(container: HTMLElement, { interactive }: { interactive: boolean }): Basemap {
  register();
  let dark = isDark();
  const map = new MapLibre({
    container,
    style: style(dark, interactive),
    interactive,
    attributionControl: { compact: true },
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
    minZoom: 10,
    maxZoom: 18,
    fadeDuration: 0,
  });
  map.touchZoomRotate?.disableRotation();
  // The small map keeps its credit behind the info button, folded, so the glance stays a glance.
  if (!interactive) map.once("load", () => container.querySelector(".maplibregl-compact-show")?.classList.remove("maplibregl-compact-show"));

  const restyle = () => {
    const next = isDark();
    if (next === dark) return;
    dark = next;
    map.setStyle(style(dark, interactive));
  };
  const stopTheme = theme.subscribe(restyle);
  night.addEventListener("change", restyle);

  let last = "";
  let byHand = false;
  const camera = () => {
    const c = map.getCenter();
    const [x, y] = toUnits([c.lng, c.lat]);
    return [x, y, kOf(map.getZoom(), c.lat)] as const;
  };

  return {
    view(x, y, k) {
      if (byHand) return;
      const [lng, lat] = toLngLat([x, y]);
      const zoom = zoomOf(k, lat);
      const key = `${lng.toFixed(7)},${lat.toFixed(7)},${zoom.toFixed(4)}`;
      if (key === last) return;
      last = key;
      map.jumpTo({ center: [lng, lat], zoom });
    },
    onUser(cb) {
      map.on("movestart", (e) => {
        if (e.originalEvent) byHand = true;
      });
      map.on("move", () => {
        if (byHand) cb(...camera(), true);
      });
      map.on("moveend", () => {
        if (!byHand) return;
        byHand = false;
        last = "";
        cb(...camera(), false);
      });
    },
    destroy() {
      stopTheme();
      night.removeEventListener("change", restyle);
      map.remove();
    },
  };
}
