// How each person is drawn: a face worked out from their id, until they choose another themselves.
import { Avatar as Drawn, Style } from "@dicebear/core";
import moods from "@dicebear/styles/moods.json";
import type { Look } from "../api/proposed";
import { store } from "./store";

/** Ten hues, a clear step apart from each other and from copper, petal and the state colours. */
export const HUES = Array.from({ length: 10 }, (_, step) => (step < 3 ? 78 : 134) + step * 23.5);
export const SHAPES = ["circle", "squircle", "softSquare", "blob", "pebble", "bean", "hexagon", "wide", "tall"] as const;
export const EYES = ["pupils", "small", "bigPupils", "sparkle", "happy", "calm", "sleepy", "wink", "lookUp", "tallPupils"] as const;
export const MOUTHS = ["smile", "smileOpen", "grin", "line", "smirk", "cat", "open", "tongue", "teeth", "bigSmile"] as const;

/** The one chosen, or those to pick from by their id; one this list does not know counts as none. */
const from = <T extends string>(list: readonly T[], chosen: string | null | undefined, some = list.length): T[] =>
  list.filter((v) => v === chosen).concat(list.includes(chosen as T) ? [] : list.slice(0, some));

/** What each person chose, by their id. */
export const looks = store<ReadonlyMap<string, Look>>(new Map());

/** The hue their id gives them, so a person keeps one colour everywhere. */
function given(id: string): number {
  let h = 0x811c9dc5;
  for (const c of id) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  h = Math.imul(h ^ (h >>> 16), 0x85ebca6b) >>> 0;
  h = Math.imul(h ^ (h >>> 13), 0xc2b2ae35) >>> 0;
  return HUES[((h ^ (h >>> 16)) >>> 0) % 10]!;
}
export const hue = (id: string): number => looks.get().get(id)?.hue ?? given(id);

const style = new Style(moods);
/** Stand-ins for the drawing's colours, which the page's own take the place of so they follow light and dark. */
const PAINT = { "#010101": "var(--face-bg)", "#020202": "var(--face)", "#030303": "var(--face-ink)" };
const kept = new Map<string, string>();

/** The drawing without what is not drawn, its eyes in a group of their own because they move on their own. */
function bare(source: string): string {
  const root = new DOMParser().parseFromString(source, "image/svg+xml").documentElement;
  root.querySelector("metadata")?.remove();
  const eyes = root.querySelector('use[data-dicebear-component="eyes"]');
  const own = root.ownerDocument.createElementNS("http://www.w3.org/2000/svg", "g");
  own.setAttribute("class", "eyes");
  eyes?.replaceWith(own);
  if (eyes) own.append(eyes);
  return new XMLSerializer().serializeToString(root);
}

/** The face as SVG. `uid` keeps its inner names apart from those of every other face on the page. */
export function face(id: string, look: Look | undefined, uid: string): string {
  const { shape, eyes, mouth } = look ?? {};
  const key = [id, shape, eyes, mouth].join("/");
  let svg = kept.get(key);
  if (!svg) {
    svg = bare(new Drawn(style, {
      seed: id, backgroundColor: ["#010101"], faceColor: ["#020202"], inkColor: ["#030303"], cheeksProbability: 60,
      faceVariant: from(SHAPES, shape), eyesVariant: from(EYES, eyes, 6), mouthVariant: from(MOUTHS, mouth, 6),
    }).toString());
    for (const [stand, colour] of Object.entries(PAINT)) svg = svg.replaceAll(stand, colour);
    kept.set(key, svg);
  }
  return svg.replace(/(\bid="|url\(#|href="#)/g, `$1${uid}-`);
}
