import { useEffect, useMemo, useRef, useState } from "react";
import { t } from "../i18n";
import { BANDS } from "./levels";
import { length } from "./Song";

const STEPS = 120, HIGH = 40;

/** The song's own loudness as the edge of a length of thread: thin where it is soft, thick where it is loud. */
export function threadOf(levels: Uint8Array): string {
  const frames = Math.floor(levels.length / BANDS.length), each = frames / STEPS;
  const loud = Array.from({ length: STEPS }, (_, i) => {
    const from = Math.floor(i * each) * BANDS.length, to = Math.max(from + 1, Math.floor((i + 1) * each) * BANDS.length);
    let sum = 0;
    for (let j = from; j < to; j++) sum += levels[j] ?? 0;
    return sum / (to - from);
  });
  // Measured against itself, or a song that is loud all through would be a plain bar.
  const low = Math.min(...loud) * 0.8, most = Math.max(...loud) - low || 1;
  const half = loud.map((v) => 1 + ((v - low) / most) ** 1.3 * (HIGH / 2 - 1));
  const x = (i: number) => ((i + 0.5) * 3).toFixed(1), y = (v: number) => (HIGH / 2 + v).toFixed(1);
  const up = half.map((v, i) => `L${x(i)} ${y(-v)}`).join(""), down = half.map((v, i) => `L${x(i)} ${y(v)}`).reverse().join("");
  return `M0 ${HIGH / 2}${up}L${STEPS * 3} ${HIGH / 2}${down}Z`;
}
const FLAT = threadOf(new Uint8Array(STEPS * BANDS.length));

/** How far the song has come, on a thread as loud as it is; copper as far as it was heard. */
export function Along({ at, of, levels }: { at: () => number; of: number; levels: Uint8Array | undefined }) {
  const [now, setNow] = useState(at);
  const ask = useRef(at);
  ask.current = at;
  useEffect(() => {
    setNow(ask.current());
    const timer = setInterval(() => setNow(ask.current()), 500);
    return () => clearInterval(timer);
  }, [of]);
  const thread = useMemo(() => (levels ? threadOf(levels) : FLAT), [levels]);
  const drawn = <svg viewBox={`0 0 ${STEPS * 3} ${HIGH}`} preserveAspectRatio="none" aria-hidden="true"><path d={thread} /></svg>;
  return (
    <div className="mus-along" role="img" aria-label={t("music.position", { at: length(now), of: length(of) })}>
      <div className="along" style={{ "--played": Math.min(1, now / of) } as React.CSSProperties}>
        {drawn}
        <i><b>{drawn}</b></i>
      </div>
      <span className="mono soft">{length(now)}</span>
      <span className="mono soft">{length(of)}</span>
    </div>
  );
}
