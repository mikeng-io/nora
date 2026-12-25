import type { StyleSpecification } from "maplibre-gl";
import { inLanguage } from "../i18n";
import { BASEMAP, type Extent } from "./extent";

/** The city's tiles, all in one file. */
export const CITY = `${BASEMAP}/city.bin`;

/** The city in Nora's own paper and night colours (docs/design/appearance/colour.md). */
const DAY = {
  sea: "#DEDACF", land: "#FAF9F4", green: "#ECEEE0", street: "#E3DED2", main: "#D8D1C3", rail: "#BFB6A5",
  block: "#FDF9F1", low: "#F3EEE4", word: "#6B6253", lit: "#324575", sea2: "#908572", halo: "#FAF9F4",
  slope: "#A79C88", crest: "#FFFFFF", shade: "#DFDAD0", haze: "#F4F1EA",
};
const NIGHT: typeof DAY = {
  sea: "#0D0E12", land: "#171A23", green: "#17201F", street: "#262C3E", main: "#2D344B", rail: "#4C597F",
  block: "#2A3146", low: "#202533", word: "#9AA5BE", lit: "#A1B7E8", sea2: "#525B6C", halo: "#11131B",
  slope: "#05060A", crest: "#2D344B", shade: "#0B0D12", haze: "#121417",
};
const NOTHING = { type: "FeatureCollection" as const, features: [] };
export const paperOf = (dark: boolean) => (dark ? NIGHT : DAY);

const HILLS = 'Hills: <a href="https://github.com/tilezen/joerd/blob/master/docs/attribution.md">Mapzen terrain tiles</a>';
const CREDIT = '<a href="https://protomaps.com">Protomaps</a> © <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>';
/** A name in the reader's language, and with the other one beneath it, as the city's own signs have both. */
const names = inLanguage((l) => {
  const hers = ["get", `name:${l === "zh-Hans" ? "zh-Hans" : "zh-Hant"}`], english = ["get", "name:en"], local = ["get", "name"];
  const [first, second] = l === "en" ? [english, hers] : [hers, english];
  const one = ["coalesce", first, local];
  return { one: one as never, both: ["format", one, {}, "\n", {}, ["coalesce", second, ""], { "font-scale": 0.9 }] as never };
});
const SURFACE_RAIL = ["all", ["==", ["get", "kind"], "rail"], ["!", ["to-boolean", ["get", "is_tunnel"]]]] as never;
const width = (a: number, b: number, c: number) => ["interpolate", ["exponential", 1.7], ["zoom"], 11, a, 14, b, 17, c] as never;

/** A block's height in metres: most are not mapped, and a few are typed kilometres high by mistake. */
export const LOW = 14;
export const TALLEST = 900;
const HEIGHT = ["case", [">", ["coalesce", ["get", "height"], LOW], TALLEST], LOW, ["coalesce", ["get", "height"], LOW]];

/** The hills' heights. The ground and its shading each read them on their own, as the map library asks. */
const dem = (reach: Extent) => ({
  type: "raster-dem" as const, tiles: [`${BASEMAP}/terrain/{z}/{x}/{y}.png`], encoding: "terrarium" as const,
  tileSize: 256, minzoom: 9, maxzoom: 13, bounds: reach, attribution: HILLS,
});


export type StyleOptions = { dark: boolean; words: boolean; reach: Extent };

/** The whole map style, from tiles, terrain and fonts the portal serves itself. */
export function cityStyle({ dark, words, reach }: StyleOptions): StyleSpecification {
  const c = paperOf(dark);
  const label = (size: number) => ({ "text-font": ["Noto Sans Medium"], "text-size": size, "text-max-width": 7, "text-padding": 6 });
  const ink = { "text-color": c.word, "text-halo-color": c.halo, "text-halo-width": 1.4 };
  return {
    version: 8,
    glyphs: `${BASEMAP}/fonts/{fontstack}/{range}.bin`,
    transition: { duration: 320, delay: 0 },
    light: { anchor: "map", color: "#FFFFFF", intensity: dark ? 0.25 : 0.32, position: [1.4, 210, 40] },
    sky: { "sky-color": c.haze, "horizon-color": c.haze, "fog-color": c.haze, "sky-horizon-blend": 1, "horizon-fog-blend": 1, "fog-ground-blend": 0.75 },
    sources: {
      city: { type: "vector", url: `pmtiles://${CITY}`, attribution: CREDIT },
      hills: dem(reach),
      slopes: dem(reach),
      ring: { type: "geojson", data: NOTHING },
    },
    layers: [
      { id: "sea", type: "background", paint: { "background-color": c.sea } },
      { id: "land", type: "fill", source: "city", "source-layer": "earth", filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": c.land } },
      {
        id: "green", type: "fill", source: "city", "source-layer": "landuse",
        filter: ["in", ["get", "kind"], ["literal", ["park", "forest", "wood", "nature_reserve", "garden", "grass", "golf_course", "cemetery", "national_park", "protected_area", "recreation_ground", "scrub", "grassland"]]],
        paint: { "fill-color": c.green },
      },
      {
        id: "relief", type: "hillshade", source: "slopes",
        paint: { "hillshade-exaggeration": dark ? 0.5 : 0.42, "hillshade-shadow-color": c.slope, "hillshade-highlight-color": c.crest, "hillshade-accent-color": c.slope, "hillshade-illumination-direction": 300 },
      },
      { id: "water", type: "fill", source: "city", "source-layer": "water", filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": c.sea } },
      { id: "borders", type: "line", source: "city", "source-layer": "boundaries", maxzoom: 11, paint: { "line-color": c.rail, "line-width": 1, "line-dasharray": [3, 2] } },
      {
        id: "lanes", type: "line", source: "city", "source-layer": "roads", minzoom: 13,
        filter: ["in", ["get", "kind"], ["literal", ["minor_road", "path", "other"]]],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": c.street, "line-width": width(0.2, 1.1, 7) },
      },
      {
        id: "streets", type: "line", source: "city", "source-layer": "roads",
        filter: ["in", ["get", "kind"], ["literal", ["major_road", "highway"]]],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": c.main, "line-width": width(0.8, 2.6, 13) },
      },
      { id: "rail", type: "line", source: "city", "source-layer": "roads", minzoom: 13, filter: SURFACE_RAIL, paint: { "line-color": c.rail, "line-width": 1, "line-dasharray": [3, 3] } },
      { id: "ring", type: "fill", source: "ring", paint: { "fill-color": ["case", ["get", "lit"], c.lit, c.word], "fill-opacity": ["interpolate", ["linear"], ["zoom"], 13.5, ["case", ["get", "lit"], 0.22, 0.1], 15.5, ["case", ["get", "lit"], 0.07, 0.04]] } },
      { id: "ring-edge", type: "line", source: "ring", paint: { "line-color": ["case", ["get", "lit"], c.lit, c.word], "line-width": 1, "line-opacity": ["interpolate", ["linear"], ["zoom"], 13.5, 0.8, 15.5, 0.45] } },
      {
        id: "blocks", type: "fill-extrusion", source: "city", "source-layer": "buildings", minzoom: 12.5,
        filter: ["!=", ["get", "kind"], "address"],
        paint: {
          "fill-extrusion-color": ["interpolate", ["linear"], ["coalesce", ["get", "height"], 0], 0, c.low, 40, c.block],
          "fill-extrusion-height": ["interpolate", ["linear"], ["zoom"], 12.5, 0, 13.4, HEIGHT],
          "fill-extrusion-base": ["interpolate", ["linear"], ["zoom"], 12.5, 0, 13.4, ["coalesce", ["get", "min_height"], 0]],
          "fill-extrusion-opacity": 1,
          "fill-extrusion-vertical-gradient": true,
        },
      },
      ...(words ? [
        { id: "street-names", type: "symbol" as const, source: "city", "source-layer": "roads", minzoom: 15, filter: ["==", ["get", "kind"], "major_road"] as never, layout: { "symbol-placement": "line" as const, "text-field": names().one, ...label(11) }, paint: ink },
        { id: "water-names", type: "symbol" as const, source: "city", "source-layer": "water", minzoom: 11, filter: ["in", ["get", "kind"], ["literal", ["ocean", "sea", "bay", "strait", "fjord", "reservoir"]]] as never, layout: { "text-field": names().both, ...label(12), "text-font": ["Noto Sans Italic"] }, paint: { ...ink, "text-color": c.sea2, "text-halo-width": 0 } },
        { id: "places", type: "symbol" as const, source: "city", "source-layer": "places", minzoom: 12, filter: ["in", ["get", "kind"], ["literal", ["neighbourhood", "macrohood"]]] as never, layout: { "text-field": names().both, ...label(12) }, paint: ink },
        { id: "towns", type: "symbol" as const, source: "city", "source-layer": "places", maxzoom: 12.5, filter: ["any", ["in", ["get", "kind"], ["literal", ["country", "region"]]], ["in", ["get", "kind_detail"], ["literal", ["city", "town"]]]] as never, layout: { "text-field": names().one, ...label(12), "symbol-sort-key": ["-", 0, ["coalesce", ["get", "population_rank"], 0]] as never }, paint: ink },
      ] : []),
    ],
  } as StyleSpecification;
}
