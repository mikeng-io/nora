// The graph on the page: where it is looked at from, which rows are lit and where they are led, and when it is drawn.
import { isDark } from "../shell/dark";
import { DRIFT, onStill, still, watch } from "../thread/pace";
import { poseFor } from "../thread/poses";
import type { Pose } from "../thread/strands";
import { lineOf, markOf, palette, reachOf, strips, type Paint } from "./cloth";
import { dayAt, daysIn, holding, see, toward, type Eye } from "./eye";
import { loom, type Cloth } from "./loom";
import type { Graph, Knot, Link } from "./model";

export type Room = { left: number; right: number; top: number; bottom: number };
/** The rows that are lit, how much larger than usual, and the lines between them; the rest goes back behind a veil. */
export type Show = {
  knots: ReadonlyMap<Knot, number>; links: Iterable<Link>; veil: number;
  /** The one a hand is on: its lines are struck like strings. */
  struck?: Knot;
  /** Where on the page each row that is read there is led to; asked once a frame. */
  led?: () => Pins;
  /** New lines are drawn from what came first to what came of it, for as long as this takes in ms. */
  drawn?: number;
};
type Pins = ReadonlyMap<Knot, readonly [number, number]>;
/** Only this long can something take: nothing that is no number, or never ends, gets into the frames. */
const lasts = (ms: number) => ms > 0 && Number.isFinite(ms);
const EVEN = [1, 1, 1, 1] as const;
const NOTHING: Cloth = { lines: new Float32Array(0), high: 0, marks: new Float32Array(0) };
/** How long it takes for older days to be woven on, in ms. */
const ADDS = 1_400;
/** How many days before the middle one can still be made out where the past goes back until its days meet. */
const SIGHT = 90;
const soft = (u: number) => u * u * (3 - 2 * u);
const part = (a: number, b: number, by: number) => a + (b - a) * by;

/** `reached` hears of the earliest day in sight whenever a hand goes towards the past. */
export function scene(root: HTMLElement, canvas: HTMLCanvasElement, came: string, { drawn, gave, reached }: { drawn: (at: Scene) => void; gave: (up: boolean) => void; reached: (day: number) => void }) {
  const first = loom(canvas, 26);
  if (!first) return null;
  let brush = first;
  let graph: Graph | null = null, paint: Paint | null = null;
  let width = 1, height = 1, ease = 0;
  let room: Room = { left: 0, right: 0, top: 0, bottom: 0 };
  let eye: Eye = { t: 0, day: 30, high: 400, deep: 50, yaw: 0.9, tilt: 0.5, far: 900, x: 0, y: 0 };
  let whole = eye;
  let flight: { from: Eye; to: Eye; at: number; ms: number; dip: number } | null = null;
  let sweep: { from: number; to: number; at: number; ms: number; following: boolean } | null = null;
  let slide = { x: 0, speed: 0 };
  /** The moment shown, whether it is now and goes on with it, and the day all of it is woven from, on its way to the first. */
  let moment = 0, now = true, far = 0, adds: { from: number; at: number } | null = null;
  let wound = 1, unwinding = 0;
  let veil = 1, only: readonly [number, number, number, number] = EVEN;
  let show: Show | null = null, since = 0;
  let pose: Pose = poseFor(came, { left: 0, top: 0, width: 1, height: 1 });
  let time = 40, last = 0, beat = 0, frame = 0, gone = false, fresh = true, busy = false;
  /** What is or was lit: how much it shows, and where on the page it is on its way to or from. */
  const held = new Map<Knot, { x: number; y: number; led: number; shown: number; grow: number }>();
  const lines = new Map<Link, { shown: number; at: number }>();
  /** While a row is read, what is not among the words beside it stays out of the way of those that are. */
  const wants = (l: Link, on: Set<Link>, pins: Pins | undefined) => (!on.has(l) || (pins && !(pins.has(l.from) && pins.has(l.to))) ? 0 : 1);

  const fit = () => {
    const box = root.getBoundingClientRect();
    [width, height] = [box.width, box.height];
    brush.fit(width, height, ease ? 1 : Math.min(devicePixelRatio, 2));
    const main = document.querySelector(".main")?.getBoundingClientRect() ?? box;
    pose = poseFor(came, { left: main.left - box.left, top: 0, width: main.width, height });
    fresh = true;
  };
  const felt = watch((level) => { ease = level; fit(); ask(); });

  /** With many people each strip is narrower, so the ground is never deeper than it is for eight. */
  const thin = () => Math.min(1, 8 / (graph?.lanes.length || 1));
  /** All of it: what is still to come nearest, and the past going back until its days meet. A tall page looks along it, a wide one across. */
  function overview(): Eye {
    const wide = Math.max(1, width - room.left - room.right), tall = Math.max(1, height - room.top - room.bottom);
    const slim = Math.min(1, Math.max(0, (1.15 - wide / tall) / 0.65));
    const size = Math.min(1.3, Math.max(0.6, Math.min(tall / 680, wide / 720 + slim * 0.4)));
    return {
      t: graph?.present ?? 0, day: 36 * size, high: 470 * size, deep: 56 * size * thin(), yaw: part(0.86, 1.24, slim), tilt: part(0.5, 0.58, slim), far: part(1_000, 820, slim) * size,
      x: room.left + wide * part(0.7, 0.72, slim), y: height - room.bottom - tall * part(0.13, 0.15, slim),
    };
  }
  /** How the eye turns as it comes nearer: close by, a day is read straight on. */
  function turned(e: Eye): Eye {
    const near = soft(Math.min(1, Math.max(0, Math.log2(e.day / whole.day) / 2.6)));
    return { ...e, yaw: part(whole.yaw, 0, near), tilt: part(whole.tilt, 0.34, near), far: part(whole.far, 1900, near), high: whole.high * part(1, 1.4, near), deep: whole.deep * part(1, 1.5, near), y: part(whole.y, height - room.bottom - 40, near) };
  }
  const bounded = (e: Eye): Eye => {
    if (!graph) return e;
    const middle = part(room.left, width - room.right, 0.5), day = dayAt(e, middle, 0, 0);
    const kept = Math.min(graph.last, Math.max(graph.first, day));
    return kept === day ? e : { ...e, t: e.t + kept - day };
  };

  function look(to: Eye, ms = 0, dip = 0) {
    slide = { x: 0, speed: 0 };
    if (!Object.values(to).every(Number.isFinite)) return;
    if (!lasts(ms) || still()) (eye = to, flight = null);
    else flight = { from: eye, to, at: performance.now(), ms, dip };
    fresh = true;
    ask();
  }
  /** Brings a day under a point across the page. */
  function pull(day: number, x: number) {
    const was = eye.t;
    look(bounded(holding(eye, day, x)));
    if (eye.t < was) toPast();
  }
  const toPast = () => reached(Math.max(eye.t - SIGHT, dayAt(eye, room.left, 0, 0)));
  function zoom(by: number, x = part(room.left, width - room.right, 0.6), ms = 0, y = part(room.top, height - room.bottom, 0.5)) {
    const from = flight?.to ?? eye;
    // Near enough that a day fills the page, and no nearer: beyond that it is mostly empty between one row and the next.
    const most = Math.min(1_000, Math.max(560, width - room.left - room.right));
    const next = turned({ ...from, day: Math.min(Math.max(most, from.day), Math.max(whole.day * 0.55, from.day * by)) });
    // Coming nearer, the row nearest the hand stays where it is, or one soon looks at empty cloth between rows.
    const anchor = by > 1 ? closest(from, x, y) : null;
    const to = anchor ? holding(next, anchor.k.t, anchor.x, anchor.k.y, anchor.k.z) : holding(next, Math.min(graph?.last ?? 0, dayAt(from, x, 0, 0)), x);
    look(bounded(to), ms);
    if (by < 1) toPast();
  }
  /** The row on the page that is nearest a point of it, and how far across it stands. */
  function closest(e: Eye, x: number, y: number): { k: Knot; x: number } | null {
    let found: { k: Knot; x: number } | null = null, least = Infinity;
    for (const k of seen(room.left, width - room.right, e)) {
      const [px, py, w] = see(e, k.t, k.y, k.z), off = Math.hypot(px - x, py - y);
      if (off < least && w <= 4 && px >= room.left && px <= width - room.right && py >= room.top && py <= height - room.bottom) (found = { k, x: px }, least = off);
    }
    return found;
  }
  /** The eye that has a place in the graph at a point of the page. */
  function at(p: { t: number; y: number; z: number }, x: number, y: number, e: Partial<Eye>): Eye {
    const from = { ...eye, ...e, t: p.t, x: 0, y: 0 };
    const [sx, sy] = see(from, p.t, p.y, p.z);
    return { ...from, x: x - sx, y: y - sy };
  }

  function light(next: Show | null) {
    if (next?.struck !== show?.struck || !next) since = performance.now();
    show = next;
    for (const l of next?.links ?? []) if (!lines.get(l)?.shown) lines.set(l, { shown: 0.001, at: performance.now() });
    ask();
  }

  /** Every lit row and line a step nearer to where and how it should be. */
  function settle(dt: number, now: number): boolean {
    const by = still() ? 1 : 1 - Math.exp(-dt * 11), on = new Set(show?.links);
    const pins = show?.led?.();
    let busy = false;
    for (const k of show?.knots.keys() ?? []) if (!held.has(k)) held.set(k, { x: 0, y: 0, led: 0, shown: 0, grow: 1 });
    for (const [k, h] of held) {
      const to = pins?.get(k), grow = pins && !to ? undefined : show?.knots.get(k);
      const [px, py] = see(eye, k.t, k.y, k.z);
      if (!h.shown) (h.x = px, h.y = py);
      const way = still() ? 1 : 1 - Math.exp(-dt * 7.5);
      if (to) (h.x += (to[0] - h.x) * way, h.y += (to[1] - h.y) * way);
      else if (h.led < 0.02) (h.x = px, h.y = py);
      h.led += ((to ? 1 : 0) - h.led) * way;
      h.shown += ((grow ? 1 : 0) - h.shown) * by;
      h.grow += ((grow ?? 1) - h.grow) * by;
      if (to ? Math.hypot(to[0] - h.x, to[1] - h.y) > 0.3 || h.led < 0.997 : h.led > 0.003) busy = true;
      if (Math.abs((grow ? 1 : 0) - h.shown) > 0.01) busy = true;
      else if (!grow) held.delete(k);
    }
    for (const [l, s] of lines) {
      const to = wants(l, on, pins);
      s.shown += (to - s.shown) * by;
      if (Math.abs(to - s.shown) > 0.01 || (show?.drawn && now - s.at < show.drawn)) busy = true;
      else if (!on.has(l)) lines.delete(l);
    }
    const back = (show?.veil ?? 1) - veil;
    veil += back * (still() ? 1 : 1 - Math.exp(-dt * 6));
    if (Math.abs(back) > 0.003) busy = fresh = true;
    return busy || (!!show?.struck && now - since < 1_500);
  }

  function litNumbers(g: Graph, now: number): [Float32Array, Float32Array] {
    const l: number[] = [], m: number[] = [];
    const seconds = (now - since) / 1000;
    const pluck = show?.struck && !still() ? Math.exp(-seconds * 3.6) * Math.min(1, seconds * 14) : 0;
    for (const [link, s] of lines) {
      const a = held.get(link.from), b = held.get(link.to);
      if (!a || !b) continue;
      const wide = (link.as === "cites" ? 1.3 : 1.9) * (show?.drawn ? 1.35 : 1);
      l.push(...lineOf(g.people, link, { ends: [a.x, a.y, b.x, b.y], led: Math.max(a.led, b.led), strength: 0.95 * s.shown * Math.min(a.shown, b.shown), drawn: show?.drawn && !still() ? soft(Math.min(1, (now - s.at) / show.drawn)) : 1, pluck, wide }));
    }
    for (const [k, h] of held) {
      if (h.led < 0.5) l.push(...(reachOf(g.people, k, 0.95 * h.shown * (1 - h.led * 2), 1.9) ?? []));
      m.push(...markOf(g.people, k, h.grow, [h.x, h.y, h.led, h.shown]));
    }
    return [new Float32Array(l), new Float32Array(m)];
  }

  const paintOnce = (t: number) => {
    frame = 0;
    const gap = last ? t - last : 16;
    const held_ = still() || ease === 2;
    if (beat) felt(t - beat);
    beat = t;
    const moving = !!flight || !!sweep || !!adds || Math.abs(slide.speed) > 0.02 || (!!graph && wound > 0) || busy || fresh;
    // The first frame after a rest is always drawn: there is nothing yet to wait out.
    if (!held_ && !moving && last && gap < DRIFT) return ask();
    last = t;
    const dt = Math.min(gap, 64) / 1000;
    if (!held_) time += dt;
    if (flight) {
      const u = still() ? 1 : Math.min(1, Math.max(0, (t - flight.at) / flight.ms));
      eye = u === 1 ? flight.to : toward(flight.from, flight.to, soft(u));
      if (flight.dip && u < 1) eye = { ...eye, day: eye.day * (1 - flight.dip * Math.sin(u * Math.PI)) };
      if (u === 1) flight = null;
      fresh = true;
    } else if (Math.abs(slide.speed) > 0.02) {
      const { x, speed } = slide;
      const slower = speed * Math.exp(-dt * 4.5);
      pull(dayAt(eye, x, 0, 0), x + speed * gap);
      slide = { x, speed: slower };
    }
    if (sweep) {
      const u = still() ? 1 : Math.min(1, Math.max(0, (t - sweep.at) / sweep.ms));
      api.seek(u === 1 ? sweep.to : part(sweep.from, sweep.to, u), sweep.following);
      if (u === 1) sweep = null;
    }
    if (adds && graph) {
      const u = held_ ? 1 : Math.min(1, Math.max(0, (t - adds.at) / ADDS));
      far = part(adds.from, graph.first - 1, u * (2 - u));
      if (u === 1) adds = null;
      fresh = true;
    }
    if (graph && wound > 0) {
      unwinding += dt;
      wound = held_ ? 0 : 1 - soft(Math.min(1, unwinding / 1.8));
      fresh = true;
    }
    busy = settle(dt, t);
    if (paint && graph) {
      const zoomed = Math.min(2.3, Math.max(0.9, (eye.day / whole.day) ** 0.3)) * Math.min(1.2, Math.max(0.85, whole.high / 460));
      brush.draw({ eye, moment, now: graph.present, far, veil, only, wound, pose, first: graph.first, time, zoom: zoomed }, strips(graph, paint, far, moment), ...litNumbers(graph, t), fresh, paint.night);
      fresh = false;
      drawn(api);
    }
    // At rest only what is still open drifts, so without it nothing runs.
    const drifts = !held_ && !!graph?.air.marks.length && now && veil > 0.02;
    if (flight || sweep || adds || busy || Math.abs(slide.speed) > 0.02 || (graph && wound > 0) || drifts) ask();
    // Something above may have asked already, and one frame is all there is to wait for.
    if (!frame) last = beat = 0;
  };
  const ask = () => { if (!frame && !gone && !document.hidden) frame = requestAnimationFrame(paintOnce); };

  /** The rows that may be on the page between two points across it, by time; they stop at the moment shown. */
  function* seen(left: number, right: number, by = eye): Generator<Knot> {
    if (!graph) return;
    const { knots, lanes } = graph, [from, to] = daysIn(by, left, right, lanes.length);
    let low = 0, high = knots.length;
    while (low < high) { const mid = (low + high) >> 1; if (knots[mid]!.t < from) low = mid + 1; else high = mid; }
    for (; low < knots.length; low++) {
      const k = knots[low]!;
      if (k.t > to || k.t > moment) return;
      yield k;
    }
  }
  /** The rows around a point of the page, the one that a finger or a pointer means most first, and how far off each is. */
  function near(x: number, y: number, within: number): { k: Knot; off: number }[] {
    const found: { k: Knot; off: number }[] = [];
    for (const k of seen(x - within, x + within)) {
      if (k.faint) continue;
      const [px, py, w] = see(eye, k.t, k.y, k.z);
      if (Math.abs(px - x) > within || Math.abs(py - y) > within || w > 4) continue;
      // What she made of it is easier to mean than one stitch among hundreds.
      found.push({ k, off: Math.hypot(px - x, py - y) * Math.max(1, w) + (k.row.kind === "item" ? 5 : k.row.kind === "aggregate" ? 3 : 0) });
    }
    return found.sort((a, b) => a.off - b.off);
  }

  // The browser may take the drawing surface away, and gives it back empty.
  const lose = (e: Event) => { e.preventDefault(); gone = true; cancelAnimationFrame(frame); frame = 0; gave(true); };
  const regain = () => { gone = false; brush = loom(canvas, 26) ?? brush; fit(); api.colour(); if (graph) brush.load(graph.layers, graph.air); gave(false); ask(); };
  canvas.addEventListener("webglcontextlost", lose);
  canvas.addEventListener("webglcontextrestored", regain);
  const off = onStill(() => { fresh = true; ask(); });
  document.addEventListener("visibilitychange", ask);

  const api = {
    get eye() { return eye; }, get whole() { return whole; }, get room() { return room; }, get size() { return [width, height] as const; },
    get moment() { return moment; }, get now() { return now; }, get wound() { return wound; }, get veil() { return veil; }, get thin() { return thin(); }, get flying() { return !!flight || !!sweep; },
    /** The rows that are lit, the one a hand is on among them. */
    get lit() { return show?.knots; }, get struck() { return show?.struck; },
    /** Whether it is being woven by itself. */
    get running() { return !!sweep; },
    see: (t: number, y: number, z: number) => see(eye, t, y, z),
    colour() { paint = palette(canvas, graph, isDark()); brush.ink(paint.inks); fresh = true; ask(); },
    /** Shows a graph, or the same one with more in it: then nothing that was there moves, and what is older is woven on. */
    hold(g: Graph) {
      const was = graph;
      graph = g;
      brush.load(g.layers, g.air);
      api.colour();
      if (now) moment = g.present;
      if (was) {
        if (g.first < was.first) adds = { from: far, at: performance.now() };
        const next = { ...whole, t: g.present };
        if (flight?.to === whole) flight = { ...flight, to: next };
        else if (eye === whole) eye = next;
        whole = next;
        return;
      }
      far = g.first - 1;
      whole = overview();
      // It opens from above, where the ribbon lies flat, and comes down to where the arches stand.
      eye = { ...whole, tilt: 1.1, yaw: whole.yaw - 0.35, day: whole.day * 0.7 };
      look(whole, 1_900);
    },
    /** Nothing of it may be seen any more. The next graph opens like the first. */
    bare() {
      graph = show = adds = null;
      held.clear();
      lines.clear();
      brush.load([], NOTHING);
      brush.clear();
    },
    /** The page has another size, or something else lies over it: then only what lay over it moved, and the picture glides to make room. */
    resize(to: Room) {
      const box = root.getBoundingClientRect(), other = box.width !== width || box.height !== height;
      const all = (flight?.to ?? eye) === whole;
      const moved = (Object.keys(to) as (keyof Room)[]).some((k) => to[k] !== room[k]);
      if (!other && !moved) return;
      room = to;
      if (other) fit();
      if (graph) {
        whole = overview();
        if (flight && all) flight = { ...flight, to: whole };
        else if (!flight) {
          const next = all ? whole : bounded(turned({ ...eye, x: whole.x }));
          if (other) eye = next;
          else look(next, 420);
        }
      }
      ask();
    },
    look, zoom, pull, seen, near, light, at, ask, toPast,
    all(ms = 1_100) {
      sweep = null;
      api.seek(graph?.present ?? 0);
      look(whole, ms);
    },
    glide(x: number, speed: number) { slide = { x, speed: still() ? 0 : speed }; ask(); },
    /** Shows another moment, no later than now, and goes with it: the edge of what is woven stays where it was. */
    seek(day: number, following = false) {
      if (!Number.isFinite(day)) return;
      const to = Math.min(graph?.present ?? 0, day);
      if (following) { flight = null; eye = { ...eye, t: eye.t + to - moment }; }
      moment = to;
      now = to === (graph?.present ?? 0);
      fresh = true;
      ask();
    },
    /** Weaves it from one day to another. */
    run(from: number, to: number, ms: number, following = true) {
      api.seek(from, following);
      if (still() || !lasts(ms)) return api.seek(to, following);
      sweep = { from, to, at: performance.now(), ms, following };
      ask();
    },
    halt() { sweep = null; ask(); },
    favour(kinds: typeof only | null) { only = kinds ?? EVEN; fresh = true; ask(); },
    close() {
      gone = true;
      cancelAnimationFrame(frame);
      canvas.removeEventListener("webglcontextlost", lose);
      canvas.removeEventListener("webglcontextrestored", regain);
      off();
      document.removeEventListener("visibilitychange", ask);
    },
  };
  fit();
  return api;
}
export type Scene = NonNullable<ReturnType<typeof scene>>;
