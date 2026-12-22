import { useState, type CSSProperties, type PointerEvent } from "react";
import { inLanguage, t } from "../i18n";
import type { Props } from "./catalog";
import { curve } from "./curve";

type Data = Props<"Chart">["data"];
const number = inLanguage((l) => new Intl.NumberFormat(l, { maximumFractionDigits: 1 }));
const percent = inLanguage((l) => new Intl.NumberFormat(l, { style: "percent", maximumFractionDigits: 0 }));

/** One measure on one axis, in one colour; the numbers themselves are always there as a table. */
export function Chart({ kind, title, unit, caption, data }: Props<"Chart">) {
  // A currency leads its number; any other unit follows it.
  const say = (v: number) => (!unit ? number().format(v) : /\p{Sc}$/u.test(unit) ? `${unit}${number().format(v)}` : `${number().format(v)} ${unit}`);
  return (
    <figure className="fig">
      {title && <b>{title}</b>}
      {kind === "line" ? <Line data={data} say={say} caption={caption} /> : <Bars data={data} say={say} share={kind === "donut"} />}
      <figcaption>{caption}</figcaption>
      {kind === "line" && (
        <details>
          <summary>{t("document.numbers")}</summary>
          <table><tbody>{data.map((d, i) => <tr key={i}><th scope="row">{d.label}</th><td className="right">{say(d.value)}</td></tr>)}</tbody></table>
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
    <ul className="bars">
      {data.map((d, i) => (
        <li key={i} style={{ "--from": `${((Math.min(0, d.value) - low) / span) * 100}%`, "--long": `${(Math.abs(d.value) / span) * 100}%` } as CSSProperties}>
          <span>{d.label}</span>
          <span className="right">{say(d.value)}{share && <span className="soft"> · {percent().format(Math.max(0, d.value) / total)}</span>}</span>
          <i aria-hidden="true" />
        </li>
      ))}
    </ul>
  );
}

const [W, H, TOP] = [600, 160, 12];

function Line({ data, say, caption }: { data: Data; say: (v: number) => string; caption: string }) {
  const [on, setOn] = useState<number | null>(null);
  const values = data.map((d) => d.value);
  const [low, high] = [Math.min(...values), Math.max(...values)];
  const x = (i: number) => (i / (data.length - 1)) * W;
  const y = (v: number) => TOP + (1 - (v - low) / (high - low || 1)) * (H - 2 * TOP);
  const shown = on ?? data.length - 1;
  const point = data[shown]!;
  const find = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setOn(Math.max(0, Math.min(data.length - 1, Math.round(((e.clientX - box.left) / box.width) * (data.length - 1)))));
  };
  const line = curve(data.map((d, i) => [x(i), y(d.value)]));
  const left = `${(x(shown) / W) * 100}%`;
  return (
    <div className="plot" onPointerMove={find} onPointerDown={find} onPointerLeave={() => setOn(null)}>
      <p><b>{say(point.value)}</b> <span className="soft">{point.label}</span></p>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={caption}>
        <line x1="0" x2={W} y1={y(low)} y2={y(low)} />
        <line x1="0" x2={W} y1={y(high)} y2={y(high)} />
        <path className="under" d={`${line} L${W} ${H} L0 ${H} Z`} />
        <path className="along" d={line} pathLength={1} />
      </svg>
      {on !== null && <s aria-hidden="true" style={{ left }} />}
      <i aria-hidden="true" style={{ left, top: `calc(100% - 24px - ${H - y(point.value)}px)` }} />
      <div className="ends"><span>{data[0]!.label}</span><span>{data.at(-1)!.label}</span></div>
    </div>
  );
}
