import { useLayoutEffect, useRef, useState } from "react";
import { drawn, turned, type Point } from "./way";

/** How far outside of the words it runs, how far from the edge of a phone at least, and where in what hangs on it the knot is. */
const OUT = 14, CLEAR = 8, KNOT = { x: 32, y: -1 };

/** Her thread down her page. It leaves the rosette, carries what she can do, runs down beside the rest, and ends at the ways on.
    What it is led by says so in `data-on`; it lies behind all of it and says nothing by itself. */
export function Cord() {
  const svg = useRef<SVGSVGElement>(null), [{ d, from }, set] = useState({ d: "", from: 0 });
  useLayoutEffect(() => {
    const el = svg.current!, page = el.parentElement!;
    const measure = () => {
      const box = el.getBoundingClientRect(), left = Math.max(CLEAR - box.left, -OUT), right = Math.min(box.width + OUT, innerWidth - CLEAR - box.left), points: Point[] = [];
      const lies = (e: Element) => { const r = e.getBoundingClientRect(); return { left: r.left - box.left, top: r.top - box.top, width: r.width, height: r.height }; };
      const all = [...page.querySelectorAll<HTMLElement>("[data-on]")], of = (on: string) => all.filter((e) => e.dataset.on === on).map(lies);
      const middle = (b: ReturnType<typeof lies>) => ({ x: b.left + b.width / 2, y: b.top + b.height / 2 });
      const hooks = turned(of("hook").map((b) => ({ x: b.left + KNOT.x, y: b.top + KNOT.y }))), ends = of("end").map(middle), beside = ends.length > 1 && Math.abs(ends[0]!.y - ends[1]!.y) < 8;
      for (const e of all) {
        const b = lies(e);
        if (e.dataset.on === "clasp") {
          // On a phone her name stands under the clasp, so it goes past that as well.
          const hail = lies(e.parentElement!);
          points.push({ x: b.left + b.width * 0.1, y: b.top + b.height * 0.52, way: "down" }, { x: left, y: hail.top + hail.height, way: "down" });
        }
        if (e.dataset.on === "past") for (const y of [b.top + 16, b.top + b.height]) points.push({ x: left, y, way: "down" });
        if (e.dataset.on === "hung") {
          points.push(...hooks);
          // Where the last row leads to the right, it comes back under all of it.
          if (hooks.at(-1)?.way === "right") points.push({ x: b.left + b.width / 2, y: b.top + b.height + 8, way: "left" });
        }
      }
      points.push(...ends.map((end) => ({ ...end, way: beside ? "right" as const : "down" as const })));
      set({ d: drawn(points, { left, right }), from: points[0]?.y ?? 0 });
    };
    const seen = new ResizeObserver(measure);
    measure();
    seen.observe(page);
    return () => seen.disconnect();
  }, []);
  return (
    <svg ref={svg} className="cord" aria-hidden="true">
      <linearGradient id="cord" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1={from} y2={from + 200}><stop /><stop offset=".2" /><stop offset="1" /></linearGradient>
      {d && <path d={d} pathLength={1} />}
    </svg>
  );
}
