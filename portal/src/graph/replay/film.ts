// The film of a few matters: where everything lies on the cloth, and what is seen at each moment.
// All of it follows from the rows, so the same rows are always told the same way.
import { minuteOf } from "../../time";
import { DAY, NORA, sureOf, type Graph, type Knot } from "../model";
import type { Chapter } from "./chapters";
import { arch, clamp, ease, fold, hand, lot, mix, placeOn, track, wayOf, type P3, type Way } from "./paths";
import type { Sewn } from "./sewn";

/** How much cloth a day takes. */
export const DAYS = 5;
/** Longer than any film. */
const LASTS = 1e6;
const LANE = 1.5, NEAR = 2.2, MOST_LANES = 6, RADIUS = 0.07;
/** How high a line of her sewn words is. */
export const ROW = 0.92;

export type Yarn = { points: P3[]; radius: number; ink: string; /** How much its end is in the air. */ loose?: number };
export type Hers = { way: Way; radius: number; ink: "petal" | "copper" };
export type Placed = Sewn & { x: number; z: number };
type Told<K> = { kind: K; knot: Knot; at: P3; from: number; to: number; chapter: number };
export type Label = Told<"said"> | Told<"belief"> | Told<"plan"> | { kind: "who"; id: string; z: number; from: number; to: number } | { kind: "day"; ms: number; at: P3; from: number; to: number };
/** A moment it can be stopped at, and where it goes on from there. */
export type Stop = { from: number; at: number; knot: Knot | null; says: "belief" | "plan" | "end" };
export type Shot = {
  eye: P3; look: P3; blur: number;
  /** From day (0) over the low sun (0.5) to night (1). */
  night: number;
  /** How much of each of her threads is there, and how it glows. */
  hers: { grown: number; glow: number; /** How thick, for what is over draws back while another matter is told. */ thick: number }[];
  /** How far her words are sewn, along all their lines, and how they glow. */
  sewn: { front: number; glow: number }[];
  /** The stitches she is at, and how they glow. */
  lit: number[];
  needle: P3; light: number;
  /** The day shown, in days from now. */
  day: number;
};
export type Film = {
  ends: number; stops: Stop[]; labels: Label[];
  cloth: { x0: number; x1: number; z0: number; z1: number; midnight: number; /** From where on, and how far beyond now, the cloth is woven for her words. */ hem: [number, number] };
  yarn: Yarn[]; hers: Hers[]; words: Placed[]; lit: Yarn[];
  at: (t: number) => Shot;
};

export function filmOf(g: Graph, chapters: Chapter[], sewn: Sewn[], { shape, dark }: { /** How wide the page is for its height. */ shape: number; dark: boolean }): Film {
  const slim = shape < 0.9, fits = (across: number) => across / (0.6 * shape);
  const x = (t: number) => (t - g.present) * DAYS, now = g.zero + g.present * DAY;
  const lanes = g.lanes.filter((l) => l.by && l.by !== NORA).slice(0, MOST_LANES).map(({ by }, i) => ({ by: by!, z: NEAR - i * LANE }));
  const laneOf = (id: string | null) => lanes.find((l) => l.by === id)?.z ?? NEAR - lanes.length * LANE;
  const back = Math.min(-9 * DAYS * 0.5, ...chapters.flatMap((c) => c.said.map((k) => x(k.t)))) - 12;
  const seen = g.knots.filter((k) => x(k.t) > back && k.t <= g.present);

  /* What people said is a stitch each. */
  const spots = new Map<Knot, [number, number]>();
  const spot = (k: Knot): [number, number] => {
    if (!spots.has(k)) spots.set(k, [x(k.t), laneOf(k.row.by) + 0.42 + (lot(k.row.id) - 0.5) * 0.3]);
    return spots.get(k)!;
  };
  const stitch = (k: Knot, ink: string, half: number, radius: number): Yarn => {
    const [sx, sz] = spot(k), a = (lot(k.row.id, 3) - 0.5) * 0.9, [dx, dz] = [Math.cos(a) * half, Math.sin(a) * half];
    return { ink, radius, points: [-1, -0.6, 0, 0.6, 1].map((u) => [sx + dx * u, 0.03 * (1 - u * u * 2.4) + fold(sx + dx * u, sz + dz * u), sz + dz * u]) };
  };
  const yarn: Yarn[] = seen.filter((k) => k.row.form === "message" && k.row.by && k.row.by !== NORA && lanes.some((l) => l.by === k.row.by)).map((k) => stitch(k, k.row.by!, 0.13, 0.034));

  /* While people talk with each other their threads are one cord. */
  const talks = seen.filter((k) => k.row.form === "exchange" && k.row.people.filter((p) => lanes.some((l) => l.by === p.id)).length > 1)
    .map((k) => ({ x: x(k.t), wide: clamp(0.62 + k.row.lines.length * 0.05, 0.7, 1.25), who: lanes.filter((l) => k.row.people.some((p) => p.id === l.by)) }));
  for (const { by, z } of lanes) {
    const mine = talks.filter((c) => c.who.some((l) => l.by === by)), luck = lot(by) * 6, points: P3[] = [];
    for (let px = back; px <= 0.35 + lot(by, 2) * 0.7; px += 0.06) {
      let sum = 0, tz = 0, ty = 0;
      for (const c of mine) {
        const off = Math.abs(px - c.x);
        if (off > c.wide + 0.9) continue;
        const w = ease(c.wide + 0.9, c.wide * 0.55, off), i = c.who.findIndex((l) => l.by === by), n = c.who.length;
        const a = (px - c.x) * 5.4 + (i / n) * Math.PI * 2, r = n > 2 ? 0.15 : 0.115;
        sum += w; tz += w * (c.who.reduce((s, l) => s + l.z, 0) / n + r * Math.cos(a)); ty += w * r * (1 + Math.sin(a));
      }
      const free = Math.max(0, 1 - sum), all = Math.max(1, sum);
      const pz = (tz + free * (z + 0.24 * Math.sin(px * 0.5 + luck) + 0.1 * Math.sin(px * 1.27 + luck * 2))) / (free + sum);
      points.push([px, fold(px, pz) + 0.085 + ty / all, pz]);
    }
    yarn.push({ ink: by, radius: 0.085, points, loose: 1 });
  }

  /* Her own thread, matter by matter. */
  const hers: Hers[] = [], words: Placed[] = [], lit: Yarn[] = [], labels: Label[] = [], stops: Stop[] = [];
  const grow: number[][][] = [], fronts: number[][] = [], glows: number[] = [], nights: number[][] = [], needles: { from: number; to: number; at: (t: number) => P3 }[] = [], days: number[][] = [], cools: number[] = [], backs: number[] = [];
  const cam: number[][] = [], hangs: { knot: Knot; at: P3; chapter: number }[] = [];
  const far = slim ? 1.5 : 1;
  /** The eye stands off from what it looks at, `side` to the left, `up` and `out`. */
  const shoot = (t: number, look: P3, [side, up, out]: P3, blur: number) => cam.push([t, look[0] + side * far, look[1] + up * far, look[2] + out * far, ...look, blur]);
  /** Rows of room before the lanes, for her words. */
  const shelves: number[] = [], pitch = Math.max(2, ...sewn.map((s) => s.rows.length)) * ROW + 1.3;
  const shelf = (from: number, to: number) => { let i = shelves.findIndex((end) => end < from); if (i < 0) i = shelves.push(-Infinity) - 1; shelves[i] = to; return i; };

  shoot(0, [-7.5, 0, 0.6], [0, 12.5, 17.5], 0.35);
  shoot(1.6, [-8, 0, 0.8], [0, 11.8, 16.4], 0.4);
  days.push([0, 0]);
  let t = 2.5;
  chapters.forEach((c, n) => {
    // The first is told in full; after it one knows how it goes.
    const pace = n ? 0.78 : 1, words_ = sewn[n]!, h = hand(RADIUS), first = spot(c.said[0]!), ring = 0.36;
    const begins = t, at: number[][] = [];
    const mark = (when: number) => at.push([when, h.far]);
    h.start(first[0] - 1.7, first[1] + ring);
    at.push([t, 0]);
    const heard: number[] = [];
    let was = first[0] - 1.7;
    for (const k of c.said) {
      const [sx, sz] = spot(k), way = Math.abs(sx - was);
      h.sew([sx, sz + ring]);
      const takes = (k === c.said[0] ? 1 : 0.7 + 0.34 * Math.sqrt(way)) * (0.5 + pace / 2), arrives = t + takes;
      mark(arrives);
      if (way > 7) { const m = t + takes * 0.5; shoot(m, [mix(was, sx, 0.5), 0.1, 1.2], [-0.4, 4.6 + way * 0.1, 7.6 + way * 0.1], 0.7); }
      shoot(arrives, [sx + 0.5, 0.15, mix(sz, 2.4, 0.4)], [-0.7, 4.5, 7.2], 0.95);
      days.push([arrives, k.t - g.present]);
      heard.push(arrives);
      lit.push(stitch(k, k.row.by!, 0.24, 0.055));
      glows.push(arrives - 0.15);
      h.round(ring);
      t = arrives + 0.7 * pace;
      mark(t);
      was = sx;
    }
    /* She takes it together in a knot, and says it in words that stay in the cloth. */
    const kx = Math.max(x(c.belief.t), was + 1.5), row = shelf(kx - 1, kx + words_.wide + 2.4), kz = NEAR + 1.75 + row * pitch;
    const tight = { high: 0.34, medium: 0.4, low: 0.5 }[sureOf(c.belief.row)];
    h.sew([kx, kz]);
    const ties = t + 0.6 + 0.3 * Math.sqrt(Math.abs(kx - was) + row * 2);
    mark(ties);
    const middle = h.tie(tight), tied = ties + 0.9 * pace;
    mark(tied);
    h.sew([kx + tight * 2.2 + 0.6, kz]);
    h.dive();
    mark(tied + 0.45);
    const wx = kx + tight * 2.2 + 0.9, wz = kz - ROW * 0.62, high = words_.rows.length * ROW;
    // A tall page has room for the words alone, a wide one for the knot as well.
    const west = slim ? wx - 0.45 : kx - 0.4, across = wx + words_.wide + 0.4 - west, off = Math.max(7.2, fits(across)), mid: P3 = [west + across * 0.5, 0, wz + high * 0.5 - 0.45];
    days.push([ties, c.belief.t - g.present]);
    shoot(ties, [mix(kx, mid[0], 0.55), 0, mid[2] - 0.5], [-0.3, off * 0.7 / far, off * 0.74 / far], 0.5);
    const sews = tied + 0.3, length = words_.rows.reduce((a, b) => a + b, 0), done = sews + Math.max(1.3, length / 6.2), rest = done + 1.15;
    shoot(done, mid, [0, off * 0.74 / far, off * 0.7 / far], 0.4);
    shoot(rest, mid, [0, off * 0.73 / far, off * 0.69 / far], 0.4);
    days.push([rest, c.belief.t - g.present]);
    fronts.push([sews, done, length]);
    // It goes under the words that are there already, never across them.
    const way: Way = { ...wayOf(h.points), under: h.points.map(([px, , pz]) => words.some((w) => px > w.x - 0.3 && px < w.x + w.wide + 0.2 && pz > w.z - 0.1 && pz < w.z + w.rows.length * ROW + 0.1)) };
    words.push({ ...words_, x: wx, z: wz });
    const along = track(at.map(([when, len]) => [when!, len!]));
    grow.push(at);
    hers.push({ way, radius: RADIUS, ink: "petal" });
    cools.push(done);
    backs.push(LASTS);
    needles.push({ from: begins, to: tied + 0.45, at: (when) => placeOn(way, along(when)[0]!) });
    needles.push({ from: tied + 0.45, to: done + 0.2, at: (when) => {
      let left = ((when - sews) / (done - sews)) * length, i = 0;
      while (i < words_.rows.length - 1 && left > words_.rows[i]!) left -= words_.rows[i++]!;
      return [wx + clamp(left, 0, words_.rows[i]!), 0.25, wz + (i + 0.55) * ROW];
    } });
    c.said.forEach((k, i) => labels.push({ kind: "said", knot: k, at: [spot(k)[0], 0.2, spot(k)[1]], from: heard[i]! - 0.2, to: Math.min(ties + 0.35, (heard[i + 1] ?? Infinity) + 1.1), chapter: n }));
    labels.push({ kind: "belief", knot: c.belief, at: [middle[0] - tight, 0.1, kz - ROW * 1.05], from: tied, to: rest + 0.4, chapter: n });
    stops.push({ from: begins, at: rest, knot: c.belief, says: "belief" });
    t = rest;

    /* What she means to do has not come down yet: it hangs over the days that are not woven. */
    if (c.plan) {
      const dx = x(c.plan.end!), over = c.plan.row.people.map((p) => laneOf(p.id)), dz = (over.length ? over.reduce((a, b) => a + b, 0) / over.length : 0) + (lot(c.plan.row.id) - 0.5) * 0.8;
      const { way: reach, lands } = arch([middle[0], middle[1]], [dx, dz], 0.62, RADIUS), flies = 1.05 + 0.18 * Math.sqrt(Math.abs(dx - middle[0])), down = t + flies, closed = down + 0.7, holds = closed + 1.2 * pace;
      const span = Math.abs(dx - middle[0]);
      shoot(t + flies * 0.52, [mix(middle[0], dx, 0.55), 1, mix(middle[1], dz, 0.6)], [-0.8, 3.4 + span * 0.2, 7.4 + span * 0.36], 0.5);
      shoot(down + 0.25, [dx + 0.2, 0.35, dz + 0.3], [-1.5, 3.7, 6.6], 1.05);
      shoot(holds, [dx + 0.2, 0.35, dz + 0.3], [-1, 3.5, 6.2], 1.05);
      grow.push([[t, 0], [down, lands], [closed, reach.length]]);
      const fly = track([[t, 0], [down, lands], [closed, reach.length]]);
      hers.push({ way: reach, radius: RADIUS * 0.9, ink: "copper" });
      cools.push(closed);
      backs.push(holds);
      needles.push({ from: t, to: holds, at: (when) => placeOn(reach, fly(when)[0]!) });
      days.push([down, c.plan.end! - g.present], [holds, c.plan.end! - g.present]);
      labels.push({ kind: "plan", knot: c.plan, at: [dx, 0.3, dz], from: down + 0.1, to: holds + 0.5, chapter: n });
      hangs.push({ knot: c.plan, at: [dx, 0.3, dz], chapter: n });
      stops.push({ from: rest + 0.01, at: holds, knot: c.plan, says: "plan" });
      t = holds;
    }
    t += 0.4;
  });

  /* Morning: all of it from above, and what is still in the air. */
  const last = Math.max(...hers.map((o) => o.way.points.at(-1)![0]), 0), from = Math.min(...words.map((w) => w.x)) - 2;
  const near = NEAR + 1.75 + shelves.length * pitch, middle = mix(from, last, 0.5), span = last - from + 5, deep = near - laneOf(null), off = clamp(Math.max(fits(span), deep * 1.62), 15, slim ? 58 : 36), centre = mix(laneOf(null), near, 0.53);
  const morning = t, ends = t + 5.6;
  hangs.forEach((h) => labels.push({ kind: "plan", ...h, from: morning + 1.8, to: LASTS }));
  shoot(morning + 3.2, [middle, 0, centre], [0, off * 0.6 / far, off * 0.8 / far], 0.3);
  shoot(ends, [middle, 0, centre], [0, off * 0.57 / far, off * 0.78 / far], 0.3);
  stops.push({ from: morning, at: ends, knot: null, says: "end" });
  days.push([morning + 1.5, 0]);
  nights.push(dark ? [0, 0.78] : [0, 0], [1.1, dark ? 0.9 : 0.5], [2.3, 1], [morning + 0.3, 1], [morning + 1.8, 0.5], [morning + 3.2, dark ? 0.42 : 0]);
  lanes.forEach((l) => labels.push({ kind: "who", id: l.by, z: l.z, from: 0.2, to: 2.6 }, { kind: "who", id: l.by, z: l.z, from: morning + 2.6, to: LASTS }));
  const minutes = minuteOf(now), midnight = (-minutes / 1440) * DAYS, top = laneOf(null) - 0.2;
  for (let d = Math.floor((back + 8) / DAYS); d * DAYS < last + DAYS; d++) {
    const px = midnight + (d + 0.5) * DAYS, day: Label = { kind: "day", ms: now + (px / DAYS) * DAY, at: [px, 0, top], from: 0.5, to: LASTS };
    labels.push(day);
  }

  // What hangs furthest off has the first place, and what is nearer makes room.
  labels.sort((a, b) => (a.kind === "plan" && b.kind === "plan" ? b.at[0] - a.at[0] : 0));

  const eyes = track(cam), night = track(nights), day = track(days), grows = grow.map(track);
  const all = hers.map((o) => o.way.length);
  return {
    ends, stops, labels, yarn, hers, words, lit,
    cloth: { x0: back - 6, x1: Math.max(last, 6) + 14, z0: laneOf(null) - 7, z1: near + 7, midnight, hem: [NEAR + 0.75, Math.max(0, ...words.map((w) => w.x + w.wide)) + 0.7] },
    at(when) {
      const s = eyes(when), dim = night(when)[0]!, on = needles.find((n) => when >= n.from && when < n.to);
      const needle = on?.at(when) ?? [0, 0, 0], warm = ease(0.5, 1, dim);
      return {
        eye: [s[0]!, s[1]!, s[2]!], look: [s[3]!, s[4]!, s[5]!], blur: s[6]!, night: dim, day: day(when)[0]!,
        hers: grows.map((of, i) => ({ grown: Math.min(all[i]!, of(when)[0]!), glow: warm * mix(1, 0.42, ease(cools[i]!, cools[i]! + 2.5, when)), thick: mix(1, 0.16, ease(backs[i]!, backs[i]! + 0.7, when) * (1 - ease(morning + 0.4, morning + 2, when))) })),
        sewn: fronts.map(([a, b, length]) => ({ front: clamp((when - a!) / (b! - a!)) * length!, glow: warm })),
        lit: glows.map((a) => ease(a, a + 0.4, when) * mix(0.15, 1, warm)),
        needle, light: on ? warm * ease(on.from, on.from + 0.3, when) : 0,
      };
    },
  };
}
