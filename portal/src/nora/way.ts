/** A place on the page that her thread runs through, and which way it runs there. */
export type Point = { x: number; y: number; way: "down" | "right" | "left" };

/** What on the page leads the thread, and where it is: her clasp in the head of the page, words it passes, the list it carries with each thing that hangs there, and where it ends. */
export type Station = { on: "hail" | "clasp" | "past" | "hung" | "hook" | "end"; left: number; top: number; width: number; height: number };
type Edge = { left: number; right: number };

/** How round it turns, first and last: words begin well below a knot and end close above the next. */
const ROUND = [76, 50];
/** Where in what hangs on the thread its knot is, how far under the last one it is outside of the words again, and how far off two rows may stand and be one. */
const KNOT = { x: 32, y: -1 }, SOON = 60, LEVEL = 8;

const n = (v: number) => Math.round(v * 10) / 10;
const ahead = { down: [0, 1], right: [1, 0], left: [-1, 0] } as const;

/** What hangs on it, row under row, in the order in which one thread reaches it: there along one row and back along the next. */
export function turned(hooks: { x: number; y: number }[]): Point[] {
  const rows: { x: number; y: number }[][] = [];
  for (const hook of hooks) (rows.at(-1)?.[0] && Math.abs(rows.at(-1)![0]!.y - hook.y) < LEVEL ? rows.at(-1)! : rows[rows.push([]) - 1]!).push(hook);
  return rows.flatMap((row, i) => (i % 2 ? [...row].reverse() : row).map((hook) => ({ ...hook, way: i % 2 ? "left" as const : "right" as const })));
}

/** The points it runs through, in the order of the page. */
export function course(stations: Station[], edge: Edge): Point[] {
  const middle = (b: Station) => ({ x: b.left + b.width / 2, y: b.top + b.height / 2 }), of = (on: Station["on"]) => stations.filter((s) => s.on === on);
  const hooks = turned(of("hook").map((b) => ({ x: b.left + KNOT.x, y: b.top + KNOT.y }))), ends = of("end").map(middle), beside = ends.length > 1 && Math.abs(ends[0]!.y - ends[1]!.y) < LEVEL;
  const points = stations.flatMap((b): Point[] => {
    // On a phone her name stands under the clasp, so the head of the page is passed as well.
    if (b.on === "clasp") return [{ x: b.left + b.width * 0.1, y: b.top + b.height * 0.52, way: "down" }, ...of("hail").map((h) => ({ x: edge.left, y: h.top + h.height, way: "down" as const }))];
    if (b.on === "past") return [b.top + 16, b.top + b.height].map((y) => ({ x: edge.left, y, way: "down" }));
    if (b.on !== "hung" || !hooks.length) return [];
    // After the last knot it is outside of the words at once, and where the row leads to the right it comes back under all of it.
    return [...hooks, hooks.at(-1)!.way === "right" ? { x: b.left + b.width / 2, y: b.top + b.height + 8, way: "left" } : { x: edge.left, y: hooks.at(-1)!.y + SOON, way: "down" }];
  });
  return [...points, ...ends.map((end) => ({ ...end, way: beside ? "right" as const : "down" as const }))];
}

/** The thread through all of them. Where it turns back it goes round at `edge`, outside of the words that hang there. */
export function drawn(points: Point[], edge: Edge): string {
  const [start, ...rest] = points;
  if (!start) return "";
  let at = start, d = `M${n(start.x)} ${n(start.y)}`;
  for (const to of rest) {
    const across = Math.abs(to.x - at.x), under = Math.abs(to.y - at.y);
    if (at.way !== "down" && to.way !== "down" && at.way !== to.way) {
      const out = edge[at.way], [first, last] = ROUND.map((r) => Math.min(r, under * 0.45)) as [number, number], near = (x: number) => n(out - Math.sign(out - x) * Math.min(Math.abs(out - x) * 0.28, 40));
      d += `C${near(at.x)} ${n(at.y)} ${n(out)} ${n(at.y + first * 0.2)} ${n(out)} ${n(at.y + first)}V${n(to.y - last)}C${n(out)} ${n(to.y - last * 0.2)} ${near(to.x)} ${n(to.y)} ${n(to.x)} ${n(to.y)}`;
    } else if (at.way === to.way && at.way !== "down" && under < LEVEL) {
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
