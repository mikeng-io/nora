import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { t, tn } from "../i18n";
import { still } from "./pace";

export type Minutes = [from: number, to: number];
/** What is already on that day: when it begins, when it ends if that is known, and what it is. */
export type Busy = { from: number; to: number | null; name: string };

const STEP = 15, LEAST = 30, LAST = 24 * 60;
export const hours = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

/** One knot, or the whole length, moved by some minutes and kept on the day. */
export function moved([from, to]: Minutes, part: "from" | "to" | "both", by: number, first: number): Minutes {
  const step = Math.round(by / STEP) * STEP;
  if (part === "from") return [Math.min(to - LEAST, Math.max(first, from + step)), to];
  if (part === "to") return [from, Math.max(from + LEAST, Math.min(LAST, to + step))];
  const kept = Math.max(first - from, Math.min(LAST - to, step));
  return [from + kept, to + kept];
}

/** How long it is, in words. */
const lengthOf = (m: number) => (m % 60 ? t("length.hoursMinutes", { hours: Math.floor(m / 60), minutes: m % 60 }) : tn("length.hours", m / 60));

/** From when until when: a length of thread between two knots, pulled along the day. */
export function Length({ value, onChange, first, busy, label }: { value: Minutes; onChange: (v: Minutes) => void; first: number; busy: Busy[]; label: string }) {
  const [from, to] = value;
  const bar = useRef<HTMLDivElement>(null);
  const string = useRef<SVGPathElement>(null);
  const [held, setHeld] = useState<"from" | "to" | "both" | null>(null);
  const grip = useRef<{ x: number; was: Minutes } | null>(null);
  const slack = useRef({ at: 0, speed: 0, frame: 0 });
  const place = (m: number) => ((m - first) / (LAST - first)) * 100;

  /** The thread gives when it is pulled, and settles. */
  const pluck = (by: number) => {
    const s = slack.current;
    if (still()) return;
    s.speed += Math.max(-260, Math.min(260, by * 26));
    if (s.frame) return;
    let last = performance.now();
    const beat = (now: number) => {
      const dt = Math.min(now - last, 32) / 1000;
      last = now;
      s.speed += (-520 * s.at - 9 * s.speed) * dt;
      s.at += s.speed * dt;
      string.current?.setAttribute("d", `M0 20 Q50 ${20 + Math.max(-26, Math.min(26, s.at * 2))} 100 20`);
      s.frame = Math.abs(s.at) + Math.abs(s.speed) * 0.05 > 0.08 ? requestAnimationFrame(beat) : 0;
      if (!s.frame) { s.at = s.speed = 0; string.current?.setAttribute("d", "M0 20 Q50 20 100 20"); }
    };
    s.frame = requestAnimationFrame(beat);
  };
  useEffect(() => () => cancelAnimationFrame(slack.current.frame), []);

  const set = (next: Minutes) => {
    if (next[0] === from && next[1] === to) return;
    pluck(next[0] - from + next[1] - to > 0 ? 1 : -1);
    onChange(next);
  };
  const down = (part: "from" | "to" | "both") => (e: PointerEvent<HTMLElement>) => {
    if (e.button) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    grip.current = { x: e.clientX, was: value };
    setHeld(part);
  };
  const move = (e: PointerEvent) => {
    if (!grip.current || !held) return;
    const wide = bar.current!.getBoundingClientRect().width;
    set(moved(grip.current.was, held, ((e.clientX - grip.current.x) / wide) * (LAST - first), first));
  };
  const up = () => { grip.current = null; setHeld(null); };
  const keys = (part: "from" | "to" | "both") => (e: KeyboardEvent) => {
    const by = { ArrowRight: STEP, ArrowUp: STEP, ArrowLeft: -STEP, ArrowDown: -STEP, PageUp: 60, PageDown: -60 }[e.key];
    if (!by) return;
    e.preventDefault();
    set(moved(value, e.shiftKey ? "both" : part, by, first));
  };
  const knot = (part: "from" | "to", at: number) => (
    <button
      type="button" className="pull" role="slider" style={{ left: `${place(at)}%` }} data-held={held === part || held === "both" || undefined}
      aria-label={t(`length.${part}`)} aria-valuemin={part === "from" ? first : from + LEAST} aria-valuemax={part === "from" ? to - LEAST : LAST} aria-valuenow={at} aria-valuetext={hours(at)}
      onPointerDown={down(part)} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onKeyDown={keys(part)}
    ><i /></button>
  );
  const ticks = Array.from({ length: (LAST - first) / 60 + 1 }, (_, i) => first + i * 60);
  return (
    <div className="length" role="group" aria-label={label} data-held={held ?? undefined}>
      <p><span className="mono">{hours(from)}</span><i aria-hidden="true" /><span className="mono">{hours(to)}</span><span className="soft small">{lengthOf(to - from)}</span></p>
      <div className="dayrule" ref={bar}>
        {ticks.map((m) => <u key={m} className={m % 360 ? undefined : "six"} data-in={m >= from && m <= to || undefined} style={{ left: `${place(m)}%` }}>{m % 360 ? null : <span>{hours(m).slice(0, 2)}</span>}</u>)}
        {busy.map((b) => (
          <em key={b.name + b.from} title={`${hours(b.from)} ${b.name}`} data-met={b.from < to && (b.to ?? b.from + 1) > from || undefined} style={{ left: `${place(Math.max(first, b.from))}%`, width: b.to ? `${place(b.to) - place(b.from)}%` : undefined }} />
        ))}
        <span
          className="strand" style={{ left: `${place(from)}%`, right: `${100 - place(to)}%` }}
          onPointerDown={down("both")} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
        >
          <svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true"><path ref={string} d="M0 20 Q50 20 100 20" /></svg>
        </span>
        {knot("from", from)}
        {knot("to", to)}
      </div>
    </div>
  );
}
