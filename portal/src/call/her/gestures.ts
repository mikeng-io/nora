// Her gestures. Five petals are enough for a body: the top one is her head, the two at the sides her arms, the two below her hands
// held low. A gesture says where the petals and the whole of her should be, t seconds in; the springs in body.ts do the moving,
// so each one starts softly, goes a little too far and settles. s is the side it is done on: 1 her right on the screen, -1 left.
export const TOP = 0, LEFT = 1, LOW_LEFT = 2, LOW_RIGHT = 3, RIGHT = 4;

const eased = (x: number) => { x = Math.min(1, Math.max(0, x)); return x * x * (3 - 2 * x); };
/** Up at `from`, down again by `to`. */
const held = (t: number, to: number, rise = 0.22, fall = 0.4, from = 0) => eased((t - from) / rise) * eased((to - t) / fall);
const hump = (t: number, from: number, long: number) => (t > from && t < from + long ? Math.sin((Math.PI * (t - from)) / long) ** 2 : 0);

/** open: 0 flat, 1.5 shut, below 0 bent back. swing: sideways, up for an arm. reach: longer. glow: brighter. */
type Petal = { open?: number; curl?: number; swing?: number; reach?: number; glow?: number };
const OF_ALL = { yaw: 0, pitch: 0, roll: 0, x: 0, y: 0, z: 0, hop: 0, shake: 0 };
type Whole = typeof OF_ALL;
const five = () => [0, 0, 0, 0, 0];
const OF_EACH = () => ({ w: five(), open: five(), curl: five(), swing: five(), reach: five(), glow: five(), quick: five(), sway: five() });

export type Asks = ReturnType<typeof asks>;
/** What a gesture asks for, gathered over one frame. Later asks lie over earlier ones by their weight. */
export function asks() {
  const p = {
    ...OF_EACH(), ...OF_ALL,
    clear() { Object.assign(p, OF_EACH(), OF_ALL); },
    petal(k: number, w: number, { open = 0.2, curl = -0.2, swing = 0, reach = 0, glow = 0 }: Petal) {
      const all = 1 - (1 - p.w[k]!) * (1 - w), part = all > 1e-4 ? w / all : 0;
      for (const [n, v] of Object.entries({ open, curl, swing, reach, glow }) as ["open", number][]) p[n][k]! += (v - p[n][k]!) * part;
      p.w[k] = all;
    },
    arm(s: number, w: number, o: Petal) { p.petal(s > 0 ? RIGHT : LEFT, w, { ...o, swing: (o.swing ?? 0) * s }); },
    low(s: number, w: number, o: Petal) { p.petal(s > 0 ? LOW_RIGHT : LOW_LEFT, w, { ...o, swing: (o.swing ?? 0) * s }); },
    both(w: number, o: Petal) { p.arm(1, w, o); p.arm(-1, w, o); },
    lows(w: number, o: Petal) { p.low(1, w, o); p.low(-1, w, o); },
    all(w: number, o: Petal) { for (let k = 0; k < 5; k++) p.petal(k, w, o); },
    whole(o: Partial<Whole>) { for (const [k, v] of Object.entries(o) as ["x", number][]) p[k] += v; },
  };
  return p;
}

type Way = [x: number, y: number];
/** long: seconds. cast: light she sends into the net, [when, which way or all round, how strong]. flash: light in her heart. */
type Gesture = { long: number; cast?: [at: number, way: ((s: number) => Way) | null, big: number][]; flash?: [at: number, big: number][]; play: (p: Asks, t: number, s: number) => void };
export type GestureName = "wave" | "nod" | "mm" | "no" | "shrug" | "laugh" | "oh" | "idea" | "bow" | "heart" | "ear" | "open" | "point" | "mark" | "ask" | "hush" | "yield" | "droop" | "ponder" | "stretch" | "peek";

export const GESTURES: Record<GestureName, Gesture> = {
  wave: { long: 2.1, cast: [[0.3, (s) => [s * 0.75, 0.66], 0.9]],
    play(p, t, s) { const a = held(t, 2.1, 0.25, 0.4); p.arm(s, a, { open: 0.16, curl: -0.25, swing: 0.62, reach: 0.16, glow: 0.8 }); p.sway[s > 0 ? RIGHT : LEFT] = s * 0.26 * Math.sin(t * 12) * held(t, 1.8, 0.3, 0.3);
      p.petal(TOP, a * 0.7, { open: 0.22, curl: 0.05, swing: s * 0.16 }); p.whole({ roll: -s * 0.13 * a, yaw: s * 0.10 * a, z: 0.10 * a, y: 0.02 * a }); } },
  nod: { long: 1.0,
    play(p, t) { const a = hump(t, 0, 0.42) + 0.65 * hump(t, 0.44, 0.42); p.whole({ pitch: 0.66 * a, y: -0.05 * a }); p.petal(TOP, 0.8 * held(t, 1, 0.1, 0.3), { open: 0.25 + 0.5 * a, curl: 0.1 + 0.4 * a }); } },
  mm: { long: 0.6, play(p, t) { const a = hump(t, 0, 0.5); p.whole({ pitch: 0.28 * a, y: -0.02 * a }); p.petal(TOP, 0.7 * a, { open: 0.6, curl: 0.4 }); } },
  no: { long: 1.5,
    play(p, t) { const a = held(t, 1.5, 0.12, 0.5), k = Math.sin(t * 9.6); p.whole({ shake: 0.62 * a * k, pitch: 0.08 * a }); p.both(0.5 * a, { open: 0.42, curl: 0.1, swing: -0.12 }); p.sway[TOP] = -0.16 * a * Math.sin(t * 9.6 - 0.7); } },
  shrug: { long: 1.7,
    play(p, t, s) { const a = held(t, 1.7, 0.24, 0.45); p.both(a, { open: 0.42, curl: -0.70, swing: 0.50, reach: 0.06, glow: 0.45 }); p.petal(TOP, a, { open: 0.55, curl: 0.30, swing: s * 0.10 }); p.lows(a * 0.6, { open: 0.1, curl: -0.3, swing: 0.16 });
      p.whole({ y: 0.05 * a, roll: s * 0.15 * a, pitch: -0.06 * a }); } },
  laugh: { long: 1.9, flash: [[0.1, 0.5]],
    play(p, t, s) { const a = held(t, 1.9, 0.14, 0.9), k = Math.sin(t * 27); p.whole({ pitch: -0.26 * a, roll: s * 0.10 * a, hop: 0.075 * a * Math.abs(Math.sin(t * 13.5)), z: -0.04 * a }); p.all(0.7 * a, { open: 0.46, curl: -0.05 }); p.both(0.8 * a, { open: 0.42, curl: -0.1, swing: -0.10, glow: 0.3 }); for (let i = 0; i < 5; i++) p.quick[i] = 0.21 * a * k * (i % 2 ? 1 : -0.8); } },
  oh: { long: 1.5, cast: [[0.05, null, 1.1]], flash: [[0.02, 0.9]],
    play(p, t) { const a = held(t, 1.5, 0.07, 0.7), up = hump(t, 0, 0.45); p.all(a, { open: -0.02, curl: -0.28, reach: 0.17, glow: 0.4 }); p.both(a, { open: 0.05, curl: -0.3, swing: 0.36, reach: 0.22, glow: 0.7 }); p.lows(a, { open: 0.02, curl: -0.25, swing: 0.12, reach: 0.16, glow: 0.4 }); p.whole({ z: -0.30 * a, hop: 0.09 * up, pitch: -0.12 * a }); } },
  idea: { long: 1.7, cast: [[0.42, null, 1.5]], flash: [[0.40, 1.4]],
    play(p, t) { const g = held(t, 0.42, 0.26, 0.08), a = held(t, 1.7, 0.10, 0.6, 0.40); p.all(g, { open: 1.0, curl: 0.6 }); p.all(a, { open: -0.12, curl: -0.45, reach: 0.06, glow: 0.3 }); p.petal(TOP, a, { open: -0.05, curl: -0.1, reach: 0.21, glow: 1 }); p.both(a, { open: 0.05, curl: -0.4, swing: 0.34, reach: 0.08, glow: 0.4 });
      p.whole({ y: -0.05 * g + 0.01 * a, z: -0.06 * g, hop: 0.05 * hump(t, 0.4, 0.4) }); } },
  bow: { long: 2.2,
    play(p, t) { const a = held(t, 2.2, 0.45, 0.6); p.whole({ pitch: 0.56 * a, y: -0.06 * a }); p.petal(TOP, a, { open: 0.30, curl: 0.30 }); p.both(a, { open: 0.55, curl: 0.55, swing: -0.34, glow: 0.4 }); p.lows(a * 0.8, { open: -0.15, curl: -0.1 }); } },
  heart: { long: 1.9, flash: [[0.30, 0.8], [0.85, 0.6]],
    play(p, t, s) { const a = held(t, 1.9, 0.28, 0.5); p.arm(s, a, { open: 1.28, curl: 1.25, swing: -0.16, glow: 1 }); p.arm(-s, a * 0.6, { open: 0.15, curl: -0.3, swing: -0.08 }); p.petal(TOP, a * 0.7, { open: 0.45, curl: 0.35, swing: -s * 0.12 }); p.whole({ roll: -s * 0.10 * a, pitch: 0.13 * a, z: 0.05 * a }); } },
  ear: { long: 2.0,
    play(p, t, s) { const a = held(t, 2.0, 0.28, 0.5); p.arm(s, a, { open: 0.42, curl: 0.62, swing: 0.44, reach: 0.20, glow: 0.8 }); p.petal(TOP, a * 0.8, { open: 0.3, curl: 0.1, swing: s * 0.14 }); p.whole({ roll: -s * 0.22 * a, yaw: -s * 0.20 * a, z: 0.10 * a }); } },
  open: { long: 1.9, cast: [[0.22, null, 0.9]],
    play(p, t) { const a = held(t, 1.9, 0.26, 0.5); p.both(a, { open: 0.05, curl: -0.28, swing: 0.24, reach: 0.24, glow: 0.8 }); p.lows(a, { open: 0.05, curl: -0.25, swing: 0.10, reach: 0.14, glow: 0.35 }); p.petal(TOP, a * 0.8, { open: 0.05, curl: -0.3, reach: 0.08 }); p.whole({ pitch: -0.14 * a, z: 0.04 * a }); } },
  point: { long: 1.6, cast: [[0.22, (s) => [s, 0.18], 1.6]],
    play(p, t, s) { const a = held(t, 1.6, 0.18, 0.45); p.all(a * 0.6, { open: 0.5, curl: 0.15 }); p.arm(s, a, { open: 0.05, curl: -0.1, swing: 0.10, reach: 0.38, glow: 1 }); p.whole({ yaw: s * 0.36 * a, roll: -s * 0.06 * a, x: s * 0.08 * a }); } },
  mark: { long: 1.6, cast: [[0.2, () => [0, 1], 0.9]],
    play(p, t) { const a = held(t, 1.6, 0.18, 0.4), k = hump(t, 0.25, 0.3) + hump(t, 0.62, 0.3); p.all(a * 0.75, { open: 0.72, curl: 0.35 }); p.petal(TOP, a, { open: -0.02 + 0.3 * k, curl: -0.05, reach: 0.22, glow: 1 }); p.whole({ pitch: 0.16 * k * a, y: -0.03 * a }); } },
  ask: { long: 1.7,
    play(p, t, s) { const a = held(t, 1.7, 0.30, 0.5); p.low(s, a, { open: 0.45, curl: -0.5, swing: 0.30, reach: 0.10, glow: 0.7 }); p.arm(s, a * 0.7, { open: 0.35, curl: -0.5, swing: 0.16, glow: 0.3 }); p.petal(TOP, a, { open: 0.25, curl: 0.05, swing: s * 0.14 }); p.whole({ roll: s * 0.24 * a, yaw: -s * 0.14 * a, z: 0.12 * a, pitch: 0.05 * a }); } },
  hush: { long: 2.2,
    play(p, t) { const a = held(t, 2.2, 0.55, 0.7); p.all(a, { open: 1.12, curl: 0.55 }); p.whole({ y: -0.05 * a, z: -0.10 * a }); } },
  /** Somebody speaks over her: she stops where she is, draws back, and gives them the word. */
  yield: { long: 1.4,
    play(p, t, s) { const a = held(t, 0.5, 0.07, 0.25), b = held(t, 1.4, 0.25, 0.5, 0.35); p.all(a, { open: 0.85, curl: 0.5 }); p.low(s, b, { open: 0.40, curl: -0.6, swing: 0.24, reach: 0.12, glow: 0.8 }); p.arm(s, b, { open: 0.35, curl: -0.6, swing: 0.05, reach: 0.08, glow: 0.5 }); p.whole({ z: -0.18 * a, pitch: 0.10 * a + 0.16 * b, roll: s * 0.10 * b }); } },
  droop: { long: 2.4,
    play(p, t, s) { const a = held(t, 2.4, 0.7, 0.8); p.both(a, { open: 0.35, curl: 0.7, swing: -0.52 }); p.lows(a, { open: 0.6, curl: 0.6, swing: -0.14 }); p.petal(TOP, a, { open: 0.55, curl: 0.55, swing: s * 0.24 }); p.whole({ pitch: 0.12 * a, y: -0.12 * a, roll: s * 0.08 * a }); } },
  /** Thinking: she looks up and away, one arm at her chin. */
  ponder: { long: 2.8,
    play(p, t, s) { const a = held(t, 2.8, 0.45, 0.6); p.arm(s, a, { open: 1.15, curl: 1.05, swing: -0.34, glow: 0.7 }); p.arm(-s, a * 0.7, { open: 0.8, curl: 0.5, swing: -0.2 }); p.petal(TOP, a, { open: 0.30, curl: 0.1, swing: -s * 0.18 }); p.quick[s > 0 ? RIGHT : LEFT] = 0.16 * a * Math.max(0, Math.sin(t * 8)); p.whole({ pitch: -0.30 * a, yaw: -s * 0.36 * a, roll: s * 0.12 * a }); } },
  stretch: { long: 2.8,
    play(p, t) { const a = held(t, 2.8, 0.9, 0.7); p.all(a, { open: 0, curl: -0.25, reach: 0.17, glow: 0.2 }); p.both(a, { open: 0, curl: -0.25, swing: 0.36, reach: 0.18, glow: 0.2 }); p.whole({ pitch: -0.18 * a, y: 0.03 * a }); } },
  peek: { long: 2.4,
    play(p, t, s) { const a = held(t, 2.4, 0.4, 0.5); p.whole({ x: s * 0.10 * a, yaw: s * 0.45 * a, roll: -s * 0.16 * a }); p.arm(s, a * 0.6, { open: 0.45, curl: 0.4, swing: 0.2 }); } },
};

/** The words that ask for a gesture. She speaks two languages, so each has both. The first that fits a place in the line wins. */
const MEANS: [RegExp, GestureName][] = [
  [/哈囉|你好|早晨|\bhello\b|\bhi\b|\bhey\b/i, "wave"], [/多謝|唔該晒|\bthank/i, "bow"], [/哈哈|笑死|\bhaha/i, "laugh"], [/嘩|真係㗎|\bwow\b|\breally\?/i, "oh"],
  [/收聲|唔出聲|\bquiet\b|^I don't\.$/i, "hush"], [/記住|記得|\bremember/i, "heart"], [/聽緊|聽住|\blisten/i, "ear"], [/重要|緊要|\bimportant\b/i, "mark"],
  [/唔知|唔肯定|可能|\bnot sure\b|\bdon't know\b|\bmaybe\b/i, "shrug"], [/冇|唔係|唔會|\bnothing\b|\bnever\b|\bno\b/i, "no"],
  [/大家|你哋|group|\beveryone\b/i, "open"], [/嗰間|嗰度|嗰邊|\bover there\b/i, "point"], [/[？?]\s*$/, "ask"], [/^喺度|^係呀|^好呀|\byes\b|\bsure\b/i, "nod"],
];

export type Meant = { index: number; long: number; name: GestureName };
/** The gestures that words ask for, from a place in the text on: where each word is and how long. Asked while her words still come in. */
export const meantBy = (text: string, from = 0): Meant[] =>
  MEANS.flatMap(([word, name]) => { const hit = text.slice(from).match(word); return hit ? [{ index: from + hit.index!, long: hit[0].length, name }] : []; }).sort((a, b) => a.index - b.index);
