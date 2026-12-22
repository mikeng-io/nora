// Where the graph is looked at from. Time runs across, what rests on what stands upright, and the
// lanes lie one behind the other; the past recedes a little, so the present is nearest.

export type Eye = {
  /** The day in the middle and how many pixels a day, a full height and a lane take there. */
  t: number; day: number; high: number; deep: number;
  /** How far the past turns away, and how far one looks down on the ground, in radians. */
  yaw: number; tilt: number;
  /** How far off the eye is, in pixels: less makes near and far differ more. */
  far: number;
  /** Where on the page the middle of the nearest lane is. */
  x: number; y: number;
};
const NEAR = 0.12;

/** Where a point is on the page, and how far it is: 1 in the middle, more behind it. */
export function see(e: Eye, t: number, y: number, z: number): [number, number, number] {
  const [px, py, pz] = [(t - e.t) * e.day, y * e.high, z * e.deep];
  const across = px * Math.cos(e.yaw) + pz * Math.sin(e.yaw), back = -px * Math.sin(e.yaw) + pz * Math.cos(e.yaw);
  const up = py * Math.cos(e.tilt) + back * Math.sin(e.tilt), far = back * Math.cos(e.tilt) - py * Math.sin(e.tilt);
  const w = Math.max(NEAR, 1 + far / e.far);
  return [e.x + across / w, e.y - up / w, w];
}

/** The day at a point across the page, at a height and a depth; beyond where all days meet there is none, so it stops short of that. */
export function dayAt(e: Eye, x: number, y: number, z: number): number {
  const q = x - e.x, sy = Math.sin(e.yaw), cy = Math.cos(e.yaw), ct = Math.cos(e.tilt), st = Math.sin(e.tilt);
  const [py, pz] = [y * e.high, z * e.deep];
  return e.t + (q * (1 + (pz * cy * ct - py * st) / e.far) - pz * sy) / Math.max(0.08, cy + (q * sy * ct) / e.far) / e.day;
}

/** The same eye with a day brought under a point across the page. */
export const holding = (e: Eye, day: number, x: number, y = 0, z = 0): Eye => ({ ...e, t: e.t + day - dayAt(e, x, y, z) });

const KEYS = ["t", "day", "high", "deep", "yaw", "tilt", "far", "x", "y"] as const;
/** Part of the way from one eye to another; how near it is changes by the same share at every step. */
export function toward(a: Eye, b: Eye, by: number): Eye {
  const out = { ...a };
  for (const k of KEYS) out[k] = k === "day" || k === "high" ? a[k] * (b[k] / a[k]) ** by : a[k] + (b[k] - a[k]) * by;
  // The day in the middle keeps pace with how near it is, or the way there would swing out of sight.
  if (Math.abs(b.day / a.day - 1) > 0.01) {
    const share = (1 / out.day - 1 / a.day) / (1 / b.day - 1 / a.day);
    out.t = a.t + (b.t - a.t) * share;
  }
  return out;
}

/** The first and the last day that can be anywhere between two points across the page, whatever its height and its lane. */
export function daysIn(e: Eye, left: number, right: number, lanes: number): [number, number] {
  const corners = [[0, 0], [1, 0], [0, lanes], [1, lanes]] as const;
  // Where the days meet there is no first one.
  const meet = (x: number) => Math.cos(e.yaw) + ((x - e.x) * Math.sin(e.yaw) * Math.cos(e.tilt)) / e.far <= 0.08;
  return [
    meet(left) ? -Infinity : Math.min(...corners.map(([y, z]) => dayAt(e, left, y, z))),
    meet(right) ? Infinity : Math.max(...corners.map(([y, z]) => dayAt(e, right, y, z))),
  ];
}
