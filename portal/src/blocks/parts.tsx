import { ChevronDown } from "lucide-react";
import { Children, use, useEffect, useId, useState, type CSSProperties, type ReactNode } from "react";
import { remaining } from "./countdown-time";
import { inLanguage, parts as together, t, tn } from "../i18n";
import { nowMs } from "../now";
import { Digits } from "../shell/Digits";
import { calendar, writtenDay } from "../time";
import { zone } from "../zone";
import type { Props } from "./blocks";
import { Inside, Level, Marked, Photo, Preview, Words } from "./shared";

type Held<N extends "Page" | "Section" | "Grid"> = { props: Props<N>; children?: ReactNode };

export function Page({ props: { title, subtitle, cover }, children }: Held<"Page">) {
  const preview = use(Preview);
  return (
    <article className="doc">
      <header className={cover ? "bk-head covered" : "bk-head"}>
        {cover && <Photo of={cover} near />}
        {preview ? <div className="bk-title" dir="auto">{title}</div> : <h1 dir="auto">{title}</h1>}
        {subtitle && <p dir="auto">{subtitle}</p>}
      </header>
      {children}
    </article>
  );
}

export function Section({ props: { title, number, text }, children }: Held<"Section">) {
  const level = use(Level), preview = use(Preview);
  const Heading = preview ? "div" : (`h${Math.min(level, 6)}` as "h2");
  return (
    <section className="bk-section">
      {(title || number) && <Heading className={preview ? "bk-heading" : undefined} data-level={preview ? Math.min(level, 6) : undefined} tabIndex={preview ? undefined : -1} dir="auto">{number && <span className="soft">{number}. </span>}{title}</Heading>}
      {text && <p className="soft" dir="auto">{text}</p>}
      <Level value={level + 1}>{children}</Level>
    </section>
  );
}

/** Gives each block inside it a panel, unless it stands on one itself. */
export function Grid({ props: { columns }, children }: Held<"Grid">) {
  const inside = use(Inside);
  return (
    <div className="bk-grid" style={{ "--cols": columns } as CSSProperties}>
      <Inside value={true}>{Children.map(children, (child) => <div className={inside ? "bk-cell" : "bk-panel"}>{child}</div>)}</Inside>
    </div>
  );
}

export const Text = ({ props }: { props: Props<"Text"> }) => <Words text={props.text} />;

export function Facts({ props: { items } }: { props: Props<"Facts"> }) {
  if (items.every((it) => !it.label)) return <ul className="bk-tags">{items.map((it, i) => <li key={i} className="tag" dir="auto"><Marked mark={it.mark} />{it.value}</li>)}</ul>;
  return <dl className="bk-facts">{items.map((it, i) => <div key={i} dir="auto"><dt>{it.label}</dt><dd><Marked mark={it.mark} />{it.value}</dd></div>)}</dl>;
}

const digits = inLanguage((l) => new Intl.NumberFormat(l, { maximumFractionDigits: 20 }));
/** A number as it was written, without the last digits that adding up leaves behind, as in 0.30000000000000004. */
export const number = (v: number) => digits().format(Number.isInteger(v) ? v : Number(v.toPrecision(15)));

/** A value this short, an amount or a time, stays on one line. */
const WHOLE = 12;

export function Figure({ props }: { props: Props<"Figure"> }) {
  const { label, detail, mark } = props;
  const value = "target" in props ? t("block.of", { value: number(props.value), max: number(props.target) }) : "date" in props ? "" : props.value;
  return (
    <div className="bk-figure" dir="auto">
      <span className="soft">{!detail && <Marked mark={mark} />}{label}</span>
      {"date" in props ? <Until {...props} /> : <b dir="auto" data-whole={value.length <= WHOLE || undefined}><Digits text={value} /></b>}
      {"target" in props && (
        <div className="bk-meter" data-mark={mark} role="progressbar" aria-label={label} aria-valuenow={Math.min(props.value, props.target)} aria-valuemin={0} aria-valuemax={props.target}>
          <i style={{ transform: `scaleX(${Math.min(1, props.value / props.target)})` }} />
        </div>
      )}
      {detail && <span className="soft"><Marked mark={mark} />{detail}</span>}
    </div>
  );
}

/** The time left, counted on this device to the event's own day on the installation's clock. */
function Until({ date, time }: { date: string; time?: string | undefined }) {
  const [now, setNow] = useState(nowMs);
  zone.use();
  useEffect(() => {
    const beat = setInterval(() => setNow(nowMs()), 30_000);
    return () => clearInterval(beat);
  }, []);
  const left = remaining(date, time, now, calendar);
  const words = !left ? null
    : left.kind === "days" ? tn("block.days", left.days)
    : left.kind === "hours" ? t("block.hours", { hours: left.hours, minutes: left.minutes })
    : t(left.kind === "today" ? "block.today" : "block.passed");
  return <>{words && <b data-whole><Digits text={words} /></b>}<time className="soft" dateTime={time ? `${date}T${time}` : date}>{together([writtenDay(date, true), time])}</time></>;
}

export const Note = ({ props: { title, text, mark } }: { props: Props<"Note"> }) => (
  <div className="bk-note" data-mark={mark} role="note" dir="auto"><Marked mark={mark} /><div><b>{title}</b>{text && <p>{text}</p>}</div></div>
);

export const More = ({ props: { items } }: { props: Props<"More"> }) => (
  <div className="bk-more">
    {items.map((it, i) => <details key={i} dir="auto"><summary>{it.title}<ChevronDown className="i" aria-hidden="true" /></summary><Words text={it.text} /></details>)}
  </div>
);

/** Above this many characters a cell is a sentence and wraps; a shorter one, a name or a date, stays whole. */
const LONG = 12;

/** As wide as its widest row, so that a cell past the last heading is there too. It scrolls by itself. */
export function Table({ props: { caption, columns, rows, align, footer } }: { props: Props<"Table"> }) {
  const named = useId();
  const wide = Math.max(columns.length, footer?.length ?? 0, ...rows.map((r) => r.length));
  const cells = (row: string[], Cell: "td" | "th" = "td") => Array.from({ length: wide }, (_, i) => {
    const long = (row[i]?.length ?? 0) > LONG && "long";
    return <Cell key={i} scope={Cell === "th" ? "col" : undefined} className={[align?.[i], long].filter(Boolean).join(" ") || undefined}>{row[i]}</Cell>;
  });
  const table = (
    <div className="bk-table" role="region" tabIndex={0} aria-label={caption ?? t("block.table")}>
      <table dir="auto" aria-labelledby={caption ? named : undefined}>
        {columns.some(Boolean) && <thead><tr>{cells(columns, "th")}</tr></thead>}
        <tbody>{rows.map((r, i) => <tr key={i}>{cells(r)}</tr>)}</tbody>
        {footer && <tfoot><tr>{cells(footer)}</tr></tfoot>}
      </table>
    </div>
  );
  // The caption stands outside what scrolls, so that it is read whole on a narrow screen.
  return caption ? <div className="bk-captioned"><p id={named} dir="auto">{caption}</p>{table}</div> : table;
}
