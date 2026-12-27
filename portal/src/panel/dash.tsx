// What the cards of the panel are made of: the frame of one, the figure, the chart with its table, and the shares of a whole.
import { Link } from "@tanstack/react-router";
import { ArrowDown, ArrowRight, ArrowUp } from "lucide-react";
import { lazy, Suspense, useId, type ComponentProps, type ReactNode } from "react";
import { Badge } from "@portal/ui/badge";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@portal/ui/card";
import { Progress } from "@portal/ui/progress";
import { Skeleton } from "@portal/ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@portal/ui/tooltip";
import { t } from "../i18n";
import { Held } from "../threads/ReadNotice";
import type { Bars as DrawnBars, Ring as DrawnRing, Row, Series } from "./charts";
import type { PageName } from "./names";
import { addressOf } from "./pages";
import { counted, part } from "./parts";
import { p } from "./words";

const charts = () => import("./charts");
const LateBars = lazy(async () => ({ default: (await charts()).Bars })), LateSpark = lazy(async () => ({ default: (await charts()).Spark })), LateRing = lazy(async () => ({ default: (await charts()).Ring }));

/** One card. Its name leads to the page that has all of it, where there is one. */
export function Box({ title, page, note, size, beside, children }: { title: string; page?: PageName; note?: ReactNode; /** How much of the width it takes, of twelve. */ size: 3 | 4 | 8 | 12; beside?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <Card role="region" aria-labelledby={id} data-size-of={size}>
      <CardHeader>
        <CardTitle><h2 id={id}>{page ? <Link to={addressOf(page) as never} className="cp-to">{title}<ArrowRight className="i" aria-hidden="true" /></Link> : title}</h2></CardTitle>
        {note && <CardDescription>{note}</CardDescription>}
        {beside && <CardAction>{beside}</CardAction>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

/** What a read holds, or for this part alone why it can't be shown, and until then its shape. `high`: about how high it will be, in px. */
export function Shown<T>({ high, ...rest }: { high: number } & ComponentProps<typeof Held<T>>) {
  const { read, what } = rest;
  return !read.data && !read.error ? <><span className="sr">{t("read.coming", { what })}</span><Skeleton aria-hidden="true" style={{ height: high }} /></> : <Held {...rest} />;
}

/** How much more or less it is than before, as an arrow and in words, for a colour would say that one of them is good. */
export type Change = { now: number; before: number; says: string; slower?: boolean };
function Changed({ of: { now, before, says, slower }, count }: { of: Change; count: number }) {
  const by = now / before - 1, same = Math.abs(by) < 0.005, Arrow = by > 0 ? ArrowUp : ArrowDown;
  return (
    <p className="cp-change small soft">
      <Tooltip>
        <TooltipTrigger className="cp-tip"><Badge variant="secondary">{!same && <Arrow aria-hidden="true" />}{same ? p("dash.same") : p(slower ? (by > 0 ? "dash.longer" : "dash.shorter") : by > 0 ? "dash.more" : "dash.less", { share: part(Math.abs(by), 1) })}</Badge><span className="sr">{` ${says}`}</span></TooltipTrigger>
        <TooltipContent>{says}</TooltipContent>
      </Tooltip>
      {!same && p("dash.since", { count })}
    </p>
  );
}

/** One figure with its change and how it went. `change` is null where there is nothing before to compare it with. */
export function Figure({ value, missing, change, count, line }: { value: ReactNode; /** What is not in it. */ missing?: ReactNode; change: Change | null; count: number; line: (number | null)[] }) {
  return (
    <>
      <p className="cp-figure">{value}</p>
      {missing && <p className="small soft">{missing}</p>}
      {change ? <Changed of={change} count={count} /> : <p className="cp-change small soft">{p("dash.noBefore")}</p>}
      <div className="cp-spark" aria-hidden="true"><Suspense>{line.some((v) => v) && <LateSpark values={line} />}</Suspense></div>
    </>
  );
}

/** The numbers of a chart, which it is read as by whoever does not see it. `open`: anybody can have them shown. */
function Numbers({ label, first, rows, series, say, open }: { label: string; first: string; rows: Row[]; series: Series[]; say: (n: number) => string; open: boolean }) {
  const table = (
    <table aria-label={label}>
      <thead><tr><th scope="col">{first}</th>{series.map((s) => <th scope="col" key={s.id}>{s.name}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i}><th scope="row">{r.long ?? r.label}</th>{series.map((s) => { const n = r[s.id]; return <td key={s.id}>{typeof n === "number" ? say(n) : p("use.unknown")}</td>; })}</tr>)}</tbody>
    </table>
  );
  return open ? <details className="cp-numbers"><summary>{p("dash.numbers")}</summary><div>{table}</div></details> : <div className="sr">{table}</div>;
}
export const Key = ({ of }: { of: Series[] }) => <ul className="cp-key" aria-hidden="true">{of.map((s) => <li key={s.id}><i data-hatched={s.hatched || undefined} style={{ background: s.colour }} />{s.name}</li>)}</ul>;

/** Bars with what each colour means, and the same as a table. */
export function Bars({ label, first, high, open = false, rows, series, say, exact = say, ...more }: { label: string; /** What the rows are. */ first: string; high: number; open?: boolean; /** The number itself, where the axis has it short. */ exact?: (n: number) => string } & ComponentProps<typeof DrawnBars>) {
  return (
    <>
      {series.length > 1 && <Key of={series} />}
      <div className="cp-chart" aria-hidden="true" style={{ height: high }}><Suspense fallback={<Skeleton style={{ height: "100%" }} />}><LateBars rows={rows} series={series} say={say} {...more} /></Suspense></div>
      <Numbers label={label} first={first} rows={rows} series={series} say={exact} open={open} />
    </>
  );
}

/** Parts of a whole as a ring, with each part named beside it. */
export function Ring({ parts, say, children }: ComponentProps<typeof DrawnRing>) {
  const all = parts.reduce((n, s) => n + s.value, 0);
  return (
    <div className="cp-parts">
      <div aria-hidden="true"><Suspense fallback={<Skeleton style={{ width: 168, height: 168, borderRadius: 99 }} />}><LateRing parts={parts} say={say}>{children}</LateRing></Suspense></div>
      <ul>{parts.map((s) => <li key={s.id}><i style={{ background: s.colour }} aria-hidden="true" /><span>{s.name}</span><b>{part(s.value, all)}</b></li>)}</ul>
    </div>
  );
}

/** Parts of a whole as lengths, for more of them than a ring can hold. */
export function Shares({ of, say = counted }: { of: { id: string; name: string; value: number }[]; say?: (n: number) => string }) {
  const all = of.reduce((n, s) => n + s.value, 0);
  return <ul className="cp-shares">{of.map((s) => <li key={s.id}><span>{s.name}</span><b>{part(s.value, all)}</b><span className="soft">{say(s.value)}</span><Progress value={all ? (100 * s.value) / all : 0} aria-label={s.name} /></li>)}</ul>;
}
