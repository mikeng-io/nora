// Pictures of the city for small places: one hidden map takes them in turn, and each is kept,
// so a list with six small maps still runs only one.
import type { LngLat } from "../api/proposed";
import { hex } from "./gl";
import { extent, Map as LibreMap } from "./library";
import { cityStyle, paperOf } from "./paper";
import { Shade } from "./shade";
import { sunAt } from "./sun";

/** `spots` are places to be found again in the picture. With `clear`, it comes as near as it can with all of them that far from its edge. */
export type Shot = { clear?: number; centre: LngLat; zoom: number; pitch: number; bearing: number; width: number; height: number; dark: boolean; at: number; spots: LngLat[]; closest: number };
export type Taken = { url: string; spots: [number, number][] };

const kept = new Map<string, Promise<Taken>>();
let queue: Promise<unknown> = Promise.resolve();
let studio: { map: LibreMap; shade: Shade; dark: boolean } | null = null;
let rest = 0;

export function still(shot: Shot): Promise<Taken> {
  const key = JSON.stringify(shot);
  const known = kept.get(key);
  if (known) return known;
  const taken = queue.then(() => take(shot));
  queue = taken.catch(() => {});
  taken.catch(() => kept.delete(key));
  kept.set(key, taken);
  return taken;
}

const settled = (map: LibreMap) => new Promise<void>((done) => map.once("idle", () => done()));

async function open(dark: boolean, at: LngLat) {
  if (studio?.dark === dark) return studio;
  studio?.map.remove();
  const el = Object.assign(document.createElement("div"), { inert: true });
  el.style.cssText = "position:fixed;left:-4000px;top:0;width:320px;height:200px";
  document.body.append(el);
  const map = new LibreMap({
    container: el, style: cityStyle({ dark, words: false, reach: await extent() }), center: at, zoom: 14, interactive: false,
    attributionControl: false, fadeDuration: 0, pixelRatio: 2, canvasContextAttributes: { preserveDrawingBuffer: true, antialias: true },
  });
  map.once("remove", () => el.remove());
  await new Promise<void>((done) => map.once("style.load", () => done()));
  const shade = new Shade();
  map.addLayer(shade, "lanes");
  return (studio = { map, shade, dark });
}

async function take(s: Shot): Promise<Taken> {
  clearTimeout(rest);
  const { map, shade } = await open(s.dark, s.centre);
  Object.assign(map.getContainer().style, { width: `${s.width}px`, height: `${s.height}px` });
  map.resize();
  map.jumpTo({ center: s.centre, zoom: s.zoom, pitch: s.pitch, bearing: s.bearing });
  // How a place lies in a view that leans depends on how far off it is, so the view is brought nearer in a few steps.
  if (s.clear !== undefined && s.spots.length > 1) for (let step = 0; step < 6; step++) {
    const seen = s.spots.map((at) => map.project(at));
    const [xs, ys] = [seen.map((p) => p.x), seen.map((p) => p.y)];
    const [left, right, top, foot] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    const grow = Math.min((s.width - 2 * s.clear) / Math.max(1, right - left), (s.height - 2 * s.clear) / Math.max(1, foot - top));
    map.jumpTo({ center: map.unproject([(left + right) / 2, (top + foot) / 2]), zoom: Math.min(s.closest, map.getZoom() + Math.log2(Math.max(0.2, grow))) });
  }
  let broken = false;
  const breaks = () => { broken = true; };
  map.on("error", breaks);
  const c = paperOf(s.dark);
  shade.setSun(sunAt(s.at, s.centre), hex(c.shade), hex(c.land));
  await settled(map);
  while (!shade.ready) await new Promise((r) => setTimeout(r, 30));
  map.triggerRepaint();
  await settled(map);
  map.off("error", breaks);
  const spots = s.spots.map((at): [number, number] => { const { x, y } = map.project(at); return [x, y]; });
  const blob = await new Promise<Blob | null>((done) => map.getCanvas().toBlob(done, "image/webp", 0.9));
  rest = window.setTimeout(() => { studio?.map.remove(); studio = null; }, 15_000);
  if (!blob || broken) throw new Error("no picture");
  return { url: URL.createObjectURL(blob), spots };
}
