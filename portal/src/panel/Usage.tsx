import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { panel, SPLITS, type Spent, type Split, type UsageItem } from "../api/panel";
import { useContext, useId, type ReactNode } from "react";
import { t } from "../i18n";
import { nowMs } from "../now";
import { OneOf } from "../shell/OneOf";
import { onPhone } from "../shell/phone";
import { calendarDay, dateOfDay, dayOfDate, onDay, writer, writtenDay } from "../time";
import { Box, InShort, Lacks, Shown, Tile } from "./dash";
import { DaysTaken } from "./DaysTaken";
import { Choice, Cost, counted, Head, Is, jobName, money, part, tokensOf, told } from "./parts";
import { byOf, Sheet } from "./Sheet";
import { NotYet } from "./NotYet";
import { WentTo } from "./Overview";
import { Prices } from "./Price";
import { useSorts } from "./sort";
import { monthsTo, spent } from "./used";
import { useView } from "./view";
import { p, pn } from "./words";

const monthName = writer({ month: "long", year: "numeric" });
/** For how many months back there is one to choose. She keeps them for 400 days. */
const BACK = 13;

/** What her model calls took in a month, split one way at a time. */
export function UsagePage() {
  const months = monthsTo(calendarDay(nowMs()), BACK), [view, show] = useView(), month = months.find((m) => m === view.month) ?? months[0]!, split = SPLITS.find((s) => s === view.split) ?? "job", by = view.show === "tokens" ? "tokens" : "cost";
  const phone = onPhone.use(), days = useQuery(panel.usage(month, "day")), read = useQuery({ ...panel.usage(month, split), enabled: !phone });
  // Where all of it is in sight at once, it is asked for at once.
  useQuery({ ...panel.usage(month, "model"), enabled: !phone });
  const named = ({ value, name }: UsageItem) => (split === "job" ? jobName(value!) : split === "day" ? writtenDay(value!, true) : split === "unit" ? (name ?? t("room.unnamed")) : value!);
  const sorts = useSorts(byOf(columns(p(`use.split.${split}`), "")));
  return (
    <>
      <Head title={p("page.usage")} lede={p("lede.usage")}><Choice label={p("use.month")} value={month} onChoose={(to) => show({ month: to === months[0] ? undefined : to })} items={months.map((m) => ({ value: m, label: monthName().format(onDay(dayOfDate(`${m}-15`))) }))} /></Head>
      <Shown read={{ ...days, data: days.data && { payload: days.data.payload && { ...days.data.payload, complete: true } } }} what={p("read.usage")} high={420} none={<NotYet>{p("use.none")}</NotYet>}>{({ items: all }) => {
        const each = inGroups(all), sum = spent(each), outside = all.filter((i) => i.value === null), first = dayOfDate(`${month}-01`), last = Math.min(calendarDay(nowMs()), ...Array.from({ length: 4 }, (_, i) => first + 28 + i).filter((d) => !dateOfDay(d).startsWith(month)).map((d) => d - 1));
        const costOf = ({ listed }: Spent) => p(listed ? "use.costListed" : "use.cost"), cost = costOf(sum);
        const apart = (
          <Box size={12} title={p("use.private")} brief={outside.length > 0 && <Cost of={spent(outside)} />} note={p(outside.length ? "use.privateNote" : days.data?.payload?.complete ? "use.privateNone" : "use.privateLater")}>
            {outside.length > 0 && <Sheet label={p("use.private")} columns={columns(p("use.month"), costOf(spent(outside)))} rows={outside.map((i) => ({ id: i.id, cells: [p("use.outside"), ...numbers(spent([i]))], short: { name: p("use.outside"), says: callsOf(i) } }))} />}
          </Box>
        );
        if (!each.length) return <><p className="soft" role="status">{p("use.noGroup")}</p><div className="cp-dash cp-apart">{apart}</div></>;
        const length = last - first + 1, now = calendarDay(nowMs()), over = length - Number(last === now), only = spent(each.filter((x) => x.value !== dateOfDay(now))).cost;
        const cards = <>
          <Box size={8} title={p("use.perDayOf")} brief={/* Today is not over, so it is in no average. */ over > 0 && only.length === 1 && p("bar.average", { amount: money(only[0]!.amount / over, only[0]!.currency) })} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ show: to === "cost" ? undefined : to })} items={(["cost", "tokens"] as const).map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
            <DaysTaken said high={260} by={by} days={Array.from({ length }, (_, i) => { const day = dateOfDay(first + i); return { day, spent: spent(each.filter((x) => x.value === day)) }; })} />
          </Box>
          <Box size={4} title={p("dash.by.model")} note={p("use.tokens")}><ByModel month={month} /></Box>
          <Box size={12} title={p(phone ? "use.by" : "use.split")} beside={<OneOf label={p("use.split")} value={split} onChoose={(to) => show({ split: to === "job" ? undefined : to })} items={SPLITS.map((s) => ({ value: s, label: p(`use.split.${s}`) }))} />}>
            <SplitBy month={month} split={split}>{(rows) => <Sheet label={p("page.usage")} columns={columns(p(`use.split.${split}`), cost)} sorts={sorts} rows={ordered(rows, split).map((i) => ({ id: i.id, cells: [named(i), ...numbers(spent([i]))], is: values(split === "day" ? i.value! : named(i), spent([i])), short: { name: named(i), says: callsOf(i) } }))} />}</SplitBy>
          </Box>
          {apart}
          <Prices />
        </>;
        const sums = <>
          <Sum name="cost" title={cost} of={<Cost of={sum} alone />} wrong={sum.unpriced + sum.untold > 0 && <Lacks />} says={[sum.unpriced + sum.untold > 0 && p("use.notWhole")]} />
          <Sum name="tokens" title={p("use.tokens")} of={told(tokensOf(sum))} wrong={sum.untold > 0 && <Lacks />} says={[!!sum.input && sum.cached !== null && p("use.cachedShare", { share: part(sum.cached, sum.input) }), sum.untold > 0 && pn("use.untold", sum.untold), p("use.token")]} />
          <Sum name="calls" title={p("use.calls")} of={counted(sum.calls)} wrong={sum.failed > 0 && <Is mood="soft" mark={TriangleAlert}>{pn("use.failed", sum.failed)}</Is>} says={[sum.failed > 0 && pn("use.failed", sum.failed)]} />
        </>;
        if (phone) return <InShort value={true}><div aria-busy={days.isPlaceholderData}><div className="cp-tiles">{sums}</div><div className="cp-folds">{cards}</div></div></InShort>;
        return (
          <div className="cp-dash" aria-busy={days.isPlaceholderData || read.isPlaceholderData}>
            <div className="cp-figures">{sums}<p className="small soft">{p("dash.outside")}</p></div>
            {cards}
          </div>
        );
      }}</Shown>
    </>
  );
}

/** Which model took how much of the tokens. It is read once it is to be seen, and so is the month split. */
const ByModel = ({ month }: { month: string }) => <Shown read={whole(useQuery(panel.usage(month, "model")))} what={p("read.usage")} high={260}>{({ items }) => <WentTo items={items} by="model" most={8} said />}</Shown>;
const SplitBy = ({ month, split, children }: { month: string; split: Split; children: (rows: UsageItem[]) => ReactNode }) => <Shown read={whole(useQuery(panel.usage(month, split)))} what={p("read.usage")} high={220}>{({ items }) => children(items)}</Shown>;
const callsOf = (i: UsageItem) => pn("did.calls", i.calls, { count: counted(i.calls) });

/** What each row of the table has, whatever it is split by. */
const columns = (name: string, cost: string) => [{ name, by: "name" }, ...([["calls", p("use.calls")], ["in", p("use.in")], ["cached", p("use.cached")], ["out", p("use.out")], ["cost", cost]] as const).map(([by, name]) => ({ name, by, number: true }))];
/** What they are put in order by. Costs in more than one currency are not compared. */
const values = (name: string, s: Spent) => ({ name, calls: s.calls, in: s.input, cached: s.cached, out: s.output, cost: s.cost.length === 1 ? s.cost[0]!.amount : null });
const inGroups = (items: UsageItem[]) => items.filter((i) => i.value !== null);
/** What belongs to units. The one sum that does not has a place of its own, and that it is still missing is said there. */
const whole = ({ data, error, dataUpdatedAt }: { data?: { payload: { items: UsageItem[] } | null } | undefined; error: unknown; dataUpdatedAt: number }) => ({ data: data && { payload: data.payload && { items: inGroups(data.payload.items), complete: true } }, error, dataUpdatedAt });
const ordered = (items: UsageItem[], split: Split) => [...items].sort((a, b) => (split === "day" ? b.value!.localeCompare(a.value!) : b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens));
const numbers = (s: Spent) => [<>{counted(s.calls)}{s.untold > 0 && s.untold < s.calls && <span className="small soft">{` ${pn("use.without", s.untold)}`}</span>}</>, told(s.input), told(s.cached), told(s.output), <Cost of={s} />];

/** `wrong`: what of it is said beside the number also where the rest is a tap away. */
const Sum = ({ name, title, of, wrong, says }: { name: string; title: string; of: ReactNode; wrong: ReactNode; says: (string | false)[] }) => { const id = useId(), number = <p className="cp-figure">{of}</p>, more = says.map((s) => s && <p key={s} className="small soft">{s}</p>); return useContext(InShort) ? <Tile name={name} title={title} wrong={wrong} of={<>{number}{more}</>}>{number}</Tile> : <section aria-labelledby={id}><h2 id={id}>{title}</h2>{number}{more}</section>; };
