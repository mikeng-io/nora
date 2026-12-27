// What makes the flower move like something alive. Every petal and the whole of her hang on springs; this file says where the springs
// pull: how she holds herself in each mood, how her petals follow her voice, and the gesture she is making (gestures.ts).
// Petals in order: top, left, low left, low right, right; each listens to its own part of a voice.
import { BANDS, type Ear } from "./ear";
import { asks, GESTURES, LEFT, LOW_LEFT, LOW_RIGHT, RIGHT, TOP, type GestureName } from "./gestures";
import type { Mood } from "./conduct";

const N = 5, HEARS = [0.9, 0.59, 0.25, 0.24, 0.61];
const WAY: [x: number, y: number][] = [[0.03, 1], [-0.96, 0.27], [-0.67, -0.74], [0.54, -0.84], [0.98, 0.21]];
type Point = [x: number, y: number];
type Spring = { at: number; go: number };
/** How much of her is in each mood. They pass into one another. */
export type Weights = Record<Mood, number>;

const spring = (at: number): Spring => ({ at, go: 0 });
const pull = (x: Spring, to: number, stiff: number, damp: number, dt: number) => { x.go += ((to - x.at) * stiff - x.go * damp) * dt; x.at += x.go * dt; };
const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v));
const chance = (a: number, b: number) => a + Math.random() * (b - a);

/** The petal that points most to a place, and how far it would have to swing to reach it. */
function nearest([x, y]: Point): { petal: number; swing: number } {
  let petal = 0, best = -Infinity;
  WAY.forEach(([a, b], k) => { const c = a * x + b * y; if (c > best) { best = c; petal = k; } });
  const [a, b] = WAY[petal]!;
  return { petal, swing: Math.atan2(a * y - b * x, best) };
}

export type Body = ReturnType<typeof makeBody>;
export function makeBody(ear: Ear) {
  const five = (at: number) => HEARS.map(() => spring(at));
  const open = five(1.5), curl = five(0.9), swing = five(0), reach = five(0), glow = five(0);
  const yaw = spring(0), pitch = spring(0), roll = spring(0), cup = spring(1.1), lean = spring(1.08), x = spring(0), y = spring(0), z = spring(0);
  const ask = asks();
  type Doing = { name: GestureName; t: number; side: number };
  let doing: Doing | null = null, soon: { name: GestureName; side: number; wait: number }[] = [], strokes: { on: number[]; age: number; big: number }[] = [], pokes: number[] = [];
  let hand = 1, beat = -9, quiet = 0, spoke = 0, idle = 0, next = 6, shiver = 5, woke = 0, stance = { side: 1, roll: 0.05, yaw: 0, x: 0 };
  /** Light sent into the net: all round, or one way. */
  const send = (way: Point | null, big: number) => { body.cast.pop(); body.cast.unshift([way?.[0] ?? 0, way?.[1] ?? 0, 0, big]); };

  const body = {
    open: new Array<number>(N).fill(1.5), curl: new Array<number>(N).fill(0.9), arm: new Array<number>(N * 3).fill(0), cup: 1, lean: 1,
    turn: [1, 0, 0, 0, 1, 0, 0, 0, 1], shift: [0, 0, 0], touch: [0, 0, 9], cast: Array.from({ length: 3 }, () => [0, 0, 9, 0]), flash: 0,
    /** Where a hand is on the page, -1 to 1 each way, and where that is beside her; null while nobody moves it. */
    look: null as Point | null, near: null as Point | null,
    /** The word she is at. */
    at: null as Point | null,
    /** Which petal reaches for it, or none. */
    toward: -1,
    /** Makes no gesture, for one who asked for less motion. */
    still: false,
    get doing() { return doing?.name ?? null; },
    /** Back to a bud, from which she opens. */
    close() {
      for (const p of open) Object.assign(p, spring(1.5));
      for (const p of curl) Object.assign(p, spring(0.9));
      lean.at = 1.25; woke = 0; doing = null; soon = [];
    },
    /** A gesture now, or some seconds from now. */
    gesture(name: GestureName, side = 0, wait = 0) {
      if (body.still) return;
      if (wait > 0) return void soon.push({ name, side, wait });
      doing = { name, t: 0, side: side || (Math.random() < 0.5 ? 1 : -1) };
      idle = 0;
    },
    /** Drops what she was about to do. */
    drop() { soon = []; doing = null; strokes = []; },
    /** A finger at a, b on the flower: the petal there gives way, the others start. Often in a row, it tickles. */
    poke(a: number, b: number) {
      if (body.still) return;
      body.touch = [a, b, 0];
      const r = Math.hypot(a, b) || 1, at = performance.now();
      WAY.forEach(([p, q], k) => {
        const there = (p * a + q * b) / r > 0.8;
        open[k]!.go += there ? -5.5 : 1.6; curl[k]!.go += there ? 5 : -1; swing[k]!.go += there ? 0 : (p * b - q * a) * 1.2;
      });
      yaw.go += a * 1.6; pitch.go -= b * 1.6;
      pokes = pokes.filter((t) => at - t < 2_200).concat(at);
      if (pokes.length > 2) { pokes = []; body.gesture("laugh"); }
    },
    step(dt: number, t: number, w: Weights, mood: Mood, seek: number) {
      const heard = HEARS.map((c) => { let sum = 0; for (let b = -2; b <= 2; b++) sum += ear.now[clamp(Math.round(c * BANDS) + b, 0, BANDS - 1)]!; return Math.min(1, (sum / 5) * 1.7); });
      const breath = Math.sin(t * 1.35) * 0.6 + Math.sin(t * 0.83 + 1) * 0.4;
      woke += dt; shiver -= dt; idle += dt;

      // What she does without being told.
      if (ear.level < 0.09) quiet += dt; else {
        // A new sentence: she shifts her weight.
        if (quiet > 0.24 && mood === "speaking") stance = { side: -stance.side, roll: -stance.side * chance(0.04, 0.12), yaw: stance.side * chance(0.04, 0.17), x: stance.side * chance(0.01, 0.05) };
        quiet = 0;
        if (mood === "listening") spoke += dt;
      }
      // They paused: she shows that she follows.
      if (mood === "listening" && spoke > 0.7 && quiet > 0.2) { spoke = 0; body.gesture("mm"); }
      if (mood === "thinking" && !doing && idle > 0.35 && seek < 0.5) body.gesture("ponder", (hand = -hand));
      if (mood === "awake" && !doing && idle > next) { body.gesture(Math.random() < 0.34 ? "stretch" : "peek"); next = chance(4, 8); }
      for (const g of soon) g.wait -= dt;
      const due = soon.find((g) => g.wait <= 0);
      if (due) { soon = soon.filter((g) => g !== due); body.gesture(due.name, due.side); }

      // Her hands beat the time of what she says: each strong syllable moves one of them, never the same twice.
      const last = ear.beat;
      if (mood === "speaking" && last.at !== beat && last.big > 0.22 && !(strokes[0] && strokes[0].age < 0.24)) {
        beat = last.at;
        const s = stance.side, arm = s > 0 ? RIGHT : LEFT, other = s > 0 ? LEFT : RIGHT, low = s > 0 ? LOW_RIGHT : LOW_LEFT;
        const which = [[arm], [low], [other], [LEFT, RIGHT], [arm, TOP]].filter((k) => k.join() !== strokes[0]?.on.join());
        strokes = [{ on: which[Math.floor(Math.random() * which.length)]!, age: 0, big: Math.min(1, 0.45 + last.big * 0.8) }, ...strokes].slice(0, 3);
      }
      for (const s of strokes) s.age += dt;

      ask.clear();
      if (doing) {
        const { name, side, t: was } = doing, now = (doing.t += dt), { play, cast = [], flash = [], long } = GESTURES[name];
        const passed = (at: number) => was <= at && now > at;
        play(ask, now, side);
        for (const [at, way, big] of cast) if (passed(at)) send(way && way(side), big);
        for (const [at, big] of flash) if (passed(at)) body.flash = Math.max(body.flash, big);
        if (now > long) { doing = null; idle = 0; }
      }
      body.flash *= Math.exp(-dt * 3.2);
      for (const c of body.cast) c[2] = Math.min(9, c[2]! + dt);

      // Looking something up: the petal nearest to the word reaches for it, and she turns that way.
      const word = body.at && seek > 0.05 ? nearest(body.at) : null, toward = (body.toward = word?.petal ?? -1), turnTo = clamp(word?.swing ?? 0, -0.6, 0.6);
      // A hand near her: the closest petal leans to it, as to one held out.
      const far = body.near ? Math.hypot(...body.near) : Infinity, hands = far < 1.9 && !doing && !body.still && w.awake + w.listening > 0.5 ? nearest(body.near!) : null;
      const friend = hands?.petal ?? -1, lent = clamp(hands?.swing ?? 0, -0.4, 0.4) * clamp((far - 0.35) * 2, 0, 1);

      const start = shiver < 0; // now and then a small shiver, never at a set beat
      if (start) shiver = chance(4, 10);
      const think = w.thinking * (1 - seek), hunt = w.thinking * seek, most = Math.max(...ask.w), calm = 1 - 0.65 * most;
      const look = body.look, own = 1 - 0.6 * Math.min(1, most + seek), facing = 1 - 0.8 * w.listening; // whoever speaks to her has her face
      const idleX = (0.16 * Math.sin(t * 0.37) + 0.09 * Math.sin(t * 0.91 + 2)) * facing, idleY = (0.09 * Math.sin(t * 0.43 + 1) + 0.05 * Math.sin(t * 1.13)) * facing;
      const nod = w.speaking * ear.soft * 0.13 * Math.sin(t * 2.6) * calm, say = w.speaking * calm, s = 34, m = 7.4;
      const wx = body.at ? clamp(body.at[0] * 0.34, -0.55, 0.55) * seek : 0, wy = body.at ? clamp(-body.at[1] * 0.26, -0.35, 0.35) * seek : 0;
      const d = dt / 3;
      for (let part = 0; part < 3; part++) {
        for (let k = 0; k < N; k++) {
          const turn = k * 1.2566, v = heard[k]!, u = clamp((woke - 0.5 - k * 0.22) / 1.5, 0, 1), out = u * u * (3 - 2 * u); // one petal after another
          let to = w.awake * (0.2 + 0.09 * breath + 0.05 * Math.sin(t * 0.61 + turn * 2)) + w.listening * (0.38 + 0.05 * breath + 0.22 * v)
            + think * (0.9 + 0.2 * Math.sin(t * 1.2 - turn)) + hunt * (0.56 + 0.06 * Math.sin(t * 2 - turn)) + w.speaking * (0.16 - 0.55 * v + 0.05 * breath);
          let bend = w.awake * (-0.35 + 0.1 * breath) + w.listening * (0.12 - 0.2 * v) + think * (0.42 + 0.2 * Math.sin(t * 1.2 - turn - 0.7)) + hunt * 0.1 + w.speaking * (-0.24 - 0.52 * v);
          let side = 0.04 * Math.sin(t * 0.7 + turn * 3), long = 0, lit = 0;
          for (const stroke of strokes) if (stroke.on.includes(k)) {
            const g = stroke.age / 0.17, e = g * Math.exp(1 - g) * stroke.big * calm, up = k === RIGHT || k === LOW_RIGHT ? 1 : k === TOP ? stance.side * 0.4 : -1;
            side += up * 0.42 * e; long += 0.11 * e; lit += 0.45 * e; to -= 0.22 * e; bend -= 0.25 * e;
          }
          if (k === friend) { side += lent; long += 0.05; to -= 0.12; lit += 0.15; }
          if (k === toward) { side += turnTo * seek; long += 0.24 * seek; to += (0.04 - to) * seek; bend += (-0.12 - bend) * seek; lit += 0.9 * seek; }
          const g = ask.w[k]!;
          to += (ask.open[k]! - to) * g; bend += (ask.curl[k]! - bend) * g; side += (ask.swing[k]! - side) * g; long += (ask.reach[k]! - long) * g; lit += (ask.glow[k]! - lit) * g;
          pull(open[k]!, 1.5 + (to - 1.5) * out, 46 + 74 * g + (k === toward ? 40 : 0), 6.5 + 6 * g + (k === toward ? 4 : 0), d);
          // The tip follows the petal a moment later.
          pull(curl[k]!, 0.9 + (bend - 0.9) * out - open[k]!.go * 0.14, 30 + 50 * g, 5.5 + 5 * g, d);
          pull(swing[k]!, side * out, 90, 10, d); pull(reach[k]!, long * out, 90, 12, d); pull(glow[k]!, lit, 80, 16, d);
        }
        pull(yaw, (look ? look[0] * 0.62 + idleX * 0.3 : idleX) * own + say * stance.yaw + wx + ask.yaw, s, m, d);
        pull(pitch, (look ? look[1] * 0.42 + idleY * 0.3 : idleY) * own + nod + wy + ask.pitch, s, m, d);
        pull(roll, 0.05 * Math.sin(t * 0.52) + w.listening * 0.1 + say * stance.roll - wx * 0.25 + ask.roll, s, m, d); // a head held a little to one side to listen
        pull(x, say * stance.x + wx * 0.12 + ask.x, s, m, d); pull(y, 0.012 * breath + ask.y, s, m, d); pull(z, w.listening * 0.05 + ask.z, s, m, d);
        pull(cup, 0.28 + 0.22 * w.listening + 0.6 * think, 12, 6, d);
        pull(lean, 1 + 0.07 * w.listening + 0.02 * w.thinking - 0.04 * ear.soft * w.speaking, 5, 4, d); // her petals come nearer to hear, so the viewer stays where all of her is seen
      }
      if (start && mood !== "speaking" && !doing && !body.still) open.forEach((p, k) => { p.go += (k % 2 ? 1.5 : -1.2) * chance(0.6, 1.2); });
      for (let k = 0; k < N; k++) {
        body.open[k] = clamp(open[k]!.at + ask.quick[k]!, -1.1, 1.75);
        body.curl[k] = clamp(curl[k]!.at, -1.7, 1.8);
        body.arm[k * 3] = clamp(swing[k]!.at + ask.sway[k]!, -1, 1); body.arm[k * 3 + 1] = clamp(reach[k]!.at, -0.2, 0.5); body.arm[k * 3 + 2] = clamp(glow[k]!.at, 0, 1.4);
      }
      body.cup = cup.at; body.lean = lean.at; body.touch[2] = Math.min(9, body.touch[2]! + dt); body.shift = [x.at, y.at + ask.hop, z.at];
      const a = yaw.at + ask.shake, b = pitch.at, c = roll.at, ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b), cc = Math.cos(c), sc = Math.sin(c);
      body.turn = [ca * cc + sa * sb * sc, cb * sc, -sa * cc + ca * sb * sc, -ca * sc + sa * sb * cc, cb * cc, sa * sc + ca * sb * cc, sa * cb, -sb, ca * cb];
    },
  };
  return body;
}
