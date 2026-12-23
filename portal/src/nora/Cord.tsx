import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { course, drawn, type Station } from "./way";

/** How far outside of the words it runs, and how far from the edge of a phone at least. */
const OUT = 14, CLEAR = 8;

/** Her thread down her page. It leaves the rosette, carries what she can do, runs down beside the rest, and ends at the ways on.
    What it is led by says so in `data-on`; it lies behind all of it and says nothing by itself. */
export function Cord() {
  const svg = useRef<SVGSVGElement>(null), [{ d, from }, set] = useState({ d: "", from: 0 });
  useLayoutEffect(() => {
    const el = svg.current!, page = el.parentElement!;
    const measure = () => {
      const box = el.getBoundingClientRect(), edge = { left: Math.max(CLEAR - box.left, -OUT), right: Math.min(box.width + OUT, innerWidth - CLEAR - box.left) };
      const stations = [...page.querySelectorAll<HTMLElement>("[data-on]")].map((e): Station => { const b = e.getBoundingClientRect(); return { on: e.dataset.on as Station["on"], left: b.left - box.left, top: b.top - box.top, width: b.width, height: b.height }; });
      const points = course(stations, edge);
      set({ d: drawn(points, edge), from: points[0]?.y ?? 0 });
    };
    // While something opens the page grows with every picture, and a thread that came one later would leave its knots.
    const seen = new ResizeObserver(() => flushSync(measure));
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
