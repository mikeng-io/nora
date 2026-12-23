// A piece of cloth for each song, woven from its name as on a loom: which shaft each warp thread hangs on, which shafts
// each treadle lifts, and the order the treadles are pressed in. The same song is the same cloth everywhere.

/** Threads each way. */
export const THREADS = 12;
const SHAFTS = 8;

/** How a run of threads is laid: straight, out from the middle, in to it, in pairs, and back and forth. */
const RUNS: ((i: number) => number)[] = [
  (i) => i % SHAFTS,
  (i) => Math.abs(2 * i - THREADS + 1) >> 1,
  (i) => SHAFTS - 1 - (Math.abs(2 * i - THREADS + 1) >> 1),
  (i) => (i >> 1) % SHAFTS,
  (i) => (i % SHAFTS < 4 ? i % 4 : 7 - (i % 4)),
];
/** Twills, one bit for each shaft: which are lifted together. None floats over more than four threads. */
const TWILLS = [0b00110011, 0b01110100, 0b00010111, 0b01100101, 0b00101101, 0b01001110];
/** Where the second colour lies across the warp. */
const STRIPES: ((i: number) => boolean)[] = [
  (i) => i % 4 > 1,
  (i) => Math.abs(2 * i - THREADS + 1) < 7,
  (i) => i % 6 > 3,
  (i) => i % 2 > 0,
];

export type Cloth = { warp: string; second: string; weft: string };
const woven = new Map<string, Cloth>();

/** Each thread where it lies on top, as three paths of short lines: the warp in its two colours, and the weft across it. */
export function cloth(name: string): Cloth {
  let one = woven.get(name);
  if (one) return one;
  let h = 0x811c9dc5;
  for (const c of name) h = Math.imul(h ^ c.codePointAt(0)!, 0x01000193) >>> 0;
  const draw = (of: number) => {
    h = Math.imul(h ^ (h >>> 15), 0x2c1b3c6d) >>> 0;
    h = (h ^ (h >>> 13)) >>> 0;
    return h % of;
  };
  const warp = RUNS[draw(RUNS.length)]!, weft = RUNS[draw(RUNS.length)]!;
  const twill = TWILLS[draw(TWILLS.length)]!, stripe = STRIPES[draw(STRIPES.length)]!, back = draw(2) ? 1 : -1;
  const up = (x: number, y: number) => !!(twill & (1 << ((warp(x) + back * weft(y) + 2 * SHAFTS) % SHAFTS)));
  /** The stretches along one thread where it lies on top. */
  const floats = (on: (i: number) => boolean, line: (from: number, long: number) => string) => {
    let path = "";
    for (let i = 0, from = 0; i <= THREADS; i++) {
      if (i < THREADS && on(i)) continue;
      if (i > from) path += line(from + 0.3, i - from - 0.6);
      from = i + 1;
    }
    return path;
  };
  one = { warp: "", second: "", weft: "" };
  for (let i = 0; i < THREADS; i++) {
    one[stripe(i) ? "second" : "warp"] += floats((y) => up(i, y), (from, long) => `M${i + 0.5} ${from}v${long}`);
    one.weft += floats((x) => !up(x, i), (from, long) => `M${from} ${i + 0.5}h${long}`);
  }
  woven.set(name, one);
  return one;
}
