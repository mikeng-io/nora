import { Pause, Play } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { t } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { onStill, still } from "../thread/pace";
import { dayLabel, writer } from "../time";
import { FARTHEST, WINDOW } from "./holdings";
import { DAY, type Graph } from "./model";
import type { Scene } from "./scene";
import { firstOf, ticksOf } from "./ticks";

const WEAVES = 15_000;
/** How many bars the line is made of at most. */
const BARS = 90;
const month = writer({ month: "short" });

/** The one moment the graph shows, from the first day to now. Drawn back, what came later comes undone; let run, all that was read is woven again. */
export function Passage({ graph, scene, onScene }: { graph: Graph; scene: () => Scene | null; onScene: (place: ((s: Scene) => void) | null) => void }) {
  const range = useRef<HTMLInputElement>(null);
  const word = useRef<HTMLSpanElement>(null);
  const [runs, setRuns] = useState(false);
  const [past, setPast] = useState(false);
  const quiet = useSyncExternalStore(onStill, still);
  // Whoever came yesterday has a day to draw back, too. It reaches as far as was read, and at once over the months that still come: their part of the line is drawn when they are there.
  const from = graph.since <= -FARTHEST ? Math.max(-FARTHEST, Math.min(-1, Math.floor(graph.first))) : Math.min(-WINDOW, graph.since);
  const label = (day: number) => (day >= 0 ? t("circle.now") : dayLabel(graph.zero + (graph.present + day) * DAY));
  useEffect(() => {
    let was = NaN;
    onScene((s) => {
      setRuns(s.running);
      setPast(!s.now);
      const day = s.now ? 0 : s.moment - graph.present;
      if (day === was || !range.current || !word.current) return;
      was = day;
      range.current.value = String(day);
      range.current.setAttribute("aria-valuetext", label(day));
      word.current.textContent = label(day);
    });
    return () => onScene(null);
  }, [graph, onScene]); // eslint-disable-line react-hooks/exhaustive-deps

  // How much was said and done from day to day, as a line one can see the busy times by, and the months under it.
  const line = useMemo(() => {
    const step = Math.max(1, -from / BARS), many = Math.ceil(-from / step), counts = Array.from({ length: many }, () => 0), place = (t: number) => Math.min(many - 1, Math.max(0, Math.floor((t - from) / step)));
    for (const k of graph.knots) if (k.t >= from && k.layer) counts[place(k.t)]!++;
    // A few loud days would press all the others flat.
    const most = Math.sqrt(Math.max(...counts));
    return most ? counts.flatMap((n, i) => (n ? [{ x: (i / many) * 100, wide: 100 / many, high: Math.max(0.08, Math.sqrt(n) / most) }] : [])) : [];
  }, [graph, from]);
  const months = useMemo(() => {
    const at = graph.zero + graph.present * DAY;
    return ticksOf(firstOf(at + from * DAY, 30), 30, 14, (d) => { const x = ((d - at) / DAY / -from) * 100 + 100; return x > 97 ? "end" : x < 1 ? "none" : [x, 0]; });
  }, [graph.zero, graph.present, from]);

  const run = () => {
    const s = scene();
    if (!s) return;
    if (runs) return s.halt();
    const at = s.moment - graph.present, start = Math.max(from, Math.min(-1, Math.floor(graph.first)));
    const begin = at > -1 ? start + Math.min(3, -start / 4) : at;
    if (at > -1) s.all(0);
    s.run(graph.present + begin, graph.present, WEAVES * Math.min(1, begin / start));
  };
  return (
    <Glaze className="gtime">
      {past && <p className="gpast small" role="status">{t("graph.asItStands")}</p>}
      {/* Where nothing moves by itself there is nothing to watch, and the moment is drawn by hand. */}
      {!quiet && <button className="ib" onClick={run} aria-label={t(runs ? "circle.pause" : "graph.weave")} title={t(runs ? "circle.pause" : "graph.weave")}>
        {runs ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}
      </button>}
      <div>
        <svg viewBox="0 0 100 1" preserveAspectRatio="none" aria-hidden="true">{line.map(({ x, wide, high }) => <rect key={x} x={x} y={1 - high} width={wide * 0.62} height={high} />)}</svg>
        <input
          ref={range} className="range" type="range" min={from} max={0} step={0.25} defaultValue={0} aria-label={t("graph.moment")}
          onChange={(e) => { const s = scene(); s?.halt(); s?.seek(graph.present + Number(e.target.value), true); s?.toPast(); }}
        />
        <div className="gmonths" aria-hidden="true">{months.map(({ d, x }) => <span key={d} style={{ left: `${x}%` }}>{month().format(d)}</span>)}</div>
      </div>
      <span className="mono" ref={word}>{t("circle.now")}</span>
    </Glaze>
  );
}
