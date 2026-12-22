import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { q } from "../api/queries";
import { useDark } from "../shell/dark";
import { energy, moodOf, stirred, type Mood } from "./mood";
import { DRIFT, onStill, still } from "./pace";

/** How the thread lies in each mood: how far its turns fan out, how deep its five petals are, how fast it goes round, and whether a light runs along it. */
const LIE: Record<Mood, { fan: number; deep: number; round: number; run: number }> = {
  away: { fan: 0.12, deep: 0.02, round: 0, run: 0 },
  resting: { fan: 0.7, deep: 0.06, round: 0.05, run: 0 },
  awake: { fan: 1.5, deep: 0.1, round: 0.16, run: 0 },
  listening: { fan: 2.2, deep: 0.12, round: 0.3, run: 0 },
  thinking: { fan: 6.28, deep: 0.1, round: 1.1, run: 1 },
  speaking: { fan: 1.9, deep: 0.12, round: 0.4, run: 0 },
};

/** Nora's clasp with her thread wound about it in five petals. It moves as she listens, works and answers. */
export function Rosette({ size, className }: { size: number; className?: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useQuery(q.nora).data?.payload?.state;
  const working = !!useQuery(q.progress).data?.payload;
  const mood = moodOf(state, working, stirred.use());
  const now = useRef(mood);
  const wake = useRef(() => {});
  const dark = useDark();
  now.current = mood;

  useEffect(() => {
    const el = canvas.current!;
    const pen = el.getContext("2d");
    if (!pen) return;
    const ratio = Math.min(devicePixelRatio, 2);
    el.width = el.height = Math.round(size * ratio);
    const turns = size > 90 ? 26 : size > 40 ? 12 : 9;
    const dots = size > 90 ? 180 : 90;
    const thick = size > 90 ? 0.9 : 0.8;
    const lie = { ...LIE[now.current] };
    let frame = 0, last = 0, angle = 0.3, seen = true;

    const draw = (t: number) => {
      frame = 0;
      const calm = now.current === "awake" || now.current === "resting" || now.current === "away";
      if (!still() && calm && last && t - last < DRIFT && energy.typed + energy.spoke < 0.02) { frame = requestAnimationFrame(draw); return; }
      const dt = Math.min(t - (last || t - 16), 64) / 1000;
      last = t;
      const to = LIE[now.current];
      const by = still() ? 1 : 1 - Math.exp(-dt * 4);
      for (const k of ["fan", "deep", "round", "run"] as const) lie[k] += (to[k] - lie[k]) * by;
      angle += lie.round * dt;
      energy.typed *= Math.exp(-dt * 2.2 / Math.max(1, drawing.size));
      energy.spoke *= Math.exp(-dt * 1.1 / Math.max(1, drawing.size));
      const colour = getComputedStyle(el).color;
      const loud = still() ? 0 : energy.spoke, near = still() ? 0 : energy.typed;
      const s = t / 1000;
      pen.setTransform(ratio * size / 2, 0, 0, ratio * size / 2, ratio * size / 2, ratio * size / 2);
      pen.clearRect(-1, -1, 2, 2);
      pen.strokeStyle = colour;
      pen.lineJoin = "round";
      const at = (i: number, a: number) => {
        const turn = i / turns;
        const petals = Math.cos(5 * (a - angle * 0.4) + turn * lie.fan + angle);
        const ripple = loud * 0.05 * Math.sin(17 * a - s * 14 + turn * 2) + near * 0.035 * Math.sin(9 * a + s * 9 + i);
        return 0.82 + (lie.deep + near * 0.04) * petals - 0.05 * turn + ripple;
      };
      const go = (i: number, from: number, long: number) => {
        pen.beginPath();
        const n = Math.ceil((dots * long) / 6.2832);
        for (let j = 0; j <= n; j++) {
          const a = from + (j / n) * long, r = at(i, a);
          pen.lineTo(Math.cos(a) * r, Math.sin(a) * r);
        }
        pen.stroke();
      };
      pen.lineWidth = (thick * 2) / size;
      for (let i = 0; i < turns; i++) {
        pen.globalAlpha = 0.3 + 0.4 * (0.5 + 0.5 * Math.cos((i / turns) * 6.28 + angle * 2));
        go(i, 0, 6.2832);
      }
      if (lie.run > 0.02) {
        pen.lineWidth = (thick * 4.4) / size;
        pen.lineCap = "round";
        for (let k = 0; k < 12; k++) {
          pen.globalAlpha = lie.run * (k / 12) ** 2;
          go(0, s * 3.4 + k * 0.09, 0.1);
        }
      }
      if (!still() && seen && !document.hidden) frame = requestAnimationFrame(draw);
      else last = 0;
    };
    const ask = () => { if (!frame && seen && !document.hidden) frame = requestAnimationFrame(draw); };
    const view = new IntersectionObserver(([e]) => { seen = !!e?.isIntersecting; ask(); });
    view.observe(el);
    drawing.add(el);
    wake.current = ask;
    const off = onStill(ask);
    document.addEventListener("visibilitychange", ask);
    ask();
    return () => {
      cancelAnimationFrame(frame);
      view.disconnect();
      drawing.delete(el);
      off();
      document.removeEventListener("visibilitychange", ask);
      wake.current = () => {};
    };
  }, [size]);
  useEffect(() => wake.current(), [mood, dark]);
  return (
    <span className={className ? `rosette ${className}` : "rosette"} data-mood={mood} style={{ width: size, height: size }}>
      <canvas ref={canvas} aria-hidden="true" />
      <img src={emblem} alt="" />
    </span>
  );
}

/** The rosettes on screen, which share one energy. */
const drawing = new Set<Element>();
