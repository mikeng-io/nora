import type { LngLat } from "../api/proposed";

export const merc = ([lng, lat]: LngLat) => ({ x: (lng + 180) / 360, y: (1 - Math.asinh(Math.tan((lat * Math.PI) / 180)) / Math.PI) / 2 });
export const lngLat = (x: number, y: number): LngLat => [x * 360 - 180, (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI];

export type Insets = { top: number; right: number; bottom: number; left: number };
export type Camera = { x: number; y: number; zoom: number; pitch: number; bearing: number };

/** How far the eye is from the middle of the map, in heights of it: MapLibre's own angle of view. */
const EYE = 1.5;

/** Where a point of the ground comes to lie from the middle of the map, for a view that leans: what is near spreads out and what is far draws together. */
export function lies(x: number, y: number, height: number, pitch: number): [number, number] {
  const lean = (pitch * Math.PI) / 180, k = (EYE * height) / Math.max(1, EYE * height - y * Math.sin(lean));
  return [x * k, y * Math.cos(lean) * k];
}

/** A camera that has all the points in view, inside what the page leaves free of the map. */
export function cameraFor(points: LngLat[], width: number, height: number, room: Insets, closest: number, pitch: number, bearing: number): Camera {
  const turn = (-bearing * Math.PI) / 180;
  const flat = points.map(merc).map((p) => ({ x: p.x * Math.cos(turn) - p.y * Math.sin(turn), y: p.x * Math.sin(turn) + p.y * Math.cos(turn) }));
  const [w, h] = [Math.max(24, width - room.left - room.right), Math.max(24, height - room.top - room.bottom)];
  const middle = (all: number[]) => (Math.min(...all) + Math.max(...all)) / 2, wide = (all: number[]) => Math.max(...all) - Math.min(...all);
  const most = 512 * 2 ** closest;
  let [cx, cy] = [middle(flat.map((p) => p.x)), middle(flat.map((p) => p.y))];
  let scale = Math.min(most, w / Math.max(wide(flat.map((p) => p.x)), 1e-9), h / Math.max(wide(flat.map((p) => p.y)), 1e-9));
  // How the points spread in a leaning view depends on where its middle is, so both are brought nearer in a few steps.
  for (let step = 0; pitch && step < 12; step++) {
    const seen = flat.map((p) => lies((p.x - cx) * scale, (p.y - cy) * scale, height, pitch));
    const [xs, ys] = [seen.map((p) => p[0]), seen.map((p) => p[1])];
    [cx, cy] = [cx + middle(xs) / scale, cy + middle(ys) / Math.cos((pitch * Math.PI) / 180) / scale];
    scale = Math.min(most, scale * Math.min(w / Math.max(wide(xs), 1e-9), h / Math.max(wide(ys), 1e-9)));
  }
  return {
    x: cx * Math.cos(-turn) - cy * Math.sin(-turn), y: cx * Math.sin(-turn) + cy * Math.cos(-turn),
    zoom: Math.log2(scale / 512), pitch, bearing,
  };
}
