import type { LngLat } from "../api/proposed";

export const merc = ([lng, lat]: LngLat) => ({ x: (lng + 180) / 360, y: (1 - Math.asinh(Math.tan((lat * Math.PI) / 180)) / Math.PI) / 2 });
export const lngLat = (x: number, y: number): LngLat => [x * 360 - 180, (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI];

export type Insets = { top: number; right: number; bottom: number; left: number };
export type Camera = { x: number; y: number; zoom: number; pitch: number; bearing: number };

/** A camera that has all the points in view, inside what the page leaves free of the map. */
export function cameraFor(points: LngLat[], width: number, height: number, room: Insets, closest: number, pitch: number, bearing: number): Camera {
  const turn = (-bearing * Math.PI) / 180;
  const flat = points.map(merc).map((p) => ({ x: p.x * Math.cos(turn) - p.y * Math.sin(turn), y: p.x * Math.sin(turn) + p.y * Math.cos(turn) }));
  const [x0, x1] = [Math.min(...flat.map((p) => p.x)), Math.max(...flat.map((p) => p.x))];
  const [y0, y1] = [Math.min(...flat.map((p) => p.y)), Math.max(...flat.map((p) => p.y))];
  const [w, h] = [Math.max(24, width - room.left - room.right), Math.max(24, height - room.top - room.bottom)];
  const squash = Math.min(1, Math.cos((pitch * Math.PI) / 180) * 1.25);
  const scale = Math.min(w / Math.max(x1 - x0, 1e-9), h / Math.max((y1 - y0) * squash, 1e-9));
  const [cx, cy] = [(x0 + x1) / 2, (y0 + y1) / 2];
  return {
    x: cx * Math.cos(-turn) - cy * Math.sin(-turn), y: cx * Math.sin(-turn) + cy * Math.cos(-turn),
    zoom: Math.min(closest, Math.log2(scale / 512)), pitch, bearing,
  };
}
