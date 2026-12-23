// The city as one object the pages drive: a camera that eases to where it is asked to look,
// the sun, the routes, and the way down to the railway.
import type { GeoJSONSource } from "maplibre-gl";
import type { LngLat } from "../api/proposed";
import type { Ground } from "../circle/ground";
import { cameraFor, lngLat, merc, type Camera, type Insets } from "./frame";
import { hex } from "./gl";
import { middleOf } from "./extent";
import { AttributionControl, extent, Map as LibreMap, type Extent } from "./library";
import { cityStyle, paperOf } from "./paper";
import { Routes, type Route } from "./routes";
import { Shade } from "./shade";
import { daylight, sunAt } from "./sun";
import { watch } from "../thread/pace";

const mix = (a: number, b: number, u: number) => a + (b - a) * u;

const TILT = 56;
const TURN = -18;

export class City {
  readonly map: LibreMap;
  private camera: Camera;
  private aim: Camera | null = null;
  private room: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
  private padding: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
  private shade = new Shade();
  private routes = new Routes();
  private ready = false;
  private queue: (() => void)[] = [];
  private under = false;
  private hills = true;
  private sunAzimuth = NaN;
  private slow = 0;
  private still: boolean;
  private credit: number;

  /** The installation's own city, once it is known how far its streets reach. `named` is what a screen reader calls the map. */
  static async open(el: HTMLElement, dark: boolean, ground: Ground, named: string, onHands: () => void) {
    const reach = await extent();
    return new City(el, middleOf(reach), reach, dark, ground, named, onHands);
  }

  private constructor(el: HTMLElement, private centre: LngLat, private reach: Extent, private dark: boolean, private ground: Ground, named: string, onHands: () => void) {
    this.camera = { ...merc(centre), zoom: 11.5, ...this.stance() };
    this.still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.map = new LibreMap({
      container: el,
      style: cityStyle({ dark, words: true, reach }),
      center: centre, zoom: this.camera.zoom, pitch: this.camera.pitch, bearing: this.camera.bearing,
      maxPitch: 68, minZoom: 1.5, maxZoom: 18.5,
      locale: { "Map.Title": named }, attributionControl: false, fadeDuration: this.still ? 0 : 160,
      canvasContextAttributes: { antialias: true },
    });
    this.map.addControl(new AttributionControl({ compact: true }), "top-right");
    // The credit has been up long enough to read; its mark opens it again.
    this.credit = window.setTimeout(() => el.querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show"), 6000);
    this.map.touchZoomRotate.enable();
    this.turning();
    const hands = (e: { originalEvent?: unknown }) => {
      if (!e.originalEvent) return;
      this.aim = null;
      onHands();
    };
    for (const kind of ["dragstart", "zoomstart", "rotatestart", "pitchstart"] as const) this.map.on(kind, hands);
    this.map.once("style.load", () => {
      this.map.addLayer(this.shade, "lanes");
      this.map.addLayer(this.routes, "street-names");
      this.setHills();
      this.paint();
      this.ready = true;
      for (const job of this.queue.splice(0)) job();
    });
    // A map in the hand asks the most of a device, so a slow one shows here first.
    const felt = watch();
    let last = 0;
    this.map.on("move", () => {
      const now = performance.now();
      if (!this.aim) felt(now - last);
      last = now;
    });
    this.map.on("sourcedata", (e) => {
      if (e.sourceId === "hills" && e.isSourceLoaded) this.routes.reground();
    });
  }

  /** Run once the style is there; the map answers nothing before that. */
  private when(job: () => void) {
    if (this.ready) job();
    else this.queue.push(job);
  }

  destroy() {
    clearTimeout(this.credit);
    this.map.remove();
  }

  /** The space the page's own panels cover. */
  setRoom(room: Insets) { this.room = room; }

  /** What a screen reader calls the map from here on. */
  name(named: string) { this.map.getCanvas().setAttribute("aria-label", named); }

  get held() { return this.aim !== null; }

  frame(points: LngLat[], { closest = 16, pitch = TILT, bearing = TURN } = {}) {
    if (points.length) this.go(this.over(points, closest, pitch, bearing));
  }

  /** How near the ground is once all of these are in view. */
  zoomOver(points: LngLat[]) { return this.over(points, 16).zoom; }

  private over(points: LngLat[], closest: number, pitch = TILT, bearing = TURN): Camera {
    const { clientWidth: w, clientHeight: h } = this.map.getContainer();
    const r = this.room;
    // A picture stands around its spot, so a little of what is free is left at each side, and never much of a small space.
    const margin = Math.max(30, Math.min(64, 0.08 * (w - r.left - r.right)));
    const seen = this.stance(pitch, bearing);
    return cameraFor(points, w, h, { top: r.top + margin, right: r.right + margin, bottom: r.bottom + margin, left: r.left + margin }, closest, seen.pitch, seen.bearing);
  }

  /** What the page leaves free of the map, in its own pixels. */
  get free() {
    const { clientWidth: w, clientHeight: h } = this.map.getContainer(), r = this.room;
    return { left: r.left, top: r.top, right: w - r.right, bottom: h - r.bottom };
  }

  /** Which way from the middle of the map a point lies, on the screen; null while it is near enough to be drawn where it is. */
  toward(at: LngLat): number | null {
    const c = this.read(), p = merc(at), turn = (-c.bearing * Math.PI) / 180, [dx, dy] = [p.x - c.x, p.y - c.y];
    if (Math.hypot(dx, dy) * 512 * 2 ** c.zoom < 2 * this.map.getContainer().clientHeight) return null;
    return Math.atan2(dx * Math.sin(turn) + dy * Math.cos(turn), dx * Math.cos(turn) - dy * Math.sin(turn));
  }

  /** Come near enough to the ground to choose a spot on it. */
  near() { this.follow(this.middle(), Math.max(16, this.map.getZoom())); }

  /** Keep someone in the middle while they move. */
  follow(at: LngLat, zoom?: number) {
    const now = this.aim ?? this.read();
    this.go({ ...now, ...merc(at), zoom: zoom ?? now.zoom });
  }

  /** Seen from straight above, north is up. */
  private stance(pitch = TILT, bearing = TURN) { return this.ground === "flat" ? { pitch: 0, bearing: 0 } : { pitch, bearing }; }

  private turning() {
    for (const by of [this.map.dragRotate, this.map.touchPitch]) by[this.ground === "flat" ? "disable" : "enable"]();
    this.map.touchZoomRotate[this.ground === "flat" ? "disableRotation" : "enableRotation"]();
  }

  setGround(ground: Ground) {
    if (ground === this.ground) return;
    this.ground = ground;
    this.turning();
    this.go({ ...(this.aim ?? this.read()), ...this.stance() });
    this.when(() => { this.restyle(); this.setHills(); });
  }

  /** Whether the middle of the map lies where there are no streets to show, though it is close enough to expect them. */
  get outside() {
    const { lng, lat } = this.map.getCenter();
    const [w, s, e, n] = this.reach;
    return this.map.getZoom() > 9 && (lng < w || lng > e || lat < s || lat > n);
  }

  private go(to: Camera) {
    if (!this.aim) this.camera = this.read();
    this.aim = to;
  }

  private read(): Camera {
    const c = this.map.getCenter();
    return { ...merc([c.lng, c.lat]), zoom: this.map.getZoom(), pitch: this.map.getPitch(), bearing: this.map.getBearing() };
  }

  /** Move the camera one frame closer to its aim. */
  tick(dt: number, jump = false) {
    if (!this.aim) return;
    const u = jump || this.still ? 1 : 1 - Math.exp(-dt / 190);
    const [c, a, p, r] = [this.camera, this.aim, this.padding, this.room];
    const px = 512 * 2 ** c.zoom;
    const turn = ((a.bearing - c.bearing + 540) % 360) - 180;
    const far = Math.max(Math.abs(a.x - c.x) * px, Math.abs(a.y - c.y) * px, Math.abs(a.zoom - c.zoom) * 400, Math.abs(a.pitch - c.pitch) * 8, Math.abs(turn) * 8, ...(["left", "right", "top", "bottom"] as const).map((side) => Math.abs(r[side] - p[side])));
    if (far < 0.05) return;
    this.camera = { x: mix(c.x, a.x, u), y: mix(c.y, a.y, u), zoom: mix(c.zoom, a.zoom, u), pitch: mix(c.pitch, a.pitch, u), bearing: c.bearing + turn * u };
    this.padding = { top: mix(p.top, r.top, u), right: mix(p.right, r.right, u), bottom: mix(p.bottom, r.bottom, u), left: mix(p.left, r.left, u) };
    this.map.jumpTo({ center: lngLat(this.camera.x, this.camera.y), zoom: this.camera.zoom, pitch: this.camera.pitch, bearing: this.camera.bearing, padding: this.padding });
    this.spare(dt);
  }

  /** On a device that cannot keep up, give up the shadows first and then the hills. */
  private spare(dt: number) {
    this.slow = dt > 55 ? this.slow + 1 : Math.max(0, this.slow - 2);
    if (this.slow < 40 || !this.ready) return;
    this.slow = 0;
    if (this.shade.on) (this.shade.on = false, this.shade.terrainTileRevision++);
    else if (this.hills) (this.hills = false, this.setHills());
  }

  /** The ground in the middle of what the page leaves free. */
  middle(): LngLat {
    const c = this.map.getCenter();
    return [c.lng, c.lat];
  }

  /** A wheel turned over something that lies on the map turns the map. */
  wheel(e: WheelEvent) {
    e.preventDefault();
    this.map.getCanvasContainer().dispatchEvent(new WheelEvent("wheel", e));
  }

  onPress(press: (at: LngLat) => void) { this.map.on("click", (e) => press([e.lngLat.lng, e.lngLat.lat])); }

  project(at: LngLat): [number, number] {
    const p = this.map.project(at);
    return [p.x, p.y];
  }

  setRoutes(routes: Route[]) { this.when(() => this.routes.set(routes)); }

  setRail(line: LngLat[], stations: { name: string; at: LngLat }[]) {
    this.when(() => {
      this.map.getSource<GeoJSONSource>("rail")?.setData({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: line } });
      this.map.getSource<GeoJSONSource>("stations")?.setData({
        type: "FeatureCollection",
        features: stations.map((s) => ({ type: "Feature", properties: { name: s.name }, geometry: { type: "Point", coordinates: s.at } })),
      });
    });
  }

  /** The ground a saved place covers. */
  setRing(place: { at: LngLat; radius_m: number | null } | null) {
    this.when(() => {
      const r = place?.radius_m;
      const [lng, lat] = place?.at ?? [0, 0];
      const ring = r ? Array.from({ length: 49 }, (_, i) => {
        const a = (i / 48) * 2 * Math.PI;
        return [lng + (Math.cos(a) * r) / (111_320 * Math.cos((lat * Math.PI) / 180)), lat + (Math.sin(a) * r) / 111_320];
      }) : null;
      this.map.getSource<GeoJSONSource>("ring")?.setData({
        type: "FeatureCollection",
        features: ring ? [{ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring] } }] : [],
      });
    });
  }

  /** Under the city: the ground goes flat, the buildings thin to glass and the railway shows. */
  setUnder(on: boolean) {
    if (on === this.under) return;
    this.under = on;
    this.when(() => {
      this.paint();
      this.setHills();
    });
  }

  private setHills() {
    this.map.setTerrain(this.hills && !this.under && this.ground !== "flat" ? { source: "hills", exaggeration: 1 } : null);
    this.routes.reground();
  }

  /** What the ground chosen and being under it change in the style. */
  private paint() {
    const on = this.under ? 1 : 0;
    const flat = this.ground === "flat";
    const c = paperOf(this.dark);
    this.map.setPaintProperty("blocks", "fill-extrusion-opacity", on ? 0.1 : 1);
    if (flat) for (const side of ["height", "base"] as const) this.map.setPaintProperty("blocks", `fill-extrusion-${side}`, 0);
    if (flat) this.map.setPaintProperty("blocks", "fill-extrusion-color", c.street);
    this.map.setPaintProperty("relief", "hillshade-exaggeration", (this.dark ? 0.5 : 0.42) * (1 - 0.7 * on) * (flat ? 0.5 : 1));
    for (const l of ["lanes", "streets", "rail"]) this.map.setPaintProperty(l, "line-opacity", 1 - 0.65 * on);
    this.map.setPaintProperty("green", "fill-opacity", 1 - 0.65 * on);
    this.shade.quiet(!!on || flat);
    this.map.setPaintProperty("land", "fill-color", on ? c.under : c.land);
    for (const l of ["tunnel", "tunnel-edge"]) this.map.setPaintProperty(l, "line-opacity", on);
    this.map.setPaintProperty("stations", "circle-opacity", on);
    this.map.setPaintProperty("stations", "circle-stroke-opacity", on);
    this.map.setPaintProperty("station-names", "text-opacity", on);
    for (const l of ["street-names", "places", "towns"]) this.map.setPaintProperty(l, "text-opacity", 1 - on);
  }

  /** Light the city as the sun stood at a moment. */
  setSun(ms: number) {
    const sun = sunAt(ms, this.centre);
    if (Math.abs(sun.azimuth - this.sunAzimuth) < 0.004) return;
    this.sunAzimuth = sun.azimuth;
    this.when(() => {
      const c = paperOf(this.dark);
      this.shade.setSun(sun, hex(c.shade), hex(c.land));
      const day = daylight(sun);
      const high = Math.min(1, Math.max(0, sun.altitude / 0.45));
      const warm = (from: number, to: number) => Math.round(mix(from, to, high));
      // By night the light is the moon's. On light paper that is only a breath of blue, for the page is not dark.
      const colour = day > 0.05 ? `rgb(255 ${warm(226, 255)} ${warm(196, 255)})` : this.dark ? "#9DB0DC" : "#E6E9F4";
      this.map.setLight({
        anchor: "map", color: colour, intensity: this.dark ? 0.14 + 0.14 * day : day > 0.05 ? 0.42 - 0.12 * day * high : 0.24,
        position: [1.4, (sun.azimuth * 180) / Math.PI, Math.min(72, Math.max(20, 90 - (sun.altitude * 180) / Math.PI))],
      });
    });
  }

  repaint(dark: boolean) {
    if (dark === this.dark) return;
    this.dark = dark;
    this.when(() => this.restyle());
  }

  private restyle() {
    const style = cityStyle({ dark: this.dark, words: true, reach: this.reach });
    for (const layer of style.layers) {
      for (const [name, value] of Object.entries(("paint" in layer && layer.paint) || {})) this.map.setPaintProperty(layer.id, name as never, value as never);
    }
    this.map.setSky(style.sky!);
    this.paint();
    this.sunAzimuth = NaN;
  }
}
