import type { StyleSpecification } from "maplibre-gl";
import type { Extent } from "./library";

/** The city in Nora's own paper and night colours (docs/design/appearance/colour.md). */
const DAY = {
  sea: "#DEDACF", land: "#FAF9F4", green: "#ECEEE0", street: "#E3DED2", main: "#D8D1C3", rail: "#BFB6A5",
  block: "#FDF9F1", low: "#F3EEE4", word: "#6B6253", sea2: "#908572", halo: "#FAF9F4",
  slope: "#A79C88", crest: "#FFFFFF", shade: "#DFDAD0", haze: "#F4F1EA", under: "#EDE9E1", tunnel: "#FEFDFA", tunnelEdge: "#BFB6A5",
};
const NIGHT: typeof DAY = {
  sea: "#0D0E12", land: "#171A23", green: "#17201F", street: "#262C3E", main: "#2D344B", rail: "#4C597F",
  block: "#2A3146", low: "#202533", word: "#9AA5BE", sea2: "#525B6C", halo: "#11131B",
  slope: "#05060A", crest: "#2D344B", shade: "#0B0D12", haze: "#121417", under: "#0F1117", tunnel: "#262C3E", tunnelEdge: "#4C597F",
};
const NOTHING = { type: "FeatureCollection" as const, features: [] };
export const paperOf = (dark: boolean) => (dark ? NIGHT : DAY);

const HILLS = 'Hills: <a href="https://github.com/tilezen/joerd/blob/master/docs/attribution.md">Mapzen terrain tiles</a>';
const CREDIT = '<a href="https://protomaps.com">Protomaps</a> © <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>';
const EN = ["coalesce", ["get", "name:en"], ["get", "name"]] as never;
/** A place in English with its Chinese name beneath, as the city's own signs have it. */
const BOTH = ["format", EN, {}, "\n", {}, ["coalesce", ["get", "name:zh-Hant"], ["get", "name:zh"], ""], { "font-scale": 0.9 }] as never;
const SURFACE_RAIL = ["all", ["==", ["get", "kind"], "rail"], ["!", ["to-boolean", ["get", "is_tunnel"]]]] as never;
const width = (a: number, b: number, c: number) => ["interpolate", ["exponential", 1.7], ["zoom"], 11, a, 14, b, 17, c] as never;

/** A block's height in metres: most are not mapped, and a few are typed kilometres high by mistake. */
export const LOW = 14;
export const TALLEST = 900;
const HEIGHT = ["case", [">", ["coalesce", ["get", "height"], LOW], TALLEST], LOW, ["coalesce", ["get", "height"], LOW]];

/** The hills' heights. The ground and its shading each read them on their own, as the map library asks. */
const dem = (reach: Extent) => ({
  type: "raster-dem" as const, tiles: [`${location.origin}/basemap/terrain/{z}/{x}/{y}.png`], encoding: "terrarium" as const,
  tileSize: 256, minzoom: 9, maxzoom: 13, bounds: reach, attribution: HILLS,
});

const AERIAL = '<img src="/basemap/landsd.jpg" alt="" width="16" height="16"> Aerial Photograph from <a href="https://www.landsd.gov.hk">Lands Department</a>';

export type StyleOptions = { dark: boolean; words: boolean; reach: Extent };

/** The whole map style, from tiles, terrain and fonts the portal serves itself. */
export function cityStyle({ dark, words, reach }: StyleOptions): StyleSpecification {
  const c = paperOf(dark);
  const here = location.origin;
  const label = (size: number) => ({ "text-font": ["Noto Sans Medium"], "text-size": size, "text-max-width": 7, "text-padding": 6 });
  const ink = { "text-color": c.word, "text-halo-color": c.halo, "text-halo-width": 1.4 };
  return {
    version: 8,
    glyphs: `${here}/basemap/fonts/{fontstack}/{range}.pbf`,
    transition: { duration: 320, delay: 0 },
    light: { anchor: "map", color: "#FFFFFF", intensity: dark ? 0.25 : 0.32, position: [1.4, 210, 40] },
    sky: { "sky-color": c.haze, "horizon-color": c.haze, "fog-color": c.haze, "sky-horizon-blend": 1, "horizon-fog-blend": 1, "fog-ground-blend": 0.75 },
    sources: {
      city: { type: "vector", url: `pmtiles://${here}/basemap/city.pmtiles`, attribution: CREDIT },
      hills: dem(reach),
      slopes: dem(reach),
      ...(words && { photo: { type: "raster" as const, tiles: [`${here}/basemap/aerial/{z}/{x}/{y}.png`], tileSize: 256, maxzoom: 19, attribution: AERIAL } }),
      rail: { type: "geojson", data: NOTHING },
      stations: { type: "geojson", data: NOTHING },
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
      ...(words ? [{ id: "photo", type: "raster" as const, source: "photo", layout: { visibility: "none" as const }, paint: { "raster-fade-duration": 160 } }] : []),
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
      { id: "tunnel-edge", type: "line", source: "rail", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": c.tunnelEdge, "line-width": 12, "line-opacity": 0 } },
      { id: "tunnel", type: "line", source: "rail", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": c.tunnel, "line-width": 9, "line-opacity": 0 } },
      { id: "ring", type: "fill", source: "ring", paint: { "fill-color": c.word, "fill-opacity": 0.12 } },
      { id: "ring-edge", type: "line", source: "ring", paint: { "line-color": c.word, "line-width": 1.5 } },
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
        { id: "street-names", type: "symbol" as const, source: "city", "source-layer": "roads", minzoom: 15, filter: ["==", ["get", "kind"], "major_road"] as never, layout: { "symbol-placement": "line" as const, "text-field": EN, ...label(11) }, paint: ink },
        { id: "water-names", type: "symbol" as const, source: "city", "source-layer": "water", minzoom: 11, filter: ["in", ["get", "kind"], ["literal", ["ocean", "sea", "bay", "strait", "fjord", "reservoir"]]] as never, layout: { "text-field": BOTH, ...label(12), "text-font": ["Noto Sans Italic"] }, paint: { ...ink, "text-color": c.sea2, "text-halo-width": 0 } },
        { id: "places", type: "symbol" as const, source: "city", "source-layer": "places", minzoom: 12, filter: ["in", ["get", "kind"], ["literal", ["neighbourhood", "macrohood"]]] as never, layout: { "text-field": BOTH, ...label(12) }, paint: ink },
        { id: "towns", type: "symbol" as const, source: "city", "source-layer": "places", maxzoom: 12.5, filter: ["any", ["in", ["get", "kind"], ["literal", ["country", "region"]]], ["in", ["get", "kind_detail"], ["literal", ["city", "town"]]]] as never, layout: { "text-field": EN, ...label(12), "symbol-sort-key": ["-", 0, ["coalesce", ["get", "population_rank"], 0]] as never }, paint: ink },
        { id: "stations", type: "circle" as const, source: "stations", paint: { "circle-radius": 6, "circle-color": c.tunnel, "circle-stroke-color": c.word, "circle-stroke-width": 2, "circle-opacity": 0, "circle-stroke-opacity": 0 } },
        { id: "station-names", type: "symbol" as const, source: "stations", layout: { "text-field": ["get", "name"] as never, ...label(13), "text-offset": [0, 1.2] as [number, number], "text-anchor": "top" as const }, paint: { ...ink, "text-opacity": 0 } },
      ] : []),
    ],
  } as StyleSpecification;
}
