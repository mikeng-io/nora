// How the ribbon lies on each page. A page says it in parts of the space it leaves free, so it
// lies the same way on any window.
import { store } from "../shell/store";
import type { Pose } from "./strands";

type Box = { left: number; top: number; width: number; height: number };
type Way = Omit<Pose, "line" | "wide"> & { line: [number, number][]; wide: [number, number, number] };

const WAYS = {
  documents: { line: [[1.5, 0.16], [0.86, 0.5], [1.02, 0.8], [0.7, 1.1]], wide: [0.1, 0.07, 0.18], turns: 1.6, shown: 0.5, gilt: 0, tied: 0.12 },
  music: { line: [[-0.36, 0.3], [0.2, 0.02], [0.5, 0.62], [1.5, 0.5]], wide: [0.1, 0.07, 0.2], turns: 2.2, shown: 0.45, gilt: 0, tied: 1 },
  none: { line: [[1.2, -0.2], [1, 0.2], [1.1, 0.6], [1.2, 1.2]], wide: [0.1, 0.1, 0.1], turns: 2, shown: 0, gilt: 0, tied: 0.12 },
} satisfies Record<string, Way>;

const PAGES: [RegExp, keyof typeof WAYS][] = [
  [/^\/documents\//, "documents"], [/^\/music/, "music"],
];

/** The ribbon's lie on a page. The map is a world of its own, so there it is put away. */
export function poseFor(path: string, box: Box): Pose {
  const way: Way = WAYS[PAGES.find(([p]) => p.test(path))?.[1] ?? "none"];
  const unit = Math.min(box.width, box.height * 1.2);
  return {
    ...way,
    line: way.line.map(([x, y]) => [box.left + x * box.width, box.top + y * box.height]),
    wide: way.wide.map((w) => w * unit) as Pose["wide"],
  };
}

/** From the last knot of the story on the sign-in page: one cord that opens out to everyone. */
export function poseFromCord([x, y]: [number, number], width: number, height: number): Pose {
  const low = height * 0.97;
  return {
    line: [[x, y], [x, y + (low - y) * 1.5], [width * 0.46, height * 1.02], [width * 1.06, height * 0.7]],
    wide: [0.6, Math.min(74, height * 0.09), height * 0.3], turns: 2.3, shown: 1, gilt: 0.42, tied: 1,
  };
}

/** Under what a page has to say to somebody who is not signed in: it begins where the words end, and goes with them. */
export function poseUnder(y: number, width: number, height: number): Pose {
  const tall = Math.min(300, Math.max(180, height * 0.32)), half = tall * 0.3;
  return {
    line: [[width * -0.12, y + tall * 0.85], [width * 0.3, y + half * 0.6], [width * 0.62, y + tall], [width * 1.12, y + half * 0.8]],
    wide: [half * 0.7, half * 0.8, half], turns: 2.2, shown: 0.85, gilt: 0, tied: 1,
  };
}

/** In the corner beside a page's title, above the first words that take the whole width, which begin at `low`. */
export function poseCorner(low: number, { left, width }: Box): Pose {
  return {
    line: [[left + width * 0.36, low * -0.6], [left + width * 0.62, low * 0.65], [left + width * 0.8, low * 0.36], [left + width * 1.16, low * 0.8]],
    wide: [low * 0.28, low * 0.16, low * 0.32], turns: 1.7, shown: 0.6, gilt: 0, tied: 1,
  };
}

/** Beside the list of threads, whose words leave it the right side of a wide page: from the edge below `under`, where the line of what comes next ends, and down. A phone has no such side, so there it hangs in the corner. */
export function poseBeside(under: number, low: number, box: Box): Pose {
  const { left, width, height } = box, down = Math.max(height - under, 360);
  return width < 704 ? poseCorner(low, box) : {
    line: [[left + width * 1.3, under - 10], [left + width * 0.6, under + down * 0.26], [left + width * 1.04, under + down * 0.66], [left + width * 0.8, under + down * 1.2]],
    wide: [30, width * 0.08, width * 0.12], turns: 2.2, shown: 0.6, gilt: 0, tied: 0.12,
  };
}

/** Behind the card that a page begins with, which hides it but at its sides and above it. */
export function poseBehind({ top, height }: Pick<Box, "top" | "height">, { left, width }: Box): Pose {
  const at = (x: number, y: number): [number, number] => [left + width * x, top + height * y];
  return { line: [at(-0.3, 0.9), at(0.3, 0.75), at(0.66, -1.5), at(1.3, 0.7)], wide: [height * 0.3, height * 0.26, height * 0.3], turns: 2, shown: 0.6, gilt: 0, tied: 1 };
}

/** Under a page about one thing, whose words end at `under`: across what is left of the window, and it goes with the page. Where the window ends with it but a longer column stands to the right, from `beside` on, it takes what is free under the shorter one and turns down. */
export function poseAfter(under: number, { left, width, height }: Box, beside?: number): Pose {
  const room = beside && beside - left, tall = Math.min(Math.max(height - under, 120), room ? Infinity : 460);
  const at = (x: number, y: number): [number, number] => [left + (room || width) * x, under + tall * y];
  return {
    line: room ? [at(-0.5, 1), at(0.42, 0.1), at(0.92, 0.42), at(0.5, 1.36)] : [at(-0.3, 1.04), at(0.36, 0.5), at(0.6, 1.16), at(1.26, 0.2)],
    wide: [tall * 0.2, tall * (room ? 0.12 : 0.16), tall * 0.26], turns: 2, shown: 0.6, gilt: 0, tied: 1,
  };
}

/** Counts up whenever what the ribbon is tied to on an empty page came, moved or went. */
export const tied = store(0);

/** From the last stitch of what is drawn on an empty page, to where the page has room: on from a thread that hangs at its left, or from the right back below the words, which end at `under`. */
export function poseFromTie([x, y]: [number, number], under: number, { left, width, height }: Box): Pose {
  const narrow = width < 640, hangs = x < left + width * 0.3;
  return {
    line: hangs ? [[x, y], [x, y + height * 0.3], [left + width * 0.6, y + height * 0.42], [left + width * 1.4, y - height * 0.12]]
      : narrow ? [[x, y], [left + width * 1.35, y], [left + width * 1.2, under + height * 0.42], [left - width * 0.4, under + 90]]
      : [[x, y], [x + width * 0.3, y - height * 0.04], [left + width * 0.95, y + height * 0.52], [left - width * 0.3, y + height * 0.42]],
    wide: narrow ? [0.6, 24, 70] : [0.6, Math.min(56, height * 0.08), height * 0.2], turns: narrow ? 1.6 : 2.1, shown: 0.9, gilt: 0.34, tied: 1,
  };
}

/** From a stamen of her clasp: what she holds, going out across the top of her page. */
export function poseFromClasp([x, y]: [number, number], { left, width, height: whole }: Box): Pose {
  // On a tall window it would sink into the words under her name.
  const height = Math.min(whole, 960);
  // Where her name stands under the clasp there is little way to go before the edge, so it goes there almost straight; beside it the way leads under the words.
  const narrow = width < 604;
  return {
    line: narrow
      ? [[x, y], [x + width * 0.2, y + 64], [left + width * 0.8, y + 40], [left + width * 1.2, y - 60]]
      : [[x, y], [x + width * 0.24, y + height * 0.21], [left + width * 0.8, y + height * 0.21], [left + width * 1.5, y - height * 0.04]],
    wide: narrow ? [0.6, 20, 70] : [0.6, Math.min(48, height * 0.07), height * 0.17], turns: narrow ? 1.6 : 2.1, shown: 0.9, gilt: 0.4, tied: 1,
  };
}
