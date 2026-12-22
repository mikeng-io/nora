import { Pause, Play } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { t } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { onStill, still } from "../thread/pace";
import { dayLabel } from "../time";
import { FARTHEST } from "./holdings";
import { DAY, type Graph } from "./model";
import type { Scene } from "./scene";

const WEAVES = 15_000;

/** The one moment the graph shows, from the first day to now. Drawn back, what came later comes undone; let run, all that was read is woven again. */
export function Passage({ graph, scene, onScene }: { graph: Graph; scene: () => Scene | null; onScene: (place: ((s: Scene) => void) | null) => void }) {
  const range = useRef<HTMLInputElement>(null);
  const word = useRef<HTMLSpanElement>(null);
  const [runs, setRuns] = useState(false);
  const [past, setPast] = useState(false);
  const quiet = useSyncExternalStore(onStill, still);
  // Whoever came yesterday has a day to draw back, too. While there is more to read it goes as far as that may; it stays as it is, or the thumb would leave the hand.
  const [from] = useState(() => (graph.since > -FARTHEST ? -FARTHEST : Math.min(-1, Math.floor(graph.first))));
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

  // How much was said and done from week to week, as a line one can see the busy times by.
  const line = useMemo(() => {
    const weeks = Math.ceil(-from / 7), counts = Array.from({ length: weeks }, () => 0), week = (t: number) => Math.min(weeks - 1, Math.floor((t - from) / 7));
    for (const k of graph.knots) if (k.t >= graph.since) counts[Math.max(0, week(k.t))]!++;
    // It begins where reading did: nothing is known of the weeks before.
    const begin = Math.max(0, week(Math.max(graph.first, graph.since))), most = Math.max(...counts);
    if (weeks - begin < 2 || !most) return "";
    const x = (i: number) => (i / (weeks - 1)) * 100;
    return counts.slice(begin).map((n, j) => { const i = begin + j; return `${j ? `S${x(i - 0.5)} ${20 - (n / most) * 18} ` : "M"}${x(i)} ${20 - (n / most) * 18}`; }).join("");
  }, [graph, from]);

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
        <svg viewBox="0 0 100 20" preserveAspectRatio="none" aria-hidden="true"><path d={line} /></svg>
        <input
          ref={range} className="range" type="range" min={from} max={0} step={0.25} defaultValue={0} aria-label={t("graph.moment")}
          onChange={(e) => { const s = scene(); s?.halt(); s?.seek(graph.present + Number(e.target.value), true); s?.toPast(); }}
        />
      </div>
      <span className="mono" ref={word}>{t("circle.now")}</span>
    </Glaze>
  );
}
