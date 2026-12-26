// The sample's posts: pictures cut from paper, with the invented people in them, because it has no photographs of anyone.
import { face, hue } from "../../shell/looks";
import type { Schemas } from "../client";
import { demo } from "../demo";
import { at, nothing, ok, page, people, UNIT } from "./common";
import { announce, sampleState } from "./state";

type Item = Schemas["MediaItem"];
type Who = keyof typeof people;
type Draw = (w: number, h: number, who: Who[], t: number) => string;

/** Numbers that look thrown and are the same every time. */
const dice = (seed: number) => () => { seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32; };
const n = (x: number) => Math.round(x * 10) / 10;
const box = (x: number, y: number, w: number, h: number, fill: string, r = 0) => `<rect x="${n(x)}" y="${n(y)}" width="${n(w)}" height="${n(h)}" rx="${r}" fill="${fill}"/>`;
const dot = (x: number, y: number, r: number, fill: string, more = "") => `<circle cx="${n(x)}" cy="${n(y)}" r="${n(r)}" fill="${fill}" ${more}/>`;
const line = (d: string, colour: string, wide: number, more = "") => `<path d="${d}" fill="none" stroke="${colour}" stroke-width="${wide}" stroke-linecap="round" stroke-linejoin="round" ${more}/>`;
const shape = (d: string, fill: string) => `<path d="${d}" fill="${fill}"/>`;
/** One sheet of paper torn along hills. */
function hills(w: number, h: number, y: number, deep: number, seed: number, fill: string) {
  const r = dice(seed), k = 5, xs = Array.from({ length: k + 1 }, (_, i) => (i * w) / k), ys = xs.map(() => y + (r() - 0.5) * deep);
  return shape(`M0 ${n(ys[0]!)}${xs.slice(1).map((x, i) => { const mid = (xs[i]! + x) / 2; return `C${n(mid)} ${n(ys[i]!)} ${n(mid)} ${n(ys[i + 1]!)} ${n(x)} ${n(ys[i + 1]!)}`; }).join("")}V${h}H0Z`, fill);
}
/** Somebody cut from paper, from the chest up, standing at `y`. */
function figure(who: Who, x: number, y: number, size: number, i: number) {
  const { id } = people[who], h = hue(id);
  return `<g><path d="M${n(x - size * 0.72)} ${n(y)}c0 ${n(-size * 0.62)} ${n(size * 0.3)} ${n(-size * 0.86)} ${n(size * 0.72)} ${n(-size * 0.86)}s${n(size * 0.72)} ${n(size * 0.24)} ${n(size * 0.72)} ${n(size * 0.86)}z" fill="oklch(.52 .1 ${h})"/>
<svg x="${n(x - size / 2)}" y="${n(y - size * 1.62)}" width="${n(size)}" height="${n(size)}" style="--face-bg:transparent;--face:oklch(.8 .11 ${h});--face-ink:oklch(.3 .08 ${h})">${face(id, undefined, `p${i}`)}</svg></g>`;
}
/** Those in a picture side by side, sharing its width. */
const row = (who: Who[], w: number, y: number, most = 200) => { const size = Math.min(most, (w * 0.82) / Math.max(1.6, who.length * 1.12)); return who.map((p, i) => figure(p, w / 2 + (i - (who.length - 1) / 2) * size * 1.12, y + (i % 2) * size * 0.08, size, i)).join(""); };
const stars = (w: number, h: number, many: number, seed: number) => { const r = dice(seed); return Array.from({ length: many }, () => dot(r() * w, r() * h, 1 + r() * 2.2, "#F6E3C0")).join(""); };

const SCENES = {
  peak: (w, h, who) => box(0, 0, w, h, "#F6DFCB") + dot(w * 0.76, h * 0.2, w * 0.08, "#D9774A") + hills(w, h, h * 0.46, h * 0.16, 3, "#D9C2BC") + hills(w, h, h * 0.56, h * 0.16, 9, "#A5ACC6") + hills(w, h, h * 0.68, h * 0.14, 14, "#61749F") + hills(w, h, h * 0.84, h * 0.1, 21, "#2F4171") + row(who, w, h + 6),
  ridge: (w, h, who) => box(0, 0, w, h, "#DCE4EF") + dot(w * 0.24, h * 0.18, w * 0.06, "#F4DDBC") + hills(w, h, h * 0.4, h * 0.2, 33, "#B9C3DB") + hills(w, h, h * 0.55, h * 0.18, 41, "#8596BE") + hills(w, h, h * 0.76, h * 0.16, 47, "#566B4C") + line(`M${w * 0.1} ${h}C${w * 0.3} ${h * 0.86} ${w * 0.6} ${h * 0.92} ${w * 0.66} ${h * 0.76}`, "#EFE2CB", w * 0.018) + row(who, w, h + 6),
  harbour: (w, h, who) => {
    const r = dice(5), foot = h * 0.66, all = Array.from({ length: 13 }, (_, i) => { const wide = w * (0.05 + r() * 0.05), tall = h * (0.14 + r() * 0.34), x = (i * w) / 12.4 - wide / 2; return box(x, foot - tall, wide, tall, i % 3 ? "#3A3F6B" : "#4B4478") + Array.from({ length: 9 }, () => box(x + wide * (0.15 + r() * 0.6), foot - tall * (0.1 + r() * 0.8), wide * 0.14, h * 0.009, "#F6D9A8")).join(""); });
    return box(0, 0, w, h, "#1F2447") + stars(w, h * 0.35, 26, 8) + dot(w * 0.8, h * 0.13, w * 0.05, "#F2DCBE") + all.join("") + box(0, foot, w, h, "#2A3463") + Array.from({ length: 16 }, () => line(`M${n(r() * w)} ${n(foot + r() * (h - foot))}h${n(w * 0.05 + r() * w * 0.1)}`, "#F6D9A8", 3, 'opacity=".45"')).join("") + row(who, w, h + 6);
  },
  table: (w, h) => {
    const r = dice(12), plates = [[0.27, 0.24], [0.74, 0.2], [0.5, 0.48], [0.22, 0.7], [0.78, 0.68]] as const, food = ["#D9774A", "#93A37C", "#EFC27B", "#AB4B4B", "#7C9C8C"], size = Math.min(w, h);
    return box(0, 0, w, h, "#A8443B") + Array.from({ length: 12 }, (_, i) => box(0, (i * h) / 12, w, h / 40, "#B75347")).join("") + plates.map(([x, y], i) => dot(w * x, h * y, size * 0.17, "#FBF6EC") + dot(w * x, h * y, size * 0.13, "#EFE5D3") + Array.from({ length: 11 }, () => { const a = r() * 6.3, d = r() * size * 0.085; return dot(w * x + Math.cos(a) * d, h * y + Math.sin(a) * d, size * (0.016 + r() * 0.022), r() < 0.7 ? food[i]! : "#F7E6C4"); }).join("")).join("") + line(`M${w * 0.44} ${h * 0.78}L${w * 0.6} ${h * 0.96}M${w * 0.49} ${h * 0.77}L${w * 0.64} ${h * 0.94}`, "#E9C48F", size * 0.014);
  },
  beach: (w, h, who) => box(0, 0, w, h, "#CFE3E6") + dot(w * 0.2, h * 0.16, w * 0.07, "#F7E3B5") + box(0, h * 0.4, w, h * 0.3, "#5F9AA8") + box(0, h * 0.5, w, h * 0.2, "#7FB3BC") + shape(`M0 ${h * 0.62}C${w * 0.3} ${h * 0.56} ${w * 0.6} ${h * 0.68} ${w} ${h * 0.58}V${h}H0Z`, "#F0DDB8") + shape(`M${w * 0.62} ${h * 0.5}a${w * 0.19} ${w * 0.16} 0 0 1 ${w * 0.38} 0z`, "#D9774A") + shape(`M${w * 0.74} ${h * 0.5}a${w * 0.07} ${w * 0.16} 0 0 1 ${w * 0.14} 0z`, "#FBF0DD") + line(`M${w * 0.81} ${h * 0.42}V${h * 0.8}`, "#8A6B4B", w * 0.012) + row(who, w, h + 6),
  lanterns: (w, h, who, t) => {
    const sway = (i: number) => Math.sin(t * Math.PI * 2 + i * 1.3) * w * 0.008;
    return box(0, 0, w, h, "#2C2742") + shape(`M0 0H${w * 0.26}L${w * 0.42} ${h * 0.72}V${h}H0Z`, "#543846") + shape(`M${w} 0H${w * 0.72}L${w * 0.58} ${h * 0.72}V${h}H${w}Z`, "#69423D") + shape(`M${w * 0.42} ${h * 0.72}H${w * 0.58}L${w * 0.8} ${h}H${w * 0.2}Z`, "#D9A06F") + [0.16, 0.3, 0.44].map((y, k) => line(`M${w * 0.1} ${h * y}Q${w / 2} ${h * (y + 0.1)} ${w * 0.9} ${h * y}`, "#F6D9A8", 2) + Array.from({ length: 5 }, (_, i) => { const u = 0.14 + i * 0.18, x = w * u + sway(i + k), down = h * (y + 0.2 * (1 - (2 * u - 1) ** 2) * 0.5) + h * 0.022, big = w * (0.044 - k * 0.007), glow = 0.8 + 0.2 * Math.sin(t * Math.PI * 4 + i * 2 + k); return dot(x, down, big * 1.9, "#F6B26B", `opacity="${n(glow * 0.2)}"`) + dot(x, down, big, i % 2 ? "#E8794A" : "#F3B45F"); }).join("")).join("") + row(who, w, h + 6);
  },
  cake: (w, h, who) => { const top = h * 0.76, cx = w / 2, wide = w * 0.21; return box(0, 0, w, h, "#EBD5DA") + Array.from({ length: 7 }, (_, i) => shape(`M${(i * w) / 7} 0h${w / 7}l${-w / 14} ${h * 0.085}z`, ["#D9774A", "#61749F", "#EFC27B"][i % 3]!)).join("") + row(who, w, top + h * 0.05, 170) + box(0, top, w, h - top, "#FBF6EC") + box(0, top, w, h * 0.012, "#DED2C0") + box(cx - wide, top - h * 0.02, wide * 2, h * 0.15, "#B66A52", 14) + shape(`M${cx - wide} ${top - h * 0.005}q0 ${-h * 0.03} ${wide * 0.2} ${-h * 0.03}h${wide * 1.6}q${wide * 0.2} 0 ${wide * 0.2} ${h * 0.03}q${-wide * 0.17} ${h * 0.05} ${-wide * 0.33} 0t${-wide * 0.33} 0t${-wide * 0.33} 0t${-wide * 0.33} 0t${-wide * 0.33} 0t${-wide * 0.35} 0z`, "#FDEFE6") + [-0.5, 0, 0.5].map((x) => box(cx + x * wide - 4, top - h * 0.085, 8, h * 0.052, "#61749F") + dot(cx + x * wide, top - h * 0.098, w * 0.012, "#F3B45F")).join(""); },
  ferry: (w, h, who, t) => { const x = w * (0.44 + 0.1 * Math.sin(t * Math.PI * 2)), y = h * 0.6 + Math.sin(t * Math.PI * 4) * h * 0.006, u = w * 0.01; return box(0, 0, w, h, "#F3D3BA") + dot(w * 0.7, h * 0.24, w * 0.09, "#E08A5B") + hills(w, h, h * 0.5, h * 0.1, 17, "#B98A86") + box(0, h * 0.56, w, h * 0.44, "#3D5580") + shape(`M${n(x - 30 * u)} ${n(y)}h${60 * u}l${-7 * u} ${10 * u}h${-46 * u}z`, "#2B5D4C") + box(x - 24 * u, y - 8 * u, 48 * u, 8.2 * u, "#FBF6EC", 4) + box(x - 18 * u, y - 14 * u, 34 * u, 6.4 * u, "#2B5D4C", 4) + Array.from({ length: 7 }, (_, i) => box(x - 21 * u + i * 6.2 * u, y - 5.6 * u, 3.6 * u, 3.2 * u, "#61749F", 2)).join("") + box(x + 4 * u, y - 21 * u, 6 * u, 7.4 * u, "#D9774A") + Array.from({ length: 6 }, (_, i) => line(`M${n(((i * 0.19 + t) % 1.1) * w - w * 0.05)} ${n(h * (0.7 + (i % 4) * 0.075))}q${w * 0.04} ${-h * 0.012} ${w * 0.08} 0t${w * 0.08} 0`, "#A9BCDC", 4, 'opacity=".7"')).join("") + row(who, w, h + 6, 150); },
  cat: (w, h) => { const sill = h * 0.74, x = w * 0.56, u = w * 0.01; return box(0, 0, w, h, "#D8CBBE") + box(w * 0.1, h * 0.08, w * 0.8, sill - h * 0.08, "#F6E3D3") + hills(w, sill, h * 0.5, h * 0.1, 52, "#A5ACC6") + hills(w, sill, h * 0.6, h * 0.08, 57, "#61749F") + box(0, 0, w * 0.1, h, "#D8CBBE") + box(w * 0.9, 0, w * 0.1, h, "#D8CBBE") + box(w * 0.49, h * 0.08, w * 0.02, sill - h * 0.08, "#FBF6EC") + box(w * 0.06, sill, w * 0.88, h * 0.04, "#FBF6EC") + shape(`M${x - 13 * u} ${sill}c${-2 * u} ${-20 * u} ${5 * u} ${-26 * u} ${6 * u} ${-32 * u}c${-3 * u} ${-4 * u} ${-3 * u} ${-9 * u} ${-2 * u} ${-13 * u}l${5 * u} ${4 * u}h${7 * u}l${5 * u} ${-4 * u}c${1.5 * u} ${5 * u} ${1 * u} ${10 * u} ${-2 * u} ${13 * u}c${2 * u} ${7 * u} ${9 * u} ${14 * u} ${7 * u} ${32 * u}z`, "#3B3550") + line(`M${x + 12 * u} ${sill - u}c${10 * u} ${2 * u} ${12 * u} ${10 * u} ${6 * u} ${15 * u}`, "#3B3550", 4 * u) + dot(x - 1.4 * u, sill - 37 * u, 0.9 * u, "#F3B45F") + dot(x + 4.6 * u, sill - 37 * u, 0.9 * u, "#F3B45F"); },
  pitch: (w, h, who) => box(0, 0, w, h, "#CBDDE6") + hills(w, h, h * 0.34, h * 0.08, 61, "#93A37C") + box(0, h * 0.42, w, h, "#7C9C5E") + [0, 2, 4].map((i) => box((i * w) / 5, h * 0.42, w / 5, h, "#86A868")).join("") + line(`M${w * 0.3} ${h * 0.46}V${h * 0.3}H${w * 0.7}V${h * 0.46}`, "#FBF6EC", w * 0.012) + line(`M0 ${h * 0.5}H${w}`, "#FBF6EC", w * 0.008, 'opacity=".8"') + row(who, w, h + 6) + dot(w * 0.88, h * 0.86, w * 0.05, "#FBF6EC") + dot(w * 0.88, h * 0.86, w * 0.018, "#3B3550"),
  camp: (w, h, who) => box(0, 0, w, h, "#232B4A") + stars(w, h * 0.5, 44, 71) + hills(w, h, h * 0.52, h * 0.14, 73, "#33426B") + hills(w, h, h * 0.7, h * 0.08, 79, "#3E5446") + shape(`M${w * 0.08} ${h * 0.76}L${w * 0.3} ${h * 0.44}L${w * 0.54} ${h * 0.76}Z`, "#E08A5B") + shape(`M${w * 0.24} ${h * 0.76}L${w * 0.3} ${h * 0.44}L${w * 0.38} ${h * 0.76}Z`, "#7E4335") + dot(w * 0.76, h * 0.7, w * 0.13, "#F6B26B", 'opacity=".22"') + shape(`M${w * 0.7} ${h * 0.76}q${w * 0.02} ${-h * 0.07} ${w * 0.06} ${-h * 0.11}q${w * 0.05} ${h * 0.05} ${w * 0.06} ${h * 0.11}z`, "#F3B45F") + row(who, w, h + 6),
  gate: (w, h, who) => box(0, 0, w, h, "#E3E7D4") + hills(w, h, h * 0.42, h * 0.14, 83, "#A9B98F") + hills(w, h, h * 0.6, h * 0.12, 89, "#6F8660") + shape(`M${w * 0.4} ${h * 0.7}h${w * 0.2}l${w * 0.24} ${h * 0.3}H${w * 0.16}Z`, "#E9DCC2") + box(w * 0.2, h * 0.26, w * 0.055, h * 0.6, "#C4523B") + box(w * 0.745, h * 0.26, w * 0.055, h * 0.6, "#C4523B") + box(w * 0.14, h * 0.34, w * 0.72, h * 0.035, "#C4523B") + shape(`M${w * 0.06} ${h * 0.19}q${w * 0.44} ${h * 0.05} ${w * 0.88} 0l${-w * 0.03} ${h * 0.065}H${w * 0.09}z`, "#3B3550") + row(who, w, h + 6, 170),
} satisfies Record<string, Draw>;
type Scene = keyof typeof SCENES;

type Post = { days: number; hour: number; network: string; by: Who | null; caption: string | null; of: [scene: Scene, wide: number, high: number, who: Who[], reading: string, seconds?: number][] };
const POSTS: Post[] = [
  { days: 0, hour: 9, network: "instagram", by: "mei", caption: "she has claimed the good window", of: [["cat", 640, 800, [], "A black cat sits on a window sill and looks out over hills."]] },
  { days: -2, hour: 17, network: "instagram", by: "theo", caption: "The Peak on Sunday. Nobody complained once. Almost.", of: [
    ["peak", 640, 800, ["theo", "mei", "ravi"], "Three people in front of rows of blue hills, with a low orange sun."], ["ridge", 800, 600, ["mei"], "Someone on a path along a green ridge in the morning."], ["ridge", 640, 640, [], "A path that runs up a ridge, with nobody on it."]] },
  { days: -4, hour: 20, network: "instagram", by: "ravi", caption: "last boat home", of: [["ferry", 640, 800, [], "A green and white ferry crosses the harbour at sunset.", 4]] },
  { days: -9, hour: 21, network: "instagram", by: "you", caption: "five dishes, four people, no leftovers", of: [["table", 800, 640, [], "Five plates of food on a red table, seen from above."], ["lanterns", 640, 800, ["you", "theo"], "Two people under strings of lanterns in a narrow street at night."]] },
  { days: -16, hour: 19, network: "instagram", by: "mei", caption: null, of: [["harbour", 960, 640, ["mei", "ravi"], "Two people by the harbour at night, with lit towers behind them."]] },
  { days: -23, hour: 16, network: "instagram", by: "theo", caption: "3-2. We do not talk about the first half.", of: [["pitch", 800, 600, ["theo", "ravi"], "Two people on a football pitch in front of a goal."]] },
  { days: -31, hour: 22, network: "instagram", by: "ravi", caption: "turn the sound up", of: [["lanterns", 640, 800, [], "Lanterns sway over a narrow street at night.", 4]] },
  { days: -36, hour: 12, network: "instagram", by: "you", caption: "Kyoto, day two", of: [["gate", 640, 800, ["you"], "Someone in front of a red gate, with a path that leads into the hills."], ["gate", 800, 600, [], "A red gate among green hills."], ["table", 640, 640, [], "Plates of small dishes on a red cloth."]] },
  { days: -52, hour: 18, network: "instagram", by: "mei", caption: "twenty-nine again", of: [["cake", 800, 640, ["mei", "theo", "you"], "Three people behind a cake with three candles, under paper flags."]] },
  { days: -58, hour: 15, network: "instagram", by: "ravi", caption: "Lamma. The umbrella did not survive.", of: [["beach", 960, 640, ["ravi", "mei", "theo", "you"], "Four people on a beach beside an orange umbrella."], ["beach", 640, 800, ["ravi"], "Someone on a beach, with a calm sea behind them."]] },
  { days: -74, hour: 23, network: "instagram", by: "theo", caption: "woke up to a cow outside the tent", of: [["camp", 800, 600, ["theo", "you"], "Two people beside a tent and a fire under the stars."], ["peak", 960, 640, [], "Rows of hills with a low sun."]] },
  { days: -90, hour: 20, network: "instagram", by: null, caption: "open late all week", of: [["harbour", 640, 800, [], "The towers of a harbour at night, reflected in the water."]] },
  { days: -97, hour: 13, network: "instagram", by: "you", caption: "still counts as a hike", of: [["ridge", 640, 800, ["you", "ravi"], "Two people in front of a green ridge."], ["peak", 640, 640, ["ravi"], "Someone in front of rows of hills."], ["cat", 640, 640, [], "A cat on a window sill."]] },
  { days: -121, hour: 19, network: "instagram", by: "mei", caption: "moving day dinner", of: [["table", 640, 800, [], "Five plates of food on a red table."], ["cake", 640, 800, ["ravi"], "Someone behind a cake, under paper flags."]] },
];
type Held = { item: Item; caption: string | null; reading: string; scene: Scene; size: [number, number]; who: Who[] };
const all: Held[] = POSTS.flatMap((p, i) => p.of.map(([scene, wide, high, who, reading, seconds], k): Held => ({
  scene, size: [wide, high], who, caption: p.caption, reading,
  item: {
    id: `photo-${i}-${k}`, kind: seconds ? "video" : "picture", shared_at: at(p.days, p.hour, 7 * i % 60), seconds: seconds ?? null, width: wide, height: high,
    source: { kind: "post", network: p.network, posted_by: p.by && people[p.by] }, people: who.map((w) => people[w]),
    small: { key: `photo-${i}-${k}`, hash: `${i}${k}`.padEnd(64, "a"), width: wide, height: high },
  },
})));

/** A picture of the sample as it came with a message. */
export function sampleAttached(id: string, copy = true): Schemas["SentWith"] {
  const { item, reading } = all.find((h) => h.item.id === id)!, { kind, width, height, seconds, small } = shown(item);
  return { kind: kind === "video" ? "video" : "image", description: reading, picture: { id, kind, width, height, seconds, small: copy ? small : null } };
}

/** A picture of the sample as an address, drawn anew each time. */
export function samplePhoto(key: string): string | null {
  const [id] = key.split("/"), one = all.find((h) => h.item.id === id);
  if (!one) return null;
  const [w, h] = one.size;
  return `data:image/svg+xml,${encodeURIComponent(sampleScene(one.scene, w, h, one.who))}`;
}
export const sampleScene = (scene: Scene, w: number, h: number, who: Who[] = [], t = 0) => `<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}">${SCENES[scene](w, h, who, t)}</svg>`;

/** Before an operator has the small copies made there is none, and nobody has measured anything. */
const shown = (i: Item): Item => (demo.copies.get() ? i : { ...i, small: null, width: null, height: null });
type Asked = { unit: string; person?: string | null; since?: string | null; until?: string | null; words?: string; cursor?: string | null; limit?: number };
export function mediaList({ unit, person, since, until, words = "", cursor, limit = 25 }: Asked) {
  const wanted = words.toLowerCase().split(/\s+/).filter(Boolean);
  const found = all.map(inWords).filter(({ item: i, caption, reading }) => unit === UNIT && (!person || i.people.some((p) => p.id === person)) && (!since || i.shared_at >= since) && (!until || i.shared_at < until) && wanted.every((w) => `${caption ?? ""} ${reading}`.toLowerCase().includes(w)));
  const from = cursor ? Number(cursor) : 0, some = found.slice(from, from + limit);
  return found.length ? ok({ items: some.map((h) => shown(h.item)), order: "newest", complete: true, next_cursor: from + limit < found.length ? String(from + limit) : null }) : nothing();
}
/** Whether she may name the signed-in person: by their yes, or because members are included. */
const known = () => ["on", "included"].includes(sampleState.recognition.state);
/** Those whom Nora may name in one, and what the signed-in person said of it goes before what she takes them for. */
const MAYBE = "photo-7-0", NAMELESS: Record<string, Who> = { "photo-5-0": "ravi" };
function namedIn({ item: { id }, who }: Held): Who[] {
  const said = sampleState.faces.get(id), on = known();
  return [...who.filter((w, i) => (w === "you" ? on && said === undefined && id !== MAYBE : NAMELESS[id] !== w && said !== i)), ...(on && typeof said === "number" ? ["you" as const] : [])];
}
const inWords = (h: Held): Held => ({ ...h, item: { ...h.item, people: namedIn(h).map((w) => people[w]) } });
export function markList(id: string) {
  const h = all.find((one) => one.item.id === id);
  if (!h) return nothing();
  const names = namedIn(h), [w, high] = h.size, on = known(), said = sampleState.faces.get(id);
  const [y, most] = h.scene === "cake" ? [high * 0.81, 170] : [high + 6, h.scene === "gate" ? 170 : h.scene === "ferry" ? 150 : 200], size = Math.min(most, (w * 0.82) / Math.max(1.6, h.who.length * 1.12));
  const items = h.who.map((who, i): Schemas["MediaMark"] => {
    const mine = on && said === i, top = y + (i % 2) * size * 0.08 - size * 1.62, left = w / 2 + (i - (h.who.length - 1) / 2) * size * 1.12 - size / 2;
    const maybe = on && who === "you" && id === MAYBE && said === undefined, known = mine || names.includes(who);
    return { id: `${id}-face-${i}`, state: mine ? "confirmed" : maybe ? "maybe_you" : known ? "recognised" : "unnamed", person: mine || maybe ? people.you : known ? people[who] : null, box: { x: left / w, y: top / high, width: size / w, height: size / high }, at_second: null };
  });
  return ok(page(items, "face"));
}
/** The pictures Nora learned the signed-in person's face from: their own posts, and those they said show them. */
const learnedFrom = () => (!known() ? [] : all.filter((h) => !sampleState.unlearned.has(h.item.id) && sampleState.faces.get(h.item.id) !== "no" && (typeof sampleState.faces.get(h.item.id) === "number" || (h.who.includes("you") && h.item.source.kind === "post" && h.item.source.posted_by?.id === people.you.id && h.item.id !== MAYBE))));
export const referenceList = () => ok(page(learnedFrom().map(({ item: i }): Schemas["FaceReferenceItem"] => ({ id: `ref-${i.id}`, unit: UNIT, learned_from_at: i.shared_at, confirmed: typeof sampleState.faces.get(i.id) === "number", small: shown(i).small })), "learned_from_at desc,id"));
/** What the signed-in person says of their own face. */
export function sayOfFace({ kind, subject }: { kind: Schemas["FaceOperationItem"]["kind"]; subject: string }): Pick<Schemas["FaceOperationItem"], "outcome" | "reason" | "turned_off"> {
  const no = (reason: Schemas["FaceOperationItem"]["reason"]) => ({ outcome: "rejected" as const, reason, turned_off: false }), [, photo, face] = /^(photo-\d+-\d+)-face-(\d+)$/.exec(subject) ?? [];
  if (kind === "name_own_face") {
    const mark = markList(photo ?? "").payload?.items.find((m) => m.id === subject);
    if (!mark) return no("no_such_mark");
    if (!known()) return no("recognition_off");
    if (mark.person && mark.person.id !== people.you.id) return no("already_named");
    sampleState.faces.set(photo!, Number(face));
  } else if (kind === "refuse_name") {
    if (!all.some((h) => h.item.id === subject)) return no("no_such_medium");
    sampleState.faces.set(subject, "no");
  } else {
    const id = subject.replace("ref-", "");
    if (!learnedFrom().some((h) => h.item.id === id)) return no("no_such_reference");
    sampleState.unlearned.add(id);
    sampleState.faces.set(id, "no");
    if (!learnedFrom().length) {
      sampleState.recognition = { state: "off", since: new Date().toISOString() };
      announce("you");
      announce("pictures");
      return { outcome: "complete", reason: null, turned_off: true };
    }
  }
  announce("pictures");
  return { outcome: "complete", reason: null, turned_off: false };
}
export function mediaItem(id: string) {
  const found = all.find((h) => h.item.id === id), one = found && inWords(found);
  return one ? ok({ ...shown(one.item), caption: one.caption, reading: one.reading, faces_sought: one.item.kind === "picture", withheld: one.item.kind === "video" ? "type" : null, /** The sample has no film to play. */ full: one.item.kind === "video" ? null : { key: `${id}/whole`, hash: "b".repeat(64), media_type: "image/svg+xml", size: 240_000, width: one.size[0], height: one.size[1] } }) : nothing();
}
