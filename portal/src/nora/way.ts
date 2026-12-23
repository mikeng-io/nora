/** A place on the page that her thread runs through, and which way it runs there. */
export type Point = { x: number; y: number; way: "down" | "right" | "left" };

const n = (v: number) => Math.round(v * 10) / 10;
const ahead = { down: [0, 1], right: [1, 0], left: [-1, 0] } as const;

/** What hangs on it, row under row, in the order in which one thread reaches it: there along one row and back along the next. */
export function turned(hooks: { x: number; y: number }[]): Point[] {
  const rows: { x: number; y: number }[][] = [];
  for (const hook of hooks) (rows.at(-1)?.[0] && Math.abs(rows.at(-1)![0]!.y - hook.y) < 8 ? rows.at(-1)! : rows[rows.push([]) - 1]!).push(hook);
  return rows.flatMap((row, i) => (i % 2 ? [...row].reverse() : row).map((hook) => ({ ...hook, way: i % 2 ? "left" as const : "right" as const })));
}

/** The thread through all of them. Where it turns back it goes round at `edge`, outside of the words that hang there. */
export function drawn(points: Point[], edge: { left: number; right: number }): string {
  const [first, ...rest] = points;
  if (!first) return "";
  let at = first, d = `M${n(first.x)} ${n(first.y)}`;
  for (const to of rest) {
    const across = Math.abs(to.x - at.x), under = Math.abs(to.y - at.y);
    if (at.way !== "down" && to.way !== "down" && at.way !== to.way) {
      const out = edge[at.way], round = Math.min(76, under * 0.45), near = (x: number) => n(x + (out - x) * 0.72);
      d += `C${near(at.x)} ${n(at.y)} ${n(out)} ${n(at.y + round * 0.2)} ${n(out)} ${n(at.y + round)}V${n(to.y - round)}C${n(out)} ${n(to.y - round * 0.2)} ${near(to.x)} ${n(to.y)} ${n(to.x)} ${n(to.y)}`;
    } else if (at.way === to.way && at.way !== "down" && under < 8) {
      // Between two weights it rises a little.
      const middle = (at.x + to.x) / 2, by = (to.x - at.x) / 4, up = at.y - Math.min(12, across / 12);
      d += `C${n(at.x + by)} ${n(at.y)} ${n(middle - by)} ${n(up)} ${n(middle)} ${n(up)}S${n(to.x - by)} ${n(to.y)} ${n(to.x)} ${n(to.y)}`;
    } else {
      const pull = (p: Point, by: 1 | -1) => { const [x, y] = ahead[p.way], far = 0.6 * (x ? across : under); return `${n(p.x + x * far * by)} ${n(p.y + y * far * by)}`; };
      d += `C${pull(at, 1)} ${pull(to, -1)} ${n(to.x)} ${n(to.y)}`;
    }
    at = to;
  }
  return d;
}
