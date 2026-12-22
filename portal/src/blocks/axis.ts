import type { Props } from "./blocks";

type Given = Props<"Schedule">;
type Block = Given["lanes"][number]["blocks"][number];
/** Between which two times a block lies, as their places on the axis, and which of the lane's tracks it is on. */
type Laid = Block & { row: number; end: number; track: number };
type Layout = { times: (string | null)[]; heights: number[]; lanes: { name: string; tracks: number; blocks: Laid[] }[] };

const minutes = (time: string) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
const DAY = 1440;
/** Pixels to a minute. A stretch is never too low for the time beside it, nor so high that nothing is on the screen. */
const PACE = 0.7, LOW = 22, HIGH = 88;

/**
 * Everybody's time on one axis. Every time that is written is a line on it, and what is written always has a place:
 * an axis or a block that ends before it begins ends the next day, and what lies outside the axis makes it longer.
 */
export function layOut({ start, end, lanes }: Given): Layout {
  const first = minutes(start), last = minutes(end) <= first ? minutes(end) + DAY : minutes(end);
  const named = new Map([[first, start], [last, end]]);
  const spans = lanes.map(({ blocks }) => blocks.map((b) => {
    const from = minutes(b.from) + (last > DAY && minutes(b.from) < first ? DAY : 0);
    const to = from + ((minutes(b.to) - minutes(b.from) + DAY) % DAY);
    named.set(from, b.from).set(to, b.to);
    return { b, from, to: to === from ? from + 0.5 : to };
  }));
  const lines = [...new Set([...named.keys(), ...spans.flat().map((s) => s.to)])].sort((a, b) => a - b);
  return {
    times: lines.map((l) => named.get(l) ?? null),
    heights: lines.slice(1).map((l, i) => Math.min(HIGH, Math.max(LOW, Math.round((l - lines[i]!) * PACE)))),
    lanes: lanes.map(({ name }, n) => {
      const free: number[] = [];
      const blocks = [...spans[n]!].sort((a, b) => a.from - b.from || a.to - b.to).map(({ b, from, to }): Laid => {
        const track = free.findIndex((until) => until <= from), on = track < 0 ? free.length : track;
        free[on] = to;
        return { ...b, row: lines.indexOf(from), end: lines.indexOf(to), track: on };
      });
      return { name, tracks: Math.max(1, free.length), blocks };
    }),
  };
}
