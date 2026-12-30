import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { memo, useContext } from "react";
import { DID, LENGTHS, panel, type Counts, type Length, type PassCounts, type UsageItem } from "../api/panel";
import { parts } from "../i18n";
import { OneOf } from "../shell/OneOf";
import { ReadNotice } from "../threads/ReadNotice";
import type { Row, Series } from "./charts";
import { Bars, Box, briefly, Figure, InShort, Shares, Shown, type Change } from "./dash";
import { DaysTaken, evenly, named } from "./DaysTaken";
import { PanelLink, panelLink } from "./link";
import { counted, few, jobName, money, tokensOf, took } from "./parts";
import { useSteadyRead } from "./steady";
import { together, useDays, type Used } from "./used";
import { useView } from "./view";
import { p, pn } from "./words";

/** A colour is one kind of thing she did, and stands beside one that is lighter or darker. What she chose not to say is hollow, and what failed is hatched. */
const COLOURS: Record<keyof Counts, string> = { answered: "var(--c-1)", reflected: "var(--c-2)", own: "var(--c-3)", silent: "var(--c-4)", failed: "var(--bad)" };
const kinds = (): Series[] => DID.map((id) => ({ id, name: p(`dash.did.${id}`), colour: COLOURS[id], ...(id === "failed" && { look: "hatched" as const }), ...(id === "silent" && { look: "hollow" as const }) }));
const all = (c: Counts) => DID.reduce((n, did) => n + c[did], 0);
type Of = { length: Length };

/** Over how many days it is told how busy she was. */
const useLength = (): [Length, ReturnType<typeof useView>[1]] => { const [view, show] = useView(); return [LENGTHS.find((n) => String(n) === view.days) ?? LENGTHS[0], show]; };
/** Drawn again with a new answer or a new day, and not each time the page tells the time: a chart takes long to draw. */
type OfDay = { today: number };
/** How busy she was and what that took, over the days that are chosen here for all of it. */
export const Busy = ({ today }: OfDay) => <><Numbers today={today} /><Charts today={today} /></>;

/** What it comes to, below the days that are chosen. */
export const Numbers = memo(function Numbers(_: OfDay) {
  const [length, show] = useLength();
  return (
    <>
      <div className="cp-when">
        <h2>{p(useContext(InShort) ? "dash.busyShort" : "dash.busy")}</h2>
        <OneOf label={p("dash.span")} value={String(length)} onChoose={(to) => show({ days: to === String(LENGTHS[0]) ? undefined : to })} items={LENGTHS.map((n) => ({ value: String(n), label: p("dash.length", { count: n }) }))} />
      </div>
      <Unread length={length} />
      <Figures length={length} />
    </>
  );
});

/** Why what is made of these days can't be read, once for all of it: two reads tell it, and seven figures and cards are drawn from them. */
function Unread({ length }: Of) {
  const split = useSplit(), did = useSteadyRead(useQuery(panel.counts(length))), took = useSteadyRead(useDays(length)), went = useSteadyRead(useQuery({ ...panel.usage(length, split), enabled: false })), one = took.error ? took : went;
  const shownAt = (read: { data?: unknown; dataUpdatedAt: number }) => (read.data ? read.dataUpdatedAt : undefined), alike = !!did.error && !!one.error && (did.error as Error).constructor === (one.error as Error).constructor && !did.data === !one.data;
  if (alike) return <ReadNotice error={did.error} what={p("read.busy")} shownAt={did.data && one.data ? Math.min(did.dataUpdatedAt, one.dataUpdatedAt) : undefined} />;
  return <><ReadNotice error={did.error} what={p("read.counts")} shownAt={shownAt(did)} /><ReadNotice error={one.error} what={p("read.usage")} shownAt={shownAt(one)} /></>;
}

/** How it went, day by day and by what it was for. */
export const Charts = memo(function Charts(_: OfDay) {
  const [length] = useLength();
  return <><Does length={length} /><Hours length={length} /><Went length={length} /><Groups length={length} /></>;
});

/** The full days of those asked for, as many as there are, and those before them: today is not over, so it is in neither. */
const full = <T,>(days: T[], length: Length) => days.slice(-length, -1);
const earlier = <T,>(days: T[], length: Length) => days.slice(-2 * length + 1, -length);
/** The one beside the other. Null where the days before were not all recorded. */
function compared<T>(days: T[], length: Length, sum: (some: T[]) => number | null): Change | null {
  if (earlier(days, length).length < length - 1) return null;
  const now = sum(full(days, length)), before = sum(earlier(days, length));
  return now === null || !before ? null : { now, before };
}
/** The days from the first on which anything was used. One of nothing and one before her record are answered alike. */
const recorded = (days: Used[]) => { const first = days.findIndex((d) => d.spent.calls); return first < 0 ? [] : days.slice(first); };
/** Of how many full days a figure is, and what it was in as many before. */
const covers = (days: number, before: string | null) => (days ? (before === null ? pn("dash.fullOnly", days) : p("dash.full", { count: days, before })) : p("dash.noFull"));

/** What the days come to, side by side: how many answers, how fast, and what for. */
function Figures({ length }: Of) {
  const did = useQuery(panel.counts(length)), taken = useDays(length);
  return (
    <div className={useContext(InShort) ? "cp-tiles" : "cp-figures"}>
      <Figure name="answered" title={p("dash.answered")} page="audit-log"><Shown told read={did} what={p("read.counts")} high={120}>{({ days }: PassCounts) => {
        const sum = (some: Counts[]) => some.reduce((n, d) => n + d.answered, 0), change = compared(days, length, sum), whole = full(days, length);
        return <Figure.Told value={whole.length ? counted(sum(whole)) : <span className="soft">{p("use.unknown")}</span>} change={change} says={covers(whole.length, change && counted(change.before))} line={{ label: p("dash.answered"), days: whole.map((d) => [d.date, d.answered]), say: counted }} />;
      }}</Shown></Figure>
      <Figure name="took" title={p("dash.took")} page="audit-log"><Shown told read={did} what={p("read.counts")} high={120}>{({ days, middle_seconds: now, middle_seconds_before: before }: PassCounts) => (
        <Figure.Told value={now === null ? <span className="soft">{p("use.unknown")}</span> : took(now)} change={now && before ? { now, before, slower: true } : null} says={before ? pn("dash.before", Math.min(length, days.length - length), { before: took(before) }) : null} more={now !== null && p("dash.half")}
          line={{ label: p("dash.took"), days: full(days, length).map((d) => [d.date, d.middle_seconds]), say: took }} />
      )}</Shown></Figure>
      <Cost taken={taken} length={length} />
      {!useContext(InShort) && <p className="small soft">{p("dash.outside")}</p>}
    </div>
  );
}

function Cost({ taken, length }: Of & { taken: ReturnType<typeof useDays> }) {
  const days = recorded(taken.data?.payload.items ?? []), some = full(days, length), whole = together(some);
  return (
    <Figure name="cost" title={p(together(some.length ? some : days).listed ? "use.costListed" : "use.cost")} page="usage"><Shown told read={taken} what={p("read.usage")} high={120} none={p("use.none")}>{() => {
      const one = together(days).cost, currency = one.length === 1 ? one[0]!.currency : null, tokens = tokensOf(whole);
      const change = currency ? compared(days, length, (d) => together(d).cost[0]?.amount ?? null) : null, was = compared(days, length, (d) => tokensOf(together(d))), lacks = (of: typeof whole) => of.unpriced + of.untold > 0, before = change && lacks(together(earlier(days, length)));
      return (
        <Figure.Told value={whole.cost.length ? whole.cost.map((c) => money(c.amount, c.currency)).join(" + ") : <span className="soft">{p(some.length ? "use.unpriced" : "use.unknown")}</span>} change={change}
          says={covers(some.length, change && money(change.before, currency!))}
          lacks={lacks(whole) || !!before} more={some.length > 0 && <>{parts([tokens === null ? p("did.untold") : p("dash.tokens", { count: few(tokens) }), was && pn("dash.before", length - 1, { before: few(was.before) })])}{(lacks(whole) || before) && <><br />{p(lacks(whole) ? "use.notWhole" : "dash.missingBefore")}</>}</>} />
      );
    }}</Shown></Figure>
  );
}

const SHOWS = ["did", "tokens", "cost"] as const;
/** Each day, by what she did or by what it took. */
function Does({ length }: Of) {
  const [view, show] = useView(), by = SHOWS.find((x) => x === view.show) ?? "did", read = useSteadyRead(useQuery(panel.counts(length))), failed = read.data?.payload?.days.slice(-length).reduce((n, d) => n + d.failed, 0);
  return (
    <Box size={8} title={p("dash.what")} brief={briefly(read, () => !!failed && p("bar.failed", { count: failed }))} page={by === "did" ? "audit-log" : "usage"} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ show: to === "did" ? undefined : to })} items={SHOWS.map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
      {by === "did" ? <ByKind length={length} /> : <Taken length={length} by={by} />}
    </Box>
  );
}

/** How high the wide chart is, and that beside it. */
const HIGH = 280;
function ByKind({ length }: Of) {
  return (
    <Shown told read={useQuery(panel.counts(length))} what={p("read.counts")} high={HIGH + 40}>{({ days, uncounted }: PassCounts) => {
      const asked = days.slice(-length);
      if (!asked.some(all)) return <p className="soft">{p("dash.idle")}</p>;
      const failed = asked.reduce((n, d) => n + d.failed, 0), rows = asked.map((d): Row => ({ ...d, ...named(d.date) }));
      return <><Bars open label={p("dash.what")} first={p("use.split.day")} high={HIGH} rows={rows} every={evenly(rows)} series={kinds()} say={counted} />{(failed > 0 || uncounted > 0) && <p className="small soft">{failed > 0 && <>{pn("dash.failed", failed)} <PanelLink to={panelLink("audit-log")} search={{ outcome: "failed" }} className="cp-go">{p("dash.seeFailed")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></>} {uncounted > 0 && pn("dash.uncounted", uncounted)}</p>}</>;
    }}</Shown>
  );
}

/** What each of the last days took. */
function Taken({ length, by }: Of & { by: "tokens" | "cost" }) {
  return <Shown told read={useDays(length)} what={p("read.usage")} high={HIGH + 40} none={p("use.none")}>{({ items }) => <DaysTaken days={items.slice(-length)} by={by} high={HIGH} />}</Shown>;
}

const oClock = (hour: number) => `${String(hour % 24).padStart(2, "0")}:00`;
function Hours({ length }: Of) {
  const read = useSteadyRead(useQuery(panel.counts(length))), hours = read.data?.payload?.hours ?? [], most = hours.reduce<PassCounts["hours"][number] | null>((a, b) => (!a || all(b) > all(a) ? b : a), null);
  // Over as many days as there are, for her record may be younger than what was asked for.
  const over = Math.max(1, Math.min(length, read.data?.payload?.days.length ?? length));
  return (
    <Box size={4} title={p("dash.hours")} page="audit-log" note={most && all(most) > 0 && p("dash.average", { from: oClock(most.hour), to: oClock(most.hour + 1) })} brief={briefly(read, () => most && all(most) > 0 && `${oClock(most.hour)}–${oClock(most.hour + 1)}`)}>
      <Shown told read={read} what={p("read.counts")} high={HIGH + 40}>{() => (most && all(most)
        ? <Bars open label={p("dash.hours")} first={p("dash.hour")} high={HIGH} rows={hours.map((h): Row => ({ label: oClock(h.hour), times: Math.round((10 * all(h)) / over) / 10 }))} series={[{ id: "times", name: p("dash.perDay"), colour: "var(--c-1)" }]} say={counted} broken every={[0, 6, 12, 18].map(oClock)} />
        : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}

const WENT = ["job", "model"] as const, useSplit = () => { const [{ split }] = useView(); return WENT.find((x) => x === split) ?? "job"; };
/** What the tokens of these days went to, by the job or by the model. */
function Went({ length }: Of) {
  // Folded it is not asked for, so its line has something to say only once it was, and could not be read.
  const [, show] = useView(), by = useSplit(), read = useSteadyRead(useQuery({ ...panel.usage(length, by), enabled: false }));
  return (
    <Box size={6} title={p("dash.went")} page="usage" brief={briefly(read)} note={p("dash.wentNote", { count: length })} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ split: to === "job" ? undefined : to })} items={WENT.map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
      <WentBy length={length} by={by} />
    </Box>
  );
}

/** Read once it is to be seen. */
function WentBy({ length, by }: Of & { by: (typeof WENT)[number] }) {
  const { data, error, isFetched, dataUpdatedAt } = useQuery(panel.usage(length, by));
  // What it leaves out by its nature is said at the figures, once for all of them.
  return <Shown told read={{ data: data && { payload: data.payload && { ...data.payload, complete: true } }, error, isFetched, dataUpdatedAt }} what={p("read.usage")} high={190} none={p("use.none")}>{({ items }) => <WentTo items={items} by={by} />}</Shown>;
}

/** So many stand by themselves. The rest are one part, and a share is of all of them. */
const MOST = 6;
export function WentTo({ items, by, most = MOST, said = false }: { items: UsageItem[]; by: "job" | "model"; most?: number; /** That what is missing stands on the page already. */ said?: boolean }) {
  const each = items.map((i) => ({ id: i.value!, name: by === "job" ? jobName(i.value!) : i.value!, value: i.input_tokens + i.output_tokens })).filter((x) => x.value).sort((a, b) => b.value - a.value);
  const cut = each.length > most ? most - 1 : most, rest = each.slice(cut).reduce((n, x) => n + x.value, 0), untold = items.reduce((n, i) => n + i.calls_without_tokens, 0);
  return <><Shares say={few} long={by === "model"} of={[...each.slice(0, cut), ...(rest ? [{ id: "others", name: p("use.others"), value: rest }] : [])]} />{!said && untold > 0 && <p className="small soft">{pn("use.untold", untold)}</p>}</>;
}

function Groups({ length }: Of) {
  const read = useSteadyRead(useQuery(panel.counts(length)));
  return (
    <Box size={6} title={p("dash.groups")} page="audit-log" brief={briefly(read, () => read.data?.payload && counted(read.data.payload.units.length))}>
      <Shown told read={read} what={p("read.counts")} high={190}>{({ units }: PassCounts) => (units.length ? (
        <>
          <Bars across open label={p("dash.groups")} first={p("use.split.unit")} high={40 + 44 * Math.min(MOST, units.length)} rows={units.slice(0, MOST).map((u): Row => ({ ...u, label: u.unit_name }))} series={kinds()} say={counted} />
          {units.length > MOST && <p className="small soft">{pn("dash.moreGroups", units.length - MOST)}</p>}
        </>
      ) : <p className="soft">{p("dash.idle")}</p>)}</Shown>
    </Box>
  );
}
