import { Check, ChevronDown, CircleAlert, CircleDashed, Clock, Info, Phone, TriangleAlert, X } from "lucide-react";
import { createContext, use, useEffect, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { checklistKey, readTicks, writeTicks } from "../../../app/src/components/documents/checklist-state";
import { telHref } from "../../../app/src/components/documents/contact-phone";
import { remaining } from "../../../app/src/components/documents/countdown-time";
import { layoutSchedule } from "../../../app/src/components/documents/schedule-layout";
import { countSeating, tableFill } from "../../../app/src/components/documents/seating-count";
import type { Schemas } from "../api/client";
import type { LngLat } from "../api/proposed";
import { CityPicture } from "../circle/CityPicture";
import { ownStorage } from "../conversation/unsent";
import { inLanguage, t, tn } from "../i18n";
import { nowMs } from "../now";
import { Digits } from "../shell/Digits";
import type { components, Props } from "./catalog";
import { Chart } from "./chart";
import { Diagram } from "./mermaid";

type Part<N extends keyof typeof components> = { props: Props<N>; children?: ReactNode };

type Blob = Schemas["DocumentBlobRef"];
/** The document being read: its id, which ticks are kept for, and where each of its pictures is fetched. */
export const Reading = createContext<{ id: string | null; blobs: Blob[] }>({ id: null, blobs: [] });

type Tone = Props<"Callout">["tone"];
const TONES = { info: Info, success: Check, warning: TriangleAlert, danger: CircleAlert };
function ToneIcon({ tone }: { tone: Tone }) {
  if (tone === "neutral") return null;
  const Icon = TONES[tone];
  return <Icon className={`i ${tone}`} role="img" aria-label={t(`document.tone.${tone}`)} />;
}

const WEB = /^(https?:|mailto:)/i;
/** Prose. Its markup is never HTML, its pictures are left out, and its links open outside. */
export function Words({ text }: { text: string }) {
  return (
    <div className="words">
      <ReactMarkdown
        disallowedElements={["img"]} unwrapDisallowed urlTransform={(url) => (WEB.test(url) ? url : "")}
        components={{ a: ({ href, children }) => (href ? <Out href={href}>{children}</Out> : <span>{children}</span>) }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
const Out = ({ href, children }: { href: string; children: ReactNode }) => <a href={href} target="_blank" rel="noreferrer noopener nofollow">{children}</a>;

function Table({ props: { caption, columns, rows, align, footer } }: Part<"Table">) {
  const side = (i: number) => align?.[i];
  const cells = (row: string[]) => columns.map((_, i) => <td key={i} className={side(i)}>{row[i] ?? ""}</td>);
  return (
    <div className="wide" role="region" tabIndex={0} aria-label={caption ?? t("document.table")}>
      <table>
        {caption && <caption>{caption}</caption>}
        <thead><tr>{columns.map((c, i) => <th key={i} scope="col" className={side(i)}>{c}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{cells(r)}</tr>)}</tbody>
        {footer && <tfoot><tr>{cells(footer)}</tr></tfoot>}
      </table>
    </div>
  );
}

function Places({ props: { caption, places, route } }: Part<"Map">) {
  const spots = places.flatMap((p) => (p.lat === undefined || p.lng === undefined ? [] : [{ key: p.name, at: [p.lng, p.lat] as LngLat }]));
  const line = (route ?? []).map((p): LngLat => [p.lng, p.lat]);
  return (
    <figure className="fig">
      {spots.length > 0 && <CityPicture points={[...spots.map((s) => s.at), ...line]} marks={spots} tilt={spots.length === 1 && !line.length} margin={40} />}
      <figcaption>{caption}</figcaption>
      <p className="small soft">{places.map((p) => p.name).join(" · ")}</p>
    </figure>
  );
}

function Picture({ props: { media, alt, caption } }: Part<"Image">) {
  // A picture is named by its hash or the start of it; the read says which blob holds it.
  const held = use(Reading).blobs.find((b) => b.hash.startsWith(media));
  const [gone, setGone] = useState(false);
  return (
    <figure className="fig bare">
      {held && !gone
        ? <img src={`/v1/documents/blobs/${encodeURIComponent(held.key)}`} alt={alt} loading="lazy" onError={() => setGone(true)} />
        : <div className="nopic" role="img" aria-label={alt}>{t("document.noPicture")}</div>}
      {caption && <figcaption>{caption}</figcaption>}
    </figure>
  );
}

/** Ticks are the reader's own, kept in this browser under who they are and nowhere else. */
function Checklist({ props: { title, items } }: Part<"Checklist">) {
  const { id } = use(Reading);
  const key = useMemo(() => checklistKey(id, title, items.map((i) => i.text)), [id, title, items]);
  const [ticked, setTicked] = useState(() => new Set(readTicks(ownStorage, key, items.length)));
  useEffect(() => setTicked(new Set(readTicks(ownStorage, key, items.length))), [key, items.length]);
  const flip = (i: number) => {
    const next = new Set(ticked);
    if (!next.delete(i)) next.add(i);
    setTicked(next);
    writeTicks(ownStorage, key, [...next]);
  };
  return (
    <div className="plate">
      <p className="both done">
        <svg className="ring" viewBox="0 0 24 24" data-all={ticked.size === items.length || undefined} aria-hidden="true"><circle cx="12" cy="12" r="10" /><circle cx="12" cy="12" r="10" pathLength={1} style={{ strokeDashoffset: 1 - ticked.size / items.length }} /></svg>
        <b>{title ?? t("document.checklist")}</b>
        <span className="small soft" role="status">{t("document.ticked", { done: ticked.size, all: items.length })}</span>
      </p>
      <ul>
        {items.map((it, i) => (
          <li key={i}>
            <label className="tick">
              <input type="checkbox" checked={ticked.has(i)} onChange={() => flip(i)} />
              <span><span className="say-it">{it.text}</span>{it.note && <span className="small soft">{it.note}</span>}</span>
              {it.owner && <span className="tag">{it.owner}</span>}
            </label>
          </li>
        ))}
      </ul>
    </div>
  );
}

const number = inLanguage((l) => new Intl.NumberFormat(l));
function Progress({ props: { label, value, max, detail, tone } }: Part<"Progress">) {
  return (
    <div className="plate">
      <p className="both"><b>{label}</b><span>{t("document.of", { value: number().format(value), max: number().format(max) })}</span></p>
      <div className={`meter ${tone}`} role="progressbar" aria-label={label} aria-valuenow={Math.min(value, max)} aria-valuemin={0} aria-valuemax={max}>
        <i style={{ transform: `scaleX(${Math.min(1, value / max)})` }} />
      </div>
      {detail && <p className="small soft">{detail}</p>}
    </div>
  );
}

function Countdown({ props: { label, date, time, detail } }: Part<"Countdown">) {
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const beat = setInterval(() => setNow(nowMs()), 30_000);
    return () => clearInterval(beat);
  }, []);
  const left = remaining(date, time, now);
  const words = !left ? null
    : left.kind === "days" ? tn("document.days", left.days)
    : left.kind === "hours" ? t("document.hours", { hours: left.hours, minutes: left.minutes })
    : t(left.kind === "today" ? "document.today" : "document.passed");
  return (
    <div className="stat">
      <span className="small soft">{label}</span>
      <b>{words && <Digits text={words} />}</b>
      <span className="small soft">{[date, time, detail].filter(Boolean).join(" · ")}</span>
    </div>
  );
}

function Contact({ props: { items } }: Part<"Contact">) {
  return (
    <ul className="plate">
      {items.map((c, i) => {
        const call = c.phone && telHref(c.phone);
        return (
          <li key={i} className="both">
            <span><b>{c.name}</b><span className="small soft">{[c.role, c.note].filter(Boolean).join(" · ")}</span></span>
            {call ? <a className="b sm" href={call} aria-label={t("document.call", { name: c.name, phone: c.phone! })}><Phone className="i" aria-hidden="true" />{c.phone}</a> : c.phone}
          </li>
        );
      })}
    </ul>
  );
}

const SEAT = { confirmed: Check, pending: Clock, declined: X, none: CircleDashed };
function Seating({ props: { caption, capacity, tables } }: Part<"Seating">) {
  const all = countSeating(tables);
  return (
    <figure className="fig bare">
      <figcaption>{caption}. {t("document.seats", { guests: all.guests, tables: all.tables, confirmed: all.confirmed, pending: all.pending, declined: all.declined })}</figcaption>
      <div className="grid">
        {tables.map((table, i) => {
          const fill = tableFill(table, capacity);
          return (
            <div key={i} className="plate">
              <p className="both"><b>{table.name}</b><span className="small soft">{t("document.of", { value: fill.seated, max: fill.capacity })}</span></p>
              {fill.over > 0 && <p className="small danger">{tn("document.over", fill.over)}</p>}
              {table.label && <p className="small soft">{table.label}</p>}
              <ul>
                {table.seats.map((s, j) => {
                  const reply = s.status ?? "none";
                  const Icon = SEAT[reply];
                  return (
                    <li key={j} className="seat">
                      <Icon className={`i ${reply}`} role="img" aria-label={t(`document.seat.${reply}`)} />
                      <span>{s.name}<span className="small soft">{[s.role, s.note].filter(Boolean).join(" · ")}</span></span>
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })}
      </div>
    </figure>
  );
}

/** Everyone's time on one axis; where there is no room for an axis, each person's blocks in order. */
function Schedule({ props }: Part<"Schedule">) {
  const { lanes, ticks, span } = layoutSchedule(props);
  return (
    <figure className="fig bare">
      <figcaption>{props.caption}</figcaption>
      <div className="wide sched" role="region" tabIndex={0} aria-label={props.caption} style={{ "--span": `${Math.round(span * 2.2)}px` } as CSSProperties}>
        <div className="axis" aria-hidden="true">{ticks.map((k) => k.label && <span key={k.min} style={{ left: `${k.left}%` }}>{k.label}</span>)}</div>
        {lanes.map((lane, i) => (
          <div key={i} className="who" role="group" aria-label={lane.name} style={{ "--rows": lane.rows } as CSSProperties}>
            <b>{lane.name}</b>
            <div>
              {lane.blocks.map((b, j) => (
                <div key={j} className={`span ${b.tone}`} title={b.note} style={{ "--left": `${b.left}%`, "--width": `${b.width}%`, "--row": b.row } as CSSProperties}>
                  <span>{b.title}</span>
                  <span className="small soft">{b.from}–{b.to}</span>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </figure>
  );
}

/** Every component of the catalogue, in the portal's own look. */
export const parts = {
  Page: ({ props, children }: Part<"Page">) => (
    <article className="doc">
      <h1>{props.title}</h1>
      {props.subtitle && <p className="sub">{props.subtitle}</p>}
      {children}
    </article>
  ),
  Section: ({ props, children }: Part<"Section">) => (
    <section>{props.title && <h2>{props.number && <span className="soft">{props.number}. </span>}{props.title}</h2>}{children}</section>
  ),
  Card: ({ props, children }: Part<"Card">) => (
    <div className="plate">{props.title && <b>{props.title}</b>}{props.description && <p className="small soft">{props.description}</p>}{children}</div>
  ),
  Grid: ({ props, children }: Part<"Grid">) => <div className="grid" style={{ "--cols": props.columns } as CSSProperties}>{children}</div>,
  Markdown: ({ props }: Part<"Markdown">) => <Words text={props.text} />,
  Table,
  Badge: ({ props }: Part<"Badge">) => <span className="tag"><ToneIcon tone={props.tone} />{props.text}</span>,
  KeyValue: ({ props }: Part<"KeyValue">) => <dl>{props.items.map((it, i) => <div key={i}><dt>{it.key}</dt><dd>{it.value}</dd></div>)}</dl>,
  Stat: ({ props }: Part<"Stat">) => (
    <div className="stat"><span className="small soft">{props.label}</span><b><Digits text={props.value} /></b>{props.detail && <span className="small soft"><ToneIcon tone={props.tone} />{props.detail}</span>}</div>
  ),
  Accordion: ({ props }: Part<"Accordion">) => (
    <div className="plate">
      {props.items.map((it, i) => <details key={i}><summary>{it.title}<ChevronDown className="i" aria-hidden="true" /></summary><Words text={it.text} /></details>)}
    </div>
  ),
  Code: ({ props }: Part<"Code">) => <pre tabIndex={0} aria-label={props.language ?? t("document.code")}><code>{props.text}</code></pre>,
  Chart: ({ props }: Part<"Chart">) => <Chart {...props} />,
  Mermaid: ({ props }: Part<"Mermaid">) => <Diagram {...props} />,
  Map: Places,
  Image: Picture,
  Callout: ({ props }: Part<"Callout">) => (
    <div className={`callout ${props.tone}`} role="note"><b><ToneIcon tone={props.tone} />{props.title}</b>{props.text && <p>{props.text}</p>}</div>
  ),
  Timeline: ({ props }: Part<"Timeline">) => (
    <ol className="line">
      {props.items.map((it, i) => (
        <li key={i} style={{ "--k": "14px" } as CSSProperties}>
          <div className="ev"><div>
            <b>{it.label}</b>
            <div>{it.tone && <ToneIcon tone={it.tone} />}{it.title}</div>
            {it.text && <Words text={it.text} />}
            {it.people && <p className="chips">{it.people.map((p) => <span key={p} className="tag">{p}</span>)}</p>}
          </div></div>
        </li>
      ))}
    </ol>
  ),
  Sources: ({ props }: Part<"Sources">) => (
    <ul className="list">
      {props.items.map((s, i) => (
        <li key={i}><Out href={s.url}>{s.title}</Out><span className="small soft">{[null, s.asOf && t("document.readOn", { date: s.asOf }), s.note].filter((x) => x !== undefined && x !== "").join(" · ")}</span></li>
      ))}
    </ul>
  ),
  Checklist,
  Progress,
  Countdown,
  Contact,
  Seating,
  Schedule,
};
