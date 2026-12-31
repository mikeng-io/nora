// The ways the yarn takes, and how values go from one moment to the next.
export type P3 = [number, number, number];
export const mix = (a: number, b: number, u: number) => a + (b - a) * u;
export const clamp = (x: number, a = 0, b = 1) => Math.min(b, Math.max(a, x));
export const ease = (a: number, b: number, x: number) => { const u = clamp((x - a) / (b - a)); return u * u * u * (u * (u * 6 - 15) + 10); };
/** A number from 0 to 1 that is the same every time for the same name. */
export function lot(name: string, n = 0): number {
  let h = 0x811c9dc5 ^ n;
  for (let i = 0; i < name.length; i++) h = Math.imul(h ^ name.charCodeAt(i), 0x01000193);
  h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
  return ((h ^ (h >>> 13)) >>> 0) / 4294967296;
}

/** The cloth is never quite flat. The shader has the same folds. */
export const fold = (x: number, z: number) => 0.1 * Math.sin(x * 0.42 + z * 0.21) + 0.07 * Math.sin(x * 0.19 - z * 0.53 + 1.3) + 0.035 * Math.sin(x * 1.05 + z * 0.8);

/** Goes smoothly through keyed moments, each `[time, …values]`, and never beyond the values on either side. */
export function track(keys: number[][]): (t: number) => number[] {
  const ks = [...keys].sort((a, b) => a[0]! - b[0]!).filter((k, i, all) => !i || k[0]! - all[i - 1]![0]! > 1e-3);
  const wide = ks[0]!.length - 1;
  const slope = (i: number, j: number) => (ks[i + 1]![j]! - ks[i]![j]!) / (ks[i + 1]![0]! - ks[i]![0]!);
  const tangent = ks.map((_, i) => Array.from({ length: wide }, (_, j) => {
    if (!i || i === ks.length - 1) return 0;
    const [a, b] = [slope(i - 1, j + 1), slope(i, j + 1)];
    return a * b <= 0 ? 0 : (2 * a * b) / (a + b);
  }));
  return (t) => {
    if (t <= ks[0]![0]!) return ks[0]!.slice(1);
    if (t >= ks.at(-1)![0]!) return ks.at(-1)!.slice(1);
    let i = 0;
    while (t > ks[i + 1]![0]!) i++;
    const [a, b] = [ks[i]!, ks[i + 1]!], d = b[0]! - a[0]!, u = (t - a[0]!) / d, u2 = u * u, u3 = u2 * u;
    return tangent[i]!.map((m, j) => (2 * u3 - 3 * u2 + 1) * a[j + 1]! + (u3 - 2 * u2 + u) * d * m + (3 * u2 - 2 * u3) * b[j + 1]! + (u3 - u2) * d * tangent[i + 1]![j]!);
  };
}

/** A thread as it is laid: its points a small step apart, and how far along it each is. */
export type Way = { points: P3[]; along: number[]; length: number; /** Where it runs under the cloth and is not seen. */ under?: boolean[] };
export function wayOf(points: P3[]): Way {
  const along = [0];
  for (let i = 1; i < points.length; i++) along.push(along[i - 1]! + Math.hypot(points[i]![0] - points[i - 1]![0], points[i]![1] - points[i - 1]![1], points[i]![2] - points[i - 1]![2]));
  return { points, along, length: along.at(-1)! };
}
export function placeOn({ points, along, length }: Way, at: number): P3 {
  if (at >= length) return points.at(-1)!;
  let low = 0, high = along.length - 1;
  while (high - low > 1) { const mid = (low + high) >> 1; if (along[mid]! <= at) low = mid; else high = mid; }
  const u = clamp((at - along[low]!) / (along[high]! - along[low]! || 1)), [a, b] = [points[low]!, points[high]!];
  return [mix(a[0], b[0], u), mix(a[1], b[1], u), mix(a[2], b[2], u)];
}
/** Takes the corners out of some of the points. */
export function soften(points: P3[], from: number, to: number, times: number) {
  for (let n = 0; n < times; n++) for (let k = Math.max(1, from); k < Math.min(points.length - 1, to); k++) for (let j = 0 as 0 | 1 | 2; j < 3; j++) points[k]![j] = points[k]![j]! * 0.5 + (points[k - 1]![j]! + points[k + 1]![j]!) * 0.25;
}

/** Puts a thread down piece by piece: it runs over and under the cloth, round what it picks up, and ties. */
export function hand(radius: number) {
  const points: P3[] = [];
  let [x, z] = [0, 0], run = 0;
  const put = (px: number, y: number, pz: number) => {
    run += points.length ? Math.hypot(px - x, pz - z) : 0;
    [x, z] = [px, pz];
    points.push([px, fold(px, pz) + radius + y, pz]);
  };
  return {
    points,
    start(px: number, pz: number) { put(px, -0.16, pz); },
    /** Sews its way to a place, in and out of the cloth. */
    sew(to: [number, number]) {
      const [ax, az] = [x, z], reach = Math.max(1.1, Math.abs(to[0] - ax) * 0.5), many = Math.max(24, Math.round(Math.hypot(to[0] - ax, to[1] - az) * 14));
      for (let i = 1; i <= many; i++) {
        const u = i / many, v = 1 - u, bx = v * v * v * ax + 3 * v * v * u * (ax + reach) + 3 * v * u * u * (to[0] - reach) + u * u * u * to[0], bz = v * v * v * az + 3 * v * v * u * az + 3 * v * u * u * to[1] + u * u * u * to[1];
        put(bx, mix(0.16 * Math.sin(run * 4.6) - 0.02, 0.04, Math.max(ease(0.5, 0, (1 - u) * many / 14), ease(0.5, 0, (u * many) / 14))), bz);
      }
    },
    /** Once round something that lies there. */
    round(r: number) {
      const [cx, cz] = [x, z - r];
      for (let i = 1; i <= 46; i++) { const a = (i / 46) * Math.PI * 2; put(cx + r * Math.sin(a), 0.04 + 0.1 * Math.sin(a / 2), cz + r * Math.cos(a)); }
    },
    /** One knot, tied by the thread itself: tight when she is sure and loose when she guesses. */
    tie(r: number) {
      const [cx, cz] = [x + r * 1.1, z];
      const from = points.length;
      for (let i = 1; i <= 150; i++) {
        const q = i / 150, a = q * Math.PI * 2, w = ease(0, 0.13, q) * (1 - ease(0.87, 1, q));
        put(cx + (q - 0.5) * r * 2.2 * (1 - w) + (w * r * (Math.sin(a) + 2 * Math.sin(2 * a))) / 2.4, 0.05 + w * 0.17 * (1 - Math.sin(3 * a)), cz + (w * r * (Math.cos(a) - 2 * Math.cos(2 * a))) / 2.4);
      }
      soften(points, from - 8, from + 20, 6);
      return [cx, cz] as const;
    },
    /** Down through the cloth. */
    dive() { for (let i = 1; i <= 10; i++) put(x + 0.06, 0.04 - i * 0.03, z); },
    get far() { return wayOf(points).length; },
  };
}

/** Over to a day, and down into a ring: left open while it has not come, and closed once it is over. */
export function arch([ax, az]: readonly [number, number], [bx, bz]: readonly [number, number], r: number, radius: number, closes = false): { way: Way; lands: number } {
  const points: P3[] = [], high = clamp(0.7 + Math.abs(bx - ax) * 0.17, 1.1, 4.4), end = bx + r;
  for (let i = 0; i <= 130; i++) {
    const u = i / 130, px = mix(ax, end, u), pz = mix(az, bz, ease(0, 1, u));
    points.push([px, fold(px, pz) + radius + 0.06 + high * 4 * u * (1 - u), pz]);
  }
  const lands = points.length;
  for (let i = 1; i <= 90; i++) {
    const a = (i / 90) * Math.PI * (closes ? 2.06 : 1.72), px = bx + r * Math.cos(a), pz = bz + r * Math.sin(a);
    points.push([px, fold(px, pz) + radius + 0.03 + 0.1 * (i / 90), pz]);
  }
  soften(points, lands - 22, lands + 16, 26);
  const way = wayOf(points);
  return { way, lands: way.along[lands]! };
}
