// What the cards of the panel are made of: the frame of one, the figure, the chart with its table, and the shares of a whole.
import { ArrowDown, ArrowRight, ArrowUp, ChevronDown, CircleQuestionMark } from "lucide-react";
import { createContext, lazy, Suspense, useContext, useId, type ComponentProps, type CSSProperties, type ReactNode } from "react";
import { Badge } from "@portal/ui/badge";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@portal/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@portal/ui/collapsible";
import { Skeleton } from "@portal/ui/skeleton";
import { t } from "../i18n";
import { onPhone } from "../shell/phone";
import { store } from "../shell/store";
import { Held } from "../threads/ReadNotice";
import { clock, writtenDay } from "../time";
import { Below } from "./Below";
import type { Bars as DrawnBars, Row, Series } from "./charts";
import { PanelLink, panelLink } from "./link";
import type { PageName } from "./names";
import { useOver } from "./over";
import { counted, Is, part } from "./parts";
import { useSteadyRead } from "./steady";
import { p } from "./words";

const charts = () => import("./charts");
const LateBars = lazy(async () => ({ default: (await charts()).Bars })), LateSpark = lazy(async () => ({ default: (await charts()).Spark }));

/** Whether a page is told in short: each card is one line that unfolds, and each figure its number, with the rest of it a tap away. */
export const InShort = createContext(false);
/** Which lines are unfolded. They are still so when one comes back from the page that one of them led to. */
const unfolded = store<readonly string[]>([]);

/** One card. Its name leads to the page that has all of it, where there is one. */
export function Box({ title, page, note, size, beside, lately, brief, children }: { title: string; page?: PageName; note?: ReactNode; /** How much of the width it takes, of twelve. */ size: 4 | 6 | 8 | 12; beside?: ReactNode; /** That it stands at the top where a third one has room there. */ lately?: boolean; /** What it comes to, for where it is folded. */ brief?: ReactNode; children: ReactNode }) {
  const id = useId(), short = useContext(InShort), all = unfolded.use();
  // What is folded is not read either, but for what the line itself tells.
  if (short) return (
    <Collapsible role="region" aria-labelledby={id} className="cp-fold" open={all.includes(title)} onOpenChange={(to) => unfolded.set(to ? [...all, title] : all.filter((x) => x !== title))}>
      <h2><CollapsibleTrigger><span id={id}>{title}</span>{brief && <span className="small">{brief}</span>}<ChevronDown className="i turn" aria-hidden="true" /></CollapsibleTrigger></h2>
      <CollapsibleContent>
        {note && <p className="small soft">{note}</p>}{beside}{children}
        {page && <PanelLink to={panelLink(page)} className="cp-go">{p("bar.open", { page: p(`page.${page}`) })}<ArrowRight className="i" aria-hidden="true" /></PanelLink>}
      </CollapsibleContent>
    </Collapsible>
  );
  return (
    <Card role="region" aria-labelledby={id} data-size-of={size} data-lately={lately || undefined}>
      <CardHeader>
        <CardTitle><h2 id={id}>{page ? <PanelLink to={panelLink(page)} className="cp-to">{title}<ArrowRight className="i" aria-hidden="true" /></PanelLink> : title}</h2></CardTitle>
        {note && <CardDescription>{note}</CardDescription>}
        {beside && <CardAction>{beside}</CardAction>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

/** That something can't be read, where why is said elsewhere. */
export const Missing = () => <Is mood="soft" mark={CircleQuestionMark}>{p("bar.unread")}</Is>;
/** What a folded card says of what was read. That it can't be read is said there too, or from when it is what is said, for nobody would unfold it to find that out. */
export const briefly = (read: { data?: unknown; error: unknown; dataUpdatedAt: number }, of: () => ReactNode = () => null): ReactNode => {
  if (!read.data) return read.error ? <Missing /> : null;
  return read.error ? <>{of()}<span className="cp-from">{p("bar.from", { time: clock(new Date(read.dataUpdatedAt).toISOString()) })}</span></> : of();
};
/** What a read holds, or for this part alone why it can't be shown, and until then its shape. `high`: about how high it will be, in px. `told`: that why stands above already, once for all that is made of the same read. */
export function Shown<T>({ high, told = false, read: made, ...rest }: { high: number; told?: boolean; read: ComponentProps<typeof Held<T>>["read"] & { isFetched?: boolean } } & Omit<ComponentProps<typeof Held<T>>, "read">) {
  const { what } = rest, read = { ...made, error: useSteadyRead({ ...made, isFetched: made.isFetched ?? true }).error };
  if (told && read.error) return read.data ? <Held read={{ ...read, error: null }} {...rest} /> : <p className="cp-missing"><Missing /></p>;
  return !read.data && !read.error ? <><span className="sr">{t("read.coming", { what })}</span><Skeleton aria-hidden="true" style={{ height: high }} /></> : <Held read={read} {...rest} />;
}

/** How it is now and how it was over as long before. `slower`: more of it is slower. */
export type Change = { now: number; before: number; slower?: boolean };
/** How much more or less it is, as an arrow and in words, for a colour would say that one of them is good. */
function Changed({ now, before, slower }: Change) {
  const by = now / before - 1, same = Math.abs(by) < 0.005, Arrow = by > 0 ? ArrowUp : ArrowDown;
  return <Badge variant="secondary">{!same && <Arrow aria-hidden="true" />}{same ? p("dash.same") : p(slower ? (by > 0 ? "dash.longer" : "dash.shorter") : by > 0 ? "dash.more" : "dash.less", { share: part(Math.abs(by), 1) })}</Badge>;
}

/** That a number is not all of what it is called after. Why is said behind it. */
export const Lacks = () => <Is mood="soft" mark={CircleQuestionMark}>{p("bar.lacks")}</Is>;
/** One figure on a phone: its number, with what is wrong with it where something is, and from below what it is made of. */
export function Tile({ name, title, of, to, wrong, children }: { /** What it is called in the address. */ name: string; title: string; /** What it is made of. */ of: ReactNode; /** The page that has all of it, where that is another. */ to?: PageName; wrong?: ReactNode; children: ReactNode }) {
  const id = useId(), sheet = useOver({ only: name });
  return (
    <section aria-labelledby={id} className="cp-tile">
      <h3 id={id}><button type="button" className="cp-over" aria-haspopup="dialog" onClick={() => sheet.to(name)}>{title}</button></h3>
      {children}{wrong && <p className="cp-wrong small">{wrong}</p>}
      <Below id={name} title={title} sheet={sheet}>{of}<p className="small soft">{p("dash.outside")}</p>{to && <PanelLink to={panelLink(to)} className="cp-go">{p("bar.open", { page: p(`page.${to}`) })}<ArrowRight className="i" aria-hidden="true" /></PanelLink>}</Below>
    </section>
  );
}
/** One figure of those that stand side by side. Its name leads to the page that has all of it. */
export function Figure({ name, title, page, children }: { name: string; title: string; page: PageName; children: ReactNode }) {
  const id = useId();
  if (useContext(InShort)) return <Tile name={name} title={title} of={<InShort value={false}>{children}</InShort>} to={page}>{children}</Tile>;
  return <section aria-labelledby={id}><h3 id={id}><PanelLink to={panelLink(page)} className="cp-to">{title}<ArrowRight className="i" aria-hidden="true" /></PanelLink></h3>{children}</section>;
}
type Line = { label: string; /** Each day that is over, with its number. */ days: [day: string, value: number | null][]; say: (n: number) => string };
/** The figure itself: what days it is of and what it was before, in words, and how much that is more or less. `lacks`: whether some of it is missing, which `more` says why. `line`: how it went, where no chart shows that. */
Figure.Told = function Told({ value, change, says, more, lacks = false, line }: { value: ReactNode; change: Change | null; says: string | null; more?: ReactNode; lacks?: boolean; line?: Line }) {
  const phone = onPhone.use();
  if (useContext(InShort)) return <><p className="cp-figure">{value}</p>{change && <p className="cp-change small"><Changed {...change} /></p>}{lacks && <p className="cp-wrong small"><Lacks /></p>}</>;
  return (
    <>
      <p className="cp-figure">{value}</p>
      <p className="cp-change small">{says && <span>{says}</span>}{change ? <Changed {...change} /> : <span className="soft">{p("dash.noBefore")}</span>}</p>
      {/* That it is not whole is one word, and why stands behind it. From below there is room for both. */}
      {more && (lacks && !phone ? <details className="cp-why"><summary><Lacks /><ChevronDown className="i turn" aria-hidden="true" /></summary><p className="small soft">{more}</p></details> : <p className="small soft">{more}</p>)}
      {line?.days.some(([, v]) => v) && (
        <>
          <div className="cp-spark" aria-hidden="true"><Suspense><LateSpark values={line.days.map(([, v]) => v)} /></Suspense></div>
          <Numbers label={line.label} first={p("use.split.day")} rows={line.days.map(([day, n]) => ({ label: writtenDay(day, true), n }))} series={[{ id: "n", name: line.label, colour: "" }]} say={line.say} open={false} />
        </>
      )}
    </>
  );
};

/** The numbers of a chart, which it is read as by whoever does not see it. `open`: anybody can have them shown. */
function Numbers({ label, first, rows, series, say, open }: { label: string; first: string; rows: Row[]; series: Series[]; say: (n: number) => string; open: boolean }) {
  const table = (
    <table>
      <caption className="sr">{label}</caption>
      <thead><tr><th scope="col">{first}</th>{series.map((s) => <th scope="col" key={s.id}>{s.name}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i}><th scope="row">{r.sofar ? r.long : r.label}</th>{series.map((s) => { const n = r[s.id]; return <td key={s.id}>{typeof n === "number" ? say(n) : p("use.unknown")}</td>; })}</tr>)}</tbody>
    </table>
  );
  return open ? <details className="cp-numbers"><summary>{p("dash.numbers")}</summary><div>{table}</div></details> : <div className="sr">{table}</div>;
}
export const Key = ({ of }: { of: Series[] }) => <ul className="cp-key" aria-hidden="true">{of.map((s) => <li key={s.id}><i data-look={s.look} style={{ "--c": s.colour } as CSSProperties} />{s.name}</li>)}</ul>;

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

/** Parts of a whole as lengths, each with its share. `long`: their names are, so each has a line to itself. */
export function Shares({ of, say = counted, long = false }: { of: { id: string; name: string; value: number }[]; say?: (n: number) => string; long?: boolean }) {
  const all = of.reduce((n, s) => n + s.value, 0);
  return <ul className="cp-shares" data-long={long || undefined}>{of.map((s) => <li key={s.id}><span>{s.name}</span><b>{part(s.value, all)}</b><span className="soft">{say(s.value)}</span><i aria-hidden="true" style={{ "--of": `${all ? (100 * s.value) / all : 0}%` } as CSSProperties} /></li>)}</ul>;
}
