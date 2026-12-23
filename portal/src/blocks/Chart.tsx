import { useState, type CSSProperties, type PointerEvent } from "react";
import { inLanguage, t } from "../i18n";
import type { Props } from "./blocks";
import { curve } from "./curve";
import { number } from "./parts";
import { Near } from "./shared";

type Data = Props<"Chart">["data"];
const percent = inLanguage((l) => new Intl.NumberFormat(l, { style: "percent", maximumFractionDigits: 0 }));

/** One measure on one axis, in one colour; the numbers themselves are always there in words. */
export function Chart({ props: { kind, title, unit, caption, data } }: { props: Props<"Chart"> }) {
  // A currency leads its number, and a loss leads the currency; any other unit follows.
  const say = (v: number) => (!unit ? number(v) : /\p{Sc}$/u.test(unit) ? `${v < 0 ? "\u2212" : ""}${unit}${number(Math.abs(v))}` : `${number(v)} ${unit}`);
  return (
    <figure className="bk-chart">
      {title && <b dir="auto">{title}</b>}
      <figcaption dir="auto">{caption}</figcaption>
      {kind === "line" ? <Near high={220}><Line data={data} say={say} caption={caption} /></Near> : <Bars data={data} say={say} share={kind === "donut"} />}
      {kind === "line" && (
        <details>
          <summary>{t("block.numbers")}</summary>
          <table><tbody>{data.map((d, i) => <tr key={i} dir="auto"><th scope="row">{d.label}</th><td className="right">{say(d.value)}</td></tr>)}</tbody></table>
        </details>
      )}
    </figure>
  );
}

/** Lengths from a shared zero. A share of a whole is read the same way, with its percentage. */
function Bars({ data, say, share }: { data: Data; say: (v: number) => string; share: boolean }) {
  const total = data.reduce((sum, d) => sum + Math.max(0, d.value), 0) || 1;
  const low = Math.min(0, ...data.map((d) => d.value));
  const span = Math.max(0, ...data.map((d) => d.value)) - low || 1;
  return (
    <ul className="bk-bars">
      {data.map((d, i) => (
        <li key={i} style={{ "--from": `${((Math.min(0, d.value) - low) / span) * 100}%`, "--long": `${(Math.abs(d.value) / span) * 100}%` } as CSSProperties}>
          <span dir="auto">{d.label}</span>
          <span className="right" dir="auto">{say(d.value)}{share && <span className="soft"> · {percent().format(Math.max(0, d.value) / total)}</span>}</span>
          <i aria-hidden="true" />
        </li>
      ))}
    </ul>
  );
}

/** The lines a chart is read against: a few round numbers that hold every value, from zero where zero is not far. */
function scale(values: number[]): number[] {
  const most = Math.max(...values), least = Math.min(...values), low = least > 0 && least < most / 2 ? 0 : least;
  const rough = (most - low || Math.abs(most) || 1) / 3, ten = 10 ** Math.floor(Math.log10(rough));
  const step = ten * [1, 2, 2.5, 5, 10].find((n) => n * ten >= rough)!;
  const from = Math.floor(low / step), to = Math.max(from + 1, Math.ceil(most / step));
  // Rounded to the step, never to a fixed count of digits, in which large numbers close together are one.
  const places = Math.max(0, 1 - Math.floor(Math.log10(step)));
  return [...new Set(Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toFixed(Math.min(places, 100)))))];
}

const [W, H] = [600, 170];

function Line({ data, say, caption }: { data: Data; say: (v: number) => string; caption: string }) {
  const [on, setOn] = useState<number | null>(null);
  const values = data.map((d) => d.value);
  const lines = scale(values);
  const [low, high] = [lines[0]!, lines.at(-1)!];
  const x = (i: number) => (i / (data.length - 1)) * W;
  const y = (v: number) => (1 - (v - low) / (high - low || 1)) * H;
  // At rest it points at the highest.
  const shown = on ?? values.indexOf(Math.max(...values));
  const point = data[shown]!;
  const find = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setOn(Math.max(0, Math.min(data.length - 1, Math.round(((e.clientX - box.left) / box.width) * (data.length - 1)))));
  };
  const line = curve(data.map((d, i) => [x(i), y(d.value)]));
  const part = (v: number, of: number) => `${(v / of) * 100}%`;
  const middle = Math.round((data.length - 1) / 2);
  return (
    <div className="bk-plot">
      <p><b dir="auto">{say(point.value)}</b> <span className="soft" dir="auto">{point.label}</span></p>
      <div className="ys" aria-hidden="true">{lines.map((v) => <span key={v} style={{ top: part(y(v), H) }}>{number(v)}</span>)}</div>
      <div className="field" onPointerMove={find} onPointerDown={find} onPointerLeave={() => setOn(null)}>
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={caption}>
          {lines.map((v) => <line key={v} x1="0" x2={W} y1={y(v)} y2={y(v)} />)}
          <path className="under" d={`${line} L${W} ${H} L0 ${H} Z`} />
          <path className="along" d={line} />
        </svg>
        {on !== null && <s aria-hidden="true" style={{ left: part(x(shown), W) }} />}
        <i aria-hidden="true" style={{ left: part(x(shown), W), top: part(y(point.value), H) }} />
      </div>
      <div className="xs" aria-hidden="true">{[...new Set([0, ...(data.length > 4 ? [middle] : []), data.length - 1])].map((i) => <span key={i} dir="auto">{data[i]!.label}</span>)}</div>
    </div>
  );
}
