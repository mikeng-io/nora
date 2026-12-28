import { useEffect, useRef, useState } from "react";
import { t } from "../i18n";
import { reduced } from "../thread/pace";
import type { Doing, Step } from "./progress";

const [WIDE, HIGH, STRANDS] = [232, 40, 6];

/** Where a strand is at one point of its way: it runs as she reads, swells where she is looking, loops as she writes, and opens out as she says it in a room. */
function lie(step: Step, u: number, i: number, s: number): [number, number] {
  const held = Math.sin(Math.PI * u) ** 0.7, turn = (i / STRANDS) * 6.283;
  const x = 6 + u * (WIDE - 12), mid = HIGH / 2;
  if (step === "reading") return [x, mid + held * 11 * Math.sin(u * 13 - s * 7 + turn * 0.5) * Math.cos(turn + s * 1.3)];
  if (step === "looking") {
    const near = Math.exp(-(((u - 0.5 - 0.4 * Math.sin(s * 1.7)) / 0.13) ** 2));
    return [x, mid + 17 * near * Math.sin(turn + s * 2.4) + held * 1.6 * Math.sin(u * 20 - s * 5 + i)];
  }
  if (step === "taken" || step === "noModel") return [x, mid + held * 7 * Math.sin(u * 7 - s * 2.6 + turn)];
  if (step === "working") return [x, mid + held * 12 * Math.sin(u * 9 - s * 4.4 + turn) * Math.cos(turn * 0.5 + s * 0.9)];
  if (step === "drafting") return [x, mid + 16 * u ** 1.4 * ((i / (STRANDS - 1)) * 2 - 1) * (0.8 + 0.2 * Math.sin(u * 14 - s * 6))];
  const loop = u * 6.283 * 8;
  return [x + 9 * Math.sin(loop), mid + held * (6 + 7 * Math.abs(Math.sin(u * 9.1))) * Math.cos(loop)];
}

/** How long a step stands at the least, so that it can be read. */
const LEAST = 700;
/** Of the steps that come and go sooner, only the last is shown. A word is never held over to another message. */
function useSteady({ step, of }: Doing): Step {
  const now = () => ({ step, of, at: performance.now() });
  const [shown, show] = useState(now);
  if (shown.of !== of) show(now);
  useEffect(() => {
    if (step === shown.step) return;
    const timer = setTimeout(() => show(now), Math.max(0, shown.at + LEAST - performance.now()));
    return () => clearTimeout(timer);
  }, [step, of, shown]); // eslint-disable-line react-hooks/exhaustive-deps
  return shown.step;
}

/** The words of a step with where each begins: a line ends between two of them, and never inside one. A sign of Chinese is one by itself. */
function inWords(text: string): [word: string, from: number][] {
  let from = 0;
  return (text.match(/\p{Script=Han}|[^\s\p{Script=Han}]+|\s+/gu) ?? []).map((word) => { const at = from; from += [...word].length; return [word, at]; });
}

/** What she is doing about what was said, before her words are there: her thread at work, and the step in words. */
export function Working(told: Doing) {
  const step = useSteady(told);
  const canvas = useRef<HTMLCanvasElement>(null);
  const doing = useRef(step);
  const show = useRef(() => {});
  doing.current = step;
  useEffect(() => {
    const el = canvas.current!, pen = el.getContext("2d");
    if (!pen) return;
    const ratio = Math.min(devicePixelRatio, 2);
    el.width = WIDE * ratio;
    el.height = HIGH * ratio;
    let frame = 0, from = doing.current, since = -1e9;
    let now = from;
    const draw = (ms: number) => {
      const s = ms / 1000;
      if (doing.current !== now) { from = now; now = doing.current; since = ms; }
      const over = reduced() ? 1 : Math.min(1, (ms - since) / 420), ease = over * over * (3 - 2 * over);
      const writes = now === "writing";
      // Her pen goes along the line and begins another.
      const pens = writes ? (reduced() ? 1 : ((ms - since) / 1500) % 1.25) : 1;
      pen.setTransform(ratio, 0, 0, ratio, 0, 0);
      pen.clearRect(0, 0, WIDE, HIGH);
      pen.strokeStyle = pen.fillStyle = getComputedStyle(el).color;
      pen.lineCap = pen.lineJoin = "round";
      const at = (u: number, i: number): [number, number] => {
        const b = lie(now, u, i, s);
        if (ease === 1) return b;
        const a = lie(from, u, i, s);
        return [a[0] + (b[0] - a[0]) * ease, a[1] + (b[1] - a[1]) * ease];
      };
      const strands = writes && ease === 1 ? 1 : STRANDS;
      for (let i = 0; i < strands; i++) {
        pen.beginPath();
        const end = writes ? Math.min(1, pens) : 1;
        for (let j = 0; j <= 150; j++) pen.lineTo(...at((j / 150) * end, i));
        pen.globalAlpha = strands === 1 ? 1 : 0.35 + 0.5 * (0.5 + 0.5 * Math.cos((i / STRANDS) * 6.283 + s * 2));
        pen.lineWidth = strands === 1 ? 2 : 1.2;
        pen.stroke();
      }
      const head = writes ? Math.min(1, pens) : now === "reading" ? (s * 0.55) % 1 : now === "drafting" ? (s * 0.7) % 1 : 0.5 + 0.4 * Math.sin(s * 1.7);
      const [x, y] = at(head, 0);
      pen.globalAlpha = 1;
      pen.beginPath();
      pen.arc(x, writes ? y : HIGH / 2, writes ? 3.4 : 3, 0, 6.3);
      pen.fill();
      frame = reduced() || document.hidden ? 0 : requestAnimationFrame(draw);
    };
    const go = () => { if (!document.hidden) frame ||= requestAnimationFrame(draw); };
    show.current = go;
    document.addEventListener("visibilitychange", go);
    return () => { cancelAnimationFrame(frame); document.removeEventListener("visibilitychange", go); };
  }, []);
  useEffect(() => show.current(), [step]);
  const words = t(`talk.step.${step}`), general = step === "taken" || step === "noModel" ? step : "working";
  return (
    <div className="m hers working swap">
      <div className="bub">
        {/* That she is on it is read out; each step is there for whoever comes upon it. */}
        <span className="sr" role="status">{t(`talk.step.${general}`)}</span>
        {step !== general && <span className="sr">{words}</span>}
        <canvas ref={canvas} aria-hidden="true" />
        <span key={step} className="stepword" aria-hidden="true">{step === "noModel" ? words : inWords(words).map(([word, from]) => (word.trim() ? <span key={from}>{[...word].map((c, i) => <span key={i} style={{ "--n": from + i } as React.CSSProperties}>{c}</span>)}</span> : word))}</span>
      </div>
    </div>
  );
}
