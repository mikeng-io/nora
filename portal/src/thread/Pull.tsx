import { useEffect, useRef } from "react";
import { still } from "./pace";

const LINE = 10, KNOT = 22, GIVE = 13;
const smooth = (v: number) => { const x = Math.min(1, Math.max(0, v)); return x * x * (3 - 2 * x); };

/** The stretch of the page's thread beside one row. It leans to the hand that is over the row, and springs back when it leaves. */
export function Pull({ first, last }: { first: boolean; last: boolean }) {
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => {
    const el = svg.current!, row = el.parentElement!;
    const [path, knot] = [el.querySelector("path")!, el.querySelector("circle")!];
    let high = row.offsetHeight, frame = 0, before = 0;
    const s = { x: 0, speed: 0, to: 0, y: KNOT, toY: KNOT };
    const lay = () => {
      const top = first ? KNOT : 0, end = last ? KNOT : high;
      const y = Math.min(end - 1, Math.max(top + 1, s.y)), x = LINE + s.x;
      path.setAttribute("d", end <= top ? "" : `M${LINE} ${top} C${LINE} ${top + (y - top) * 0.5} ${x} ${top + (y - top) * 0.55} ${x} ${y} C${x} ${y + (end - y) * 0.45} ${LINE} ${y + (end - y) * 0.5} ${LINE} ${end}`);
      const lean = first || last ? 0 : KNOT < y ? smooth((KNOT - top) / (y - top)) : smooth((end - KNOT) / (end - y));
      knot.setAttribute("cx", String(LINE + s.x * lean));
    };
    const beat = (now: number) => {
      const dt = Math.min(now - (before || now - 16), 32) / 1000;
      before = now;
      s.y += (s.toY - s.y) * (1 - Math.exp(-dt * 14));
      s.speed += (340 * (s.to - s.x) - 9 * s.speed) * dt;
      s.x += s.speed * dt;
      const rests = Math.abs(s.to - s.x) + Math.abs(s.speed) * 0.02 + Math.abs(s.toY - s.y) * 0.1 < 0.05;
      if (rests) { s.x = s.to; s.speed = 0; }
      lay();
      frame = rests ? 0 : requestAnimationFrame(beat);
      if (rests) before = 0;
    };
    const go = () => { if (!frame && !still()) frame = requestAnimationFrame(beat); };
    const move = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      const y = e.clientY - row.getBoundingClientRect().top;
      if (!s.to) s.y = y;
      s.toY = y;
      s.to = GIVE;
      go();
    };
    const leave = () => { s.to = 0; go(); };
    const size = new ResizeObserver(() => { high = row.offsetHeight; lay(); });
    size.observe(row);
    row.addEventListener("pointermove", move, { passive: true });
    row.addEventListener("pointerleave", leave);
    lay();
    return () => {
      cancelAnimationFrame(frame);
      size.disconnect();
      row.removeEventListener("pointermove", move);
      row.removeEventListener("pointerleave", leave);
    };
  }, [first, last]);
  return <svg ref={svg} className="pulled" aria-hidden="true"><path /><circle cx={LINE} cy={KNOT} r="5" /></svg>;
}
