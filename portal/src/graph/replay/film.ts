// The film of a few matters: where everything lies on the cloth, and what is seen at each moment.
// All of it follows from the rows, so the same rows are always told the same way.
import { minuteOf } from "../../time";
import { DAY, NORA, sureOf, type Graph, type Knot } from "../model";
import type { Chapter } from "./chapters";
import { arch, clamp, ease, fold, hand, lot, mix, placeOn, track, wayOf, type P3, type Way } from "./paths";
import type { Sewn } from "./sewn";

/** How much cloth a day takes: more where people talk all day long, or their threads would never part. */
const roomy = (talksADay: number) => clamp(talksADay * 1.5, 5, 10);
/** Longer than any film. */
const LASTS = 1e6;
const LANE = 1.5, NEAR = 2.2, MOST_LANES = 6, RADIUS = 0.07;
/** How high a line of her sewn words is. */
export const ROW = 0.92;

export type Yarn = { points: P3[]; radius: number; ink: string; /** How much its end is in the air. */ loose?: number };
export type Hers = { way: Way; radius: number; ink: "petal" | "copper" | "indigo" };
export type Placed = Sewn & { x: number; z: number };
/** The words of one belief, those it had before where they were others, and how many seconds it takes to read what is said below them. */
export type Worded = { now: Sewn; was: Sewn | null; reads: number };
type Told<K> = { kind: K; knot: Knot; at: P3; from: number; to: number; chapter: number };
export type Label = Told<"said"> | Told<"belief"> | Told<"note"> | (Told<"plan"> & { /** The matter it leads to. */ aim: Knot; over: boolean; /** Whether it is the day it was for before she moved it. */ moved?: boolean }) | { kind: "who"; id: string; z: number; from: number; to: number } | { kind: "day"; ms: number; at: P3; from: number; to: number };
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
  cloth: { x0: number; x1: number; z0: number; z1: number; midnight: number; day: number; /** From where on, and how far beyond now, the cloth is woven for her words. */ hem: [number, number] };
  yarn: Yarn[]; hers: Hers[]; words: Placed[]; lit: Yarn[];
  at: (t: number) => Shot;
};

/** The day a plan was for until she moved it. */
const dayBefore = (k: Knot) => (k.row.before?.due_at ? (Date.parse(k.row.before.due_at) - k.zero) / DAY : null);

export function filmOf(g: Graph, chapters: Chapter[], sewn: Worded[], { shape, dark }: { /** How wide the page is for its height. */ shape: number; dark: boolean }): Film {
  const slim = shape < 0.9, fits = (across: number) => across / (0.6 * shape);
  const crowd = (k: Knot) => k.row.form === "exchange" && k.row.people.length > 1;
  const days = roomy(g.knots.filter((k) => crowd(k) && k.t > g.present - 4).length / 4);
  const x = (t: number) => (t - g.present) * days, now = g.zero + g.present * DAY;
  // Whoever looks is nearest. In a large group those who are heard come before the others.
  const heardOf = new Set(chapters.flatMap((c) => c.said.map((k) => k.row.by)));
  const named = g.lanes.filter((l) => l.by && l.by !== NORA && g.people.has(l.by)), kept = new Set([...new Set([...named.slice(0, 1), ...named.filter((l) => heardOf.has(l.by)), ...named])].slice(0, MOST_LANES));
  const lanes = named.filter((l) => kept.has(l)).map(({ by }, i) => ({ by: by!, z: NEAR - i * LANE }));
  const laneOf = (id: string | null) => lanes.find((l) => l.by === id)?.z ?? NEAR - lanes.length * LANE;
  const back = Math.min(-22, ...chapters.flatMap((c) => c.said.map((k) => x(k.t)))) - 12;
  const seen = g.knots.filter((k) => x(k.t) > back && k.t <= g.present);

  /* What people said is a stitch each. */
  const spots = new Map<Knot, [number, number]>();
  const spot = (k: Knot): [number, number] => {
    if (!spots.has(k)) spots.set(k, [x(k.t), laneOf(k.row.by) + 0.42 + (lot(k.row.id) - 0.5) * 0.3]);
    return spots.get(k)!;
  };
  // What was said within minutes would lie on one spot: each lies far enough before the next to be told apart.
  for (const { said } of chapters) for (let i = said.length - 2; i >= 0; i--) {
    const [sx, sz] = spot(said[i]!), [next, nz] = spot(said[i + 1]!);
    spots.set(said[i]!, [Math.min(sx, next - (Math.abs(sz - nz) < 0.8 ? 1.25 : 0.75)), sz]);
  }
  const stitch = (k: Knot, ink: string, half: number, radius: number): Yarn => {
    const [sx, sz] = spot(k), a = (lot(k.row.id, 3) - 0.5) * 0.9, [dx, dz] = [Math.cos(a) * half, Math.sin(a) * half];
    return { ink, radius, points: [-1, -0.6, 0, 0.6, 1].map((u) => [sx + dx * u, 0.03 * (1 - u * u * 2.4) + fold(sx + dx * u, sz + dz * u), sz + dz * u]) };
  };
  const yarn: Yarn[] = seen.filter((k) => k.row.form === "message" && k.row.by && k.row.by !== NORA && lanes.some((l) => l.by === k.row.by)).map((k) => stitch(k, k.row.by!, 0.13, 0.034));

  /* While people talk with each other their threads are one cord. */
  const talks = seen.filter(crowd).map((k) => {
    const from = Math.min(k.t, ...k.before.filter((l) => l.as === "cites").map((l) => l.from.t));
    const who = lanes.filter((l) => k.row.people.some((p) => p.id === l.by));
    return { x: x((from + k.t) / 2), wide: clamp((x(k.t) - x(from)) / 2, 0.42, 1.8), who, z: who.reduce((s, l) => s + l.z, 0) / who.length };
  }).filter((c) => c.who.length > 1);
  for (const { by, z } of lanes) {
    const mine = talks.filter((c) => c.who.some((l) => l.by === by)), luck = lot(by) * 6, points: P3[] = [];
    for (let px = back; px <= 0.35 + lot(by, 2) * 0.7; px += 0.06) {
      let sum = 0, tz = 0, ty = 0;
      for (const c of mine) {
        // The further it has to come, the sooner it sets out.
        const off = Math.abs(px - c.x), from = c.wide + 0.45 + Math.abs(c.z - z) * 0.5;
        if (off > from) continue;
        const w = ease(from, c.wide * 0.6, off), i = c.who.findIndex((l) => l.by === by), n = c.who.length;
        const a = (px - c.x) * 5.4 + (i / n) * Math.PI * 2, r = n > 2 ? 0.15 : 0.115;
        sum += w; tz += w * (c.z + r * Math.cos(a)); ty += w * r * (1 + Math.sin(a));
      }
      const free = Math.max(0, 1 - sum), all = Math.max(1, sum);
      const pz = (tz + free * (z + 0.24 * Math.sin(px * 0.5 + luck) + 0.1 * Math.sin(px * 1.27 + luck * 2))) / (free + sum);
      points.push([px, fold(px, pz) + 0.085 + ty / all, pz]);
    }
    yarn.push({ ink: by, radius: 0.085, points, loose: 1 });
  }

  /* Her own thread, matter by matter. */
  const hers: Hers[] = [], words: Placed[] = [], lit: Yarn[] = [], labels: Label[] = [], stops: Stop[] = [];
  const grow: number[][][] = [], fronts: number[][] = [], glows: number[] = [], nights: number[][] = [], needles: { from: number; to: number; at: (t: number) => P3 }[] = [], shown: number[][] = [], cools: number[] = [], backs: number[] = [];
  const cam: number[][] = [], hangs: { knot: Knot; aim: Knot; over: boolean; at: P3; chapter: number }[] = [];
  const far = slim ? 1.5 : 1;
  /** The eye stands off from what it looks at, `side` to the left, `up` and `out`. */
  const shoot = (t: number, look: P3, [side, up, out]: P3, blur: number) => cam.push([t, look[0] + side * far, look[1] + up * far, look[2] + out * far, ...look, blur]);
  /** Rows of room before the lanes, for her words. */
  const shelves: number[] = [], pitch = Math.max(2, ...sewn.flatMap((s) => [s.now.rows.length, s.was?.rows.length ?? 0])) * ROW + 1.3;
  const shelf = (from: number, to: number) => { let i = shelves.findIndex((end) => end < from); if (i < 0) i = shelves.push(-Infinity) - 1; shelves[i] = to; return i; };

  /** How long the eye takes to somewhere else, at least so long; on a long way it rises, or nothing on it could be seen. */
  const goes = (t: number, to: number, least: number) => {
    const from = cam.at(-1)![4]!, way = Math.abs(to - from), takes = Math.max(Math.min(least, 3), Math.min(3, 0.55 + 0.36 * Math.sqrt(way)));
    if (way > 9) shoot(t + takes * 0.5, [mix(from, to, 0.5), 0.1, 1.2], [-0.4, 4.6 + way * 0.16, 7.6 + way * 0.16], 0.7);
    return takes;
  };

  shoot(0, [-7.5, 0, 0.6], [0, 12.5, 17.5], 0.35);
  shoot(1.6, [-8, 0, 0.8], [0, 11.8, 16.4], 0.4);
  shown.push([0, 0]);
  let t = 2.5;
  chapters.forEach((c, n) => {
    // The first is told in full; after it one knows how it goes.
    const pace = n ? 0.78 : 1, { now: words_, was: before, reads } = sewn[n]!, h = hand(RADIUS), first = spot(c.said[0]!), ring = 0.36;
    const begins = t, at: number[][] = [];
    const mark = (when: number) => at.push([when, h.far]);
    h.start(first[0] - 1.7, first[1] + ring);
    at.push([t, 0]);
    const heard: number[] = [];
    let was = first[0] - 1.7;
    for (const k of c.said) {
      const [sx, sz] = spot(k), way = Math.abs(sx - was);
      h.sew([sx, sz + ring]);
      const arrives = t + goes(t, sx, (k === c.said[0] ? 1 : 0.7 + 0.34 * Math.sqrt(way)) * (0.5 + pace / 2));
      mark(arrives);
      shoot(arrives, [sx + 0.5, 0.15, mix(sz, 2.4, 0.4)], [-0.7, 4.5, 7.2], 0.95);
      shown.push([arrives, k.t - g.present]);
      heard.push(arrives);
      lit.push(stitch(k, k.row.by!, 0.24, 0.055));
      glows.push(arrives - 0.15);
      h.round(ring);
      t = arrives + 0.7 * pace;
      mark(t);
      was = sx;
    }
    /* She takes it together in a knot, and says it in words that stay in the cloth. */
    const kx = Math.max(x(c.belief.t), was + 1.5), row = shelf(kx - 1, kx + Math.max(words_.wide, before?.wide ?? 0) + 2.4), kz = NEAR + 1.75 + row * pitch;
    const tight = { high: 0.34, medium: 0.4, low: 0.5 }[sureOf(c.belief.row)], broad = Math.max(words_.wide, before?.wide ?? 0);
    h.sew([kx, kz]);
    const ties = t + goes(t, kx, 0.6 + 0.3 * Math.sqrt(Math.abs(kx - was) + row * 2));
    mark(ties);
    const middle = h.tie(tight), tied = ties + 0.9 * pace;
    mark(tied);
    h.sew([kx + tight * 2.2 + 0.6, kz]);
    h.dive();
    mark(tied + 0.45);
    const wx = kx + tight * 2.2 + 0.9, wz = kz - ROW * 0.62, high = Math.max(words_.rows.length, before?.rows.length ?? 0) * ROW;
    // A tall page has room for the words alone, a wide one for the knot as well.
    const west = slim ? wx - 0.45 : kx - 0.4, across = wx + broad + 0.4 - west, off = Math.max(7.2, fits(across)), mid: P3 = [west + across * 0.5, 0, wz + high * 0.5 + (reads ? 0.15 : -0.45)];
    shown.push([ties, c.belief.t - g.present]);
    shoot(ties, [mix(kx, mid[0], 0.55), 0, mid[2] - 0.5], [-0.3, off * 0.7 / far, off * 0.74 / far], 0.5);
    // What she believed until then is in the cloth from the start. It is read once more and unpicked before the new words are sewn.
    const total = (w: Sewn) => w.rows.reduce((a, b) => a + b, 0), old = before ? total(before) : 0, picks = tied + 0.8 + old / 22, bare = before ? picks + Math.max(0.6, old / 11) : tied;
    const sews = bare + 0.3, length = total(words_), done = sews + Math.max(1.3, length / (n ? 8 : 6.2)), rest = done + (reads ? 0.6 + reads : 1.15);
    if (before) shoot(tied + 0.4, mid, [0, off * 0.76 / far, off * 0.72 / far], 0.4);
    shoot(done, mid, [0, off * 0.74 / far, off * 0.7 / far], 0.4);
    shoot(rest, mid, [0, off * 0.73 / far, off * 0.69 / far], 0.4);
    shown.push([rest, c.belief.t - g.present]);
    if (before) (fronts.push([-2, -1, old, picks, bare]), words.push({ ...before, x: wx, z: wz }));
    fronts.push([sews, done, length]);
    // It goes under the words that are there already, never across them.
    const there = words.slice(0, before ? -1 : undefined);
    const way: Way = { ...wayOf(h.points), under: h.points.map(([px, , pz]) => there.some((w) => px > w.x - 0.3 && px < w.x + w.wide + 0.2 && pz > w.z - 0.1 && pz < w.z + w.rows.length * ROW + 0.1)) };
    words.push({ ...words_, x: wx, z: wz });
    const along = track(at.map(([when, len]) => [when!, len!]));
    grow.push(at);
    hers.push({ way, radius: RADIUS, ink: "petal" });
    cools.push(done);
    backs.push(LASTS);
    needles.push({ from: begins, to: tied + 0.45, at: (when) => placeOn(way, along(when)[0]!) });
    const along_ = ({ rows }: Sewn, at_: number): P3 => {
      let left = at_, i = 0;
      while (i < rows.length - 1 && left > rows[i]!) left -= rows[i++]!;
      return [wx + clamp(left, 0, rows[i]!), 0.25, wz + (i + 0.55) * ROW];
    };
    if (before) needles.push({ from: picks - 0.2, to: bare + 0.1, at: (when) => along_(before, (1 - clamp((when - picks) / (bare - picks))) * old) });
    needles.push({ from: before ? bare + 0.1 : tied + 0.45, to: done + 0.2, at: (when) => along_(words_, ((when - sews) / (done - sews)) * length) });
    c.said.forEach((k, i) => labels.push({ kind: "said", knot: k, at: [spot(k)[0], 0.2, spot(k)[1]], from: heard[i]! - 0.2, to: Math.min(ties + 0.35, (heard[i + 1] ?? Infinity) + 1.1), chapter: n }));
    labels.push({ kind: "belief", knot: c.belief, at: [middle[0] - tight, 0.1, kz - ROW * 1.05], from: tied, to: rest + 0.4, chapter: n });
    if (reads) labels.push({ kind: "note", knot: c.belief, at: [wx, 0, wz + words_.rows.length * ROW + 0.12], from: done - 0.25, to: rest + 0.3, chapter: n });
    stops.push({ from: begins, at: rest, knot: c.belief, says: "belief" });
    t = rest;

    /* What she means to do has not come down yet: it hangs over the days that are not woven. What is over lies closed on the day it ended. */
    if (c.comes) {
      const { knot: comes, on: comesOn, over: isOver } = c.comes;
      const dx = x(comesOn), over = comes.row.people.map((p) => laneOf(p.id)), dz = (over.length ? over.reduce((a, b) => a + b, 0) / over.length : 0) + (lot(comes.row.id) - 0.5) * 0.8;
      // A plan with an earlier day lands on that one first, and is drawn over from there.
      const was = isOver ? null : dayBefore(comes), px = was === null || Math.abs(was - comesOn) < 1 / 24 || Math.abs(was - g.present) > 30 ? null : x(was);
      if (px !== null) {
        const { way: old_, lands: at_ } = arch([middle[0], middle[1]], [px, dz], 0.62, RADIUS), there_ = t + 0.95 + 0.14 * Math.sqrt(Math.abs(px - middle[0])), leaves = there_ + 1;
        const span = Math.abs(px - middle[0]);
        shoot(there_ + 0.2, [mix(px, dx, 0.35), 0.4, dz + 0.4], [-0.9, 3.9 + span * 0.05, 7 + Math.abs(px - dx) * 0.35], 0.7);
        shoot(leaves, [mix(px, dx, 0.35), 0.4, dz + 0.4], [-0.9, 3.9 + span * 0.05, 7 + Math.abs(px - dx) * 0.35], 0.7);
        const back_ = [[t, 0], [there_, at_], [there_ + 0.55, old_.length], [leaves, old_.length], [leaves + 0.9, 0]];
        grow.push(back_);
        hers.push({ way: old_, radius: RADIUS * 0.9, ink: "copper" });
        cools.push(leaves);
        backs.push(LASTS);
        const fly = track(back_);
        needles.push({ from: t, to: leaves + 0.35, at: (when) => placeOn(old_, fly(when)[0]!) });
        shown.push([there_, was! - g.present]);
        labels.push({ kind: "plan", knot: comes, aim: c.aim, over: false, moved: true, at: [px, 0.3, dz], from: there_, to: leaves + 0.3, chapter: n });
        t = leaves + 0.35;
      }
      const { way: reach, lands } = arch([middle[0], middle[1]], [dx, dz], 0.62, RADIUS, isOver), flies = 1.05 + 0.18 * Math.sqrt(Math.abs(dx - middle[0])), down = t + flies, closed = down + 0.7, holds = closed + 1.2 * pace;
      const span = Math.abs(dx - middle[0]);
      shoot(t + flies * 0.52, [mix(middle[0], dx, 0.55), 1, mix(middle[1], dz, 0.6)], [-0.8, 3.4 + span * 0.2, 7.4 + span * 0.36], 0.5);
      shoot(down + 0.25, [dx + 0.2, 0.35, dz + 0.3], [-1.5, 3.7, 6.6], 1.05);
      shoot(holds, [dx + 0.2, 0.35, dz + 0.3], [-1, 3.5, 6.2], 1.05);
      grow.push([[t, 0], [down, lands], [closed, reach.length]]);
      const fly = track([[t, 0], [down, lands], [closed, reach.length]]);
      hers.push({ way: reach, radius: RADIUS * 0.9, ink: isOver ? "indigo" : "copper" });
      cools.push(closed);
      backs.push(holds);
      needles.push({ from: t, to: holds, at: (when) => placeOn(reach, fly(when)[0]!) });
      shown.push([down, comesOn - g.present], [holds, comesOn - g.present]);
      labels.push({ kind: "plan", knot: comes, aim: c.aim, over: isOver, at: [dx, 0.3, dz], from: down + 0.1, to: holds + 0.5, chapter: n });
      hangs.push({ knot: comes, aim: c.aim, over: isOver, at: [dx, 0.3, dz], chapter: n });
      stops.push({ from: rest + 0.01, at: holds, knot: comes, says: "plan" });
      t = holds;
    }
    t += 0.4;
  });

  /* Morning: all of it from above, and what is still in the air. */
  const last = Math.max(...hers.map((o) => o.way.points.at(-1)![0]), 0), from = Math.min(...words.map((w) => w.x)) - 2;
  const near = Math.max(NEAR + 1.75, ...words.map((w) => w.z + w.rows.length * ROW)) + 0.6, middle = mix(from, last, 0.5), span = last - from + 5, deep = near - laneOf(null), off = clamp(Math.max(fits(span), deep * 1.62), 15, slim ? 72 : 54), centre = mix(laneOf(null), near, 0.5);
  const morning = t, ends = t + 5.6;
  hangs.forEach((h) => labels.push({ kind: "plan", ...h, from: morning + 1.8, to: LASTS }));
  shoot(morning + 3.2, [middle, 0, centre], [0, off * 0.6 / far, off * 0.8 / far], 0.3);
  shoot(ends, [middle, 0, centre], [0, off * 0.57 / far, off * 0.78 / far], 0.3);
  stops.push({ from: morning, at: ends, knot: null, says: "end" });
  shown.push([morning + 1.5, 0]);
  nights.push(dark ? [0, 0.78] : [0, 0], [1.1, dark ? 0.9 : 0.5], [2.3, 1], [morning + 0.3, 1], [morning + 1.8, 0.5], [morning + 3.2, dark ? 0.42 : 0]);
  lanes.forEach((l) => labels.push({ kind: "who", id: l.by, z: l.z, from: 0.2, to: 2.6 }, { kind: "who", id: l.by, z: l.z, from: morning + 2.6, to: LASTS }));
  const minutes = minuteOf(now), midnight = (-minutes / 1440) * days, top = laneOf(null) - 0.2;
  for (let d = Math.floor((back + 8) / days); d * days < last + days; d++) {
    const px = midnight + (d + 0.5) * days, day: Label = { kind: "day", ms: now + (px / days) * DAY, at: [px, 0, top], from: 0.5, to: LASTS };
    labels.push(day);
  }

  // What hangs furthest off has the first place, and what is nearer makes room.
  labels.sort((a, b) => (a.kind === "plan" && b.kind === "plan" ? b.at[0] - a.at[0] : 0));

  const eyes = track(cam), night = track(nights), day = track(shown), grows = grow.map(track);
  const all = hers.map((o) => o.way.length);
  return {
    ends, stops, labels, yarn, hers, words, lit,
    cloth: { x0: back - 6, x1: Math.max(last, 6) + 14, z0: laneOf(null) - 7, z1: near + 7, midnight, day: days, hem: [NEAR + 0.75, Math.max(0, ...words.map((w) => w.x + w.wide)) + 0.7] },
    at(when) {
      const s = eyes(when), dim = night(when)[0]!, on = needles.find((n) => when >= n.from && when < n.to);
      const needle = on?.at(when) ?? [0, 0, 0], warm = ease(0.5, 1, dim);
      return {
        eye: [s[0]!, s[1]!, s[2]!], look: [s[3]!, s[4]!, s[5]!], blur: s[6]!, night: dim, day: day(when)[0]!,
        hers: grows.map((of, i) => ({ grown: Math.min(all[i]!, of(when)[0]!), glow: warm * mix(1, 0.42, ease(cools[i]!, cools[i]! + 2.5, when)), thick: mix(1, 0.16, ease(backs[i]!, backs[i]! + 0.7, when) * (1 - ease(morning + 0.4, morning + 2, when))) })),
        sewn: fronts.map(([a, b, length, picks, bare]) => ({ front: clamp((when - a!) / (b! - a!)) * (picks === undefined ? 1 : 1 - clamp((when - picks) / (bare! - picks))) * length!, glow: warm * (picks === undefined ? 1 : 0.55) })),
        lit: glows.map((a) => ease(a, a + 0.4, when) * mix(0.15, 1, warm)),
        needle, light: on ? warm * ease(on.from, on.from + 0.3, when) : 0,
      };
    },
  };
}
