import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { panel, SPLITS, type Spent, type Split, type UsageItem } from "../api/panel";
import { useContext, useId, type ReactNode } from "react";
import { parts, t } from "../i18n";
import { nowMs } from "../now";
import { OneOf } from "../shell/OneOf";
import { onPhone } from "../shell/phone";
import { sentences } from "../status/words";
import { calendarDay, dateOfDay, dayOfDate, onDay, writer, writtenDay } from "../time";
import { Box, InShort, Lacks, Shown, Tile } from "./dash";
import { DataTable, type Column } from "./DataTable";
import { DaysTaken } from "./DaysTaken";
import { Choice, counted, Head, Is, jobName, money, part, tokensOf, told } from "./parts";
import { EmptyUntilSetUp } from "./EmptyUntilSetUp";
import { WentTo } from "./Overview";
import { Prices } from "./Price";
import { against, amountOf, incomplete, monthsTo, muchMissing, spent } from "./used";
import { useView } from "./view";
import { p, pn } from "./words";

const monthName = writer({ month: "long", year: "numeric" }), monthAlone = writer({ month: "long" });
const inMonth = (month: string) => onDay(dayOfDate(`${month}-15`));
/** For how many months back there is one to choose. She keeps them for 400 days. */
const BACK = 13;

/** What her model calls took in a month, split one way at a time. */
export function UsagePage() {
  const months = monthsTo(calendarDay(nowMs()), BACK), [view, show] = useView(), month = months.find((m) => m === view.month) ?? months[0]!, split = SPLITS.find((s) => s === view.split) ?? "job", by = view.show === "tokens" ? "tokens" : "cost";
  const phone = onPhone.use(), days = useQuery(panel.usage(month, "day")), read = useQuery({ ...panel.usage(month, split), enabled: !phone });
  // Where all of it is in sight at once, it is asked for at once.
  useQuery({ ...panel.usage(month, "model"), enabled: !phone });
  const named = ({ value, name }: UsageItem) => (split === "job" ? jobName(value!) : split === "day" ? writtenDay(value!, true) : split === "unit" ? (name ?? t("room.unnamed")) : value!);
  return (
    <>
      <Head title={p("page.usage")} lede={p("lede.usage")}><Choice label={p("use.month")} value={month} onChoose={(to) => show({ month: to === months[0] ? undefined : to })} items={months.map((m) => ({ value: m, label: monthName().format(inMonth(m)) }))} /></Head>
      <Shown read={{ ...days, data: days.data && { payload: days.data.payload && { ...days.data.payload, complete: true } } }} what={p("read.usage")} high={420} none={<EmptyUntilSetUp>{p("use.none")}</EmptyUntilSetUp>}>{({ items: all }) => {
        const each = inGroups(all), sum = spent(each), outside = all.filter((i) => i.value === null), first = dayOfDate(`${month}-01`), last = Math.min(calendarDay(nowMs()), ...Array.from({ length: 4 }, (_, i) => first + 28 + i).filter((d) => !dateOfDay(d).startsWith(month)).map((d) => d - 1));
        const costName = ({ listed }: Spent) => p(listed ? "use.costListed" : "use.cost"), cost = costName(sum);
        const apart = (
          <Box size={12} title={p("use.private")} brief={outside.length > 0 && amount(spent(outside))} note={p(outside.length ? "use.privateNote" : days.data?.payload?.complete ? "use.privateNone" : "use.privateLater")}>
            {outside.length > 0 && <Took alone label={p("use.private")} name={p("use.where")} cost={costName(spent(outside))} rows={outside.map((i) => rowOf(i, p("use.outside")))} />}
          </Box>
        );
        if (!each.length) return <><p className="soft" role="status">{p("use.noGroup")}</p><div className="cp-dash cp-apart">{apart}</div></>;
        const length = last - first + 1, now = calendarDay(nowMs()), over = length - Number(last === now), only = spent(each.filter((x) => x.value !== dateOfDay(now))).cost;
        const cards = <>
          <Box size={8} title={p("use.perDayOf")} brief={/* Today is not over, so it is in no average. */ over > 0 && only.length === 1 && p("bar.average", { amount: money(only[0]!.amount / over, only[0]!.currency) })} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ show: to === "cost" ? undefined : to })} items={(["cost", "tokens"] as const).map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
            <DaysTaken said high={260} by={by} days={Array.from({ length }, (_, i) => { const day = dateOfDay(first + i); return { day, spent: spent(each.filter((x) => x.value === day)) }; })} />
          </Box>
          <Box size={4} title={p("use.tokensByModel")}><ByModel month={month} /></Box>
          <Box size={12} title={p(phone ? "use.by" : `use.by.${split}`)} beside={<OneOf label={p("use.split")} value={split} onChoose={(to) => show({ split: to === "job" ? undefined : to })} items={SPLITS.map((s) => ({ value: s, label: p(`use.split.${s}`) }))} />}>
            <SplitBy month={month} split={split}>{(rows) => <Took label={p(`use.by.${split}`)} name={p(`use.split.${split}`)} cost={cost} newest={split === "day"} rows={ordered(rows, split).map((i) => rowOf(i, named(i), split === "day" ? i.value! : named(i)))} />}</SplitBy>
          </Box>
          {apart}
          <Prices />
        </>;
        const lacking = sum.cost.length > 0 && sum.unpriced + sum.untold > 0;
        const sums = <>
          <Sum name="cost" title={cost} of={amount(sum)} lacks={lacking} says={[lacking && p("use.notWhole")]} />
          <Sum name="tokens" title={p("use.tokens")} of={told(tokensOf(sum))} lacks={sum.untold > 0 && sum.untold < sum.calls} says={[!!sum.input && sum.cached !== null && p("use.cachedShare", { share: part(sum.cached, sum.input) }), sum.untold > 0 && pn("use.untold", sum.untold), p("use.token")]} />
          <Sum name="calls" title={p("use.calls")} of={counted(sum.calls)} wrong={sum.failed > 0 && <Is mood="soft" mark={TriangleAlert}>{pn("use.failed", sum.failed)}</Is>} says={[sum.failed > 0 && pn("use.failed", sum.failed)]} />
        </>;
        // Of the month that these numbers are of, which while another one is read is the one before.
        const said = <Said month={each[0]!.month ?? month} each={each} />;
        if (phone) return <InShort value={true}><div aria-busy={days.isPlaceholderData}>{said}<h2 className="sr">{p("use.figures")}</h2><div className="cp-tiles">{sums}</div><div className="cp-folds">{cards}</div></div></InShort>;
        return (
          <>
            {said}
            <div className="cp-dash" aria-busy={days.isPlaceholderData || read.isPlaceholderData}>
              <div className="cp-figures">{sums}<p className="small soft">{p("dash.outside")}</p></div>
              {cards}
            </div>
          </>
        );
      }}</Shown>
    </>
  );
}

/** The month in words: what it cost, how that stands to the month before, and what most of it went to. What can't be said of it is left out, and of a cost that nobody knows nothing is said. */
function Said({ month, each }: { month: string; each: UsageItem[] }) {
  const today = dateOfDay(calendarDay(nowMs())), running = today.startsWith(month), prior = monthsTo(dayOfDate(`${month}-01`) - 1, 1)[0]!;
  const before = useQuery(panel.usage(prior, "day")), jobs = useQuery(panel.usage(month, "job"));
  if (!before.isFetched || !jobs.isFetched) return null;
  const sum = spent(each), one = amountOf(sum), name = monthAlone().format(inMonth(month));
  if (!sum.cost.length) return null;
  const when = running ? "soFar" : "whole", cost = sum.cost.map((c) => money(c.amount, c.currency)).join(" + ");
  // Where much is left out, what is there is only the least that was spent, and no part of it is told.
  if (muchMissing(sum)) return <p className="cp-said">{p(`use.said.${when}AtLeast`, { month: name, cost })}</p>;
  const by = before.error ? null : against(each, inGroups(before.data?.payload?.items ?? []), running ? Number(today.slice(8)) : null);
  const how = by === null ? null : Math.abs(by) < 0.1 ? "Same" : by > 0 ? "More" : "Less", beside: Record<string, string> = by === null ? {} : { before: monthAlone().format(inMonth(prior)), share: part(Math.abs(by), 1) };
  // While a month runs its sum has today in it and the comparison does not, so each is said by itself.
  const said = [p(running || !how ? `use.said.${when}` : `use.said.whole${how}`, { month: name, cost, ...beside }), running && how && p(`use.said.until${how}`, beside)];
  const took = one?.amount && !jobs.error ? inGroups(jobs.data?.payload?.items ?? []).flatMap((i) => { const of = amountOf(spent([i])); return of?.currency === one.currency ? [{ job: i.value!, amount: of.amount }] : []; }).sort((a, b) => b.amount - a.amount) : [];
  return <p className="cp-said">{sentences([...said, took.length > 1 && p("use.said.job", { job: jobName(took[0]!.job), share: part(took[0]!.amount, one!.amount) })])}</p>;
}

/** Which model took how much of the tokens. It is read once it is to be seen, and so is the month split. */
const ByModel = ({ month }: { month: string }) => <Shown read={whole(useQuery(panel.usage(month, "model")))} what={p("read.usage")} high={260}>{({ items }) => <WentTo items={items} by="model" most={8} said />}</Shown>;
const SplitBy = ({ month, split, children }: { month: string; split: Split; children: (rows: UsageItem[]) => ReactNode }) => <Shown read={whole(useQuery(panel.usage(month, split)))} what={p("read.usage")} high={220}>{({ items }) => children(items)}</Shown>;

/** One row of a table of what calls took. `at`: what it is put in order by under its name. */
type Row = { id: string; name: string; at: string; spent: Spent };
const rowOf = (i: UsageItem, name: string, at = name): Row => ({ id: i.id, name, at, spent: spent([i]) });
/** What it cost, or that nobody can say. */
const amount = ({ cost }: Spent) => (cost.length ? cost.map((c) => money(c.amount, c.currency)).join(" + ") : <span className="soft">{p("use.unknown")}</span>);
/** What each row of such a table has, whatever it is split by. Costs in more than one currency are not put in order. */
const columns = (name: string, cost: string, newest: boolean): Column<Row>[] => [
  { id: "name", name, names: true, cell: (r) => r.name, by: (r) => r.at, down: newest },
  { id: "calls", name: p("use.calls"), number: true, cell: (r) => counted(r.spent.calls), by: (r) => r.spent.calls },
  { id: "in", name: p("use.in"), number: true, cell: (r) => told(r.spent.input), by: (r) => r.spent.input },
  { id: "cached", name: p("use.cached"), number: true, cell: (r) => told(r.spent.cached), by: (r) => r.spent.cached },
  { id: "out", name: p("use.out"), number: true, cell: (r) => told(r.spent.output), by: (r) => r.spent.output },
  { id: "cost", name: cost, number: true, cell: (r) => amount(r.spent), by: (r) => amountOf(r.spent)?.amount },
];
/** A table of what calls took. A row that leaves something out says so by one word, and why is said once below. */
const Took = ({ label, name, cost, rows, newest = false, alone = false }: { label: string; /** What the rows are. */ name: string; cost: string; rows: Row[]; newest?: boolean; alone?: boolean }) => (
  <>
    <DataTable label={label} alone={alone} rows={rows} columns={columns(name, cost, newest)} id={(r) => r.id}
      says={(r) => incomplete(r.spent) && <span className="small">{p("bar.lacks")}</span>}
      short={(r) => ({ says: parts([pn("did.calls", r.spent.calls, { count: counted(r.spent.calls) }), incomplete(r.spent) && p("bar.lacks")]), value: amount(r.spent) })} />
    {rows.some((r) => incomplete(r.spent)) && <p className="cp-price small soft">{p("use.notWhole")}</p>}
  </>
);

const inGroups = (items: UsageItem[]) => items.filter((i) => i.value !== null);
/** What belongs to units. The one sum that does not has a place of its own, and that it is still missing is said there. */
const whole = ({ data, error, dataUpdatedAt }: { data?: { payload: { items: UsageItem[] } | null } | undefined; error: unknown; dataUpdatedAt: number }) => ({ data: data && { payload: data.payload && { items: inGroups(data.payload.items), complete: true } }, error, dataUpdatedAt });
const ordered = (items: UsageItem[], split: Split) => [...items].sort((a, b) => (split === "day" ? b.value!.localeCompare(a.value!) : b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens));

/** `lacks`: that the number leaves something out. `wrong`: what else is said beside it also where the rest is a tap away. */
const Sum = ({ name, title, of, lacks = false, wrong, says }: { name: string; title: string; of: ReactNode; lacks?: boolean; wrong?: ReactNode; says: (string | false)[] }) => {
  const id = useId(), number = <p className="cp-figure">{of}</p>, more = says.map((s) => s && <p key={s} className="small soft">{s}</p>);
  return useContext(InShort)
    ? <Tile name={name} title={title} wrong={lacks ? <Lacks /> : wrong} of={<>{number}{more}</>}>{number}</Tile>
    : <section aria-labelledby={id}><h2 id={id}>{title}</h2>{number}{lacks && <p className="small"><Lacks /></p>}{more}</section>;
};
