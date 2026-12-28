import { useQuery } from "@tanstack/react-query";
import { panel, SPLITS, type Spent, type Split, type UsageItem } from "../api/panel";
import { useId, type ReactNode } from "react";
import { t } from "../i18n";
import { nowMs } from "../now";
import { OneOf } from "../shell/OneOf";
import { calendarDay, dateOfDay, dayOfDate, onDay, writer, writtenDay } from "../time";
import { Box, Shown } from "./dash";
import { DaysTaken } from "./DaysTaken";
import { Choice, Cost, counted, Head, jobName, part, tokensOf, told } from "./parts";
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
  const days = useQuery(panel.usage(month, "day")), read = useQuery(panel.usage(month, split)), byModel = useQuery(panel.usage(month, "model"));
  const named = ({ value, name }: UsageItem) => (split === "job" ? jobName(value!) : split === "day" ? writtenDay(value!, true) : split === "unit" ? (name ?? t("room.unnamed")) : value!);
  const sorts = useSorts(byOf(columns(p(`use.split.${split}`), "")));
  // Of a month in which nothing was used but in private rooms there is something to tell all the same.
  const inside = whole(read);
  return (
    <>
      <Head title={p("page.usage")} lede={p("lede.usage")}><Choice label={p("use.month")} value={month} onChoose={(to) => show({ month: to === months[0] ? undefined : to })} items={months.map((m) => ({ value: m, label: monthName().format(onDay(dayOfDate(`${m}-15`))) }))} /></Head>
      <Shown read={{ ...days, data: days.data && { payload: days.data.payload && { ...days.data.payload, complete: true } } }} what={p("read.usage")} high={420} none={<NotYet>{p("use.none")}</NotYet>}>{({ items: all }) => {
        const each = inGroups(all), sum = spent(each), outside = all.filter((i) => i.value === null), first = dayOfDate(`${month}-01`), last = Math.min(calendarDay(nowMs()), ...Array.from({ length: 4 }, (_, i) => first + 28 + i).filter((d) => !dateOfDay(d).startsWith(month)).map((d) => d - 1));
        const costOf = ({ listed }: Spent) => p(listed ? "use.costListed" : "use.cost"), cost = costOf(sum);
        const apart = (
          <Box size={12} title={p("use.private")} note={p(outside.length ? "use.privateNote" : days.data?.payload?.complete ? "use.privateNone" : "use.privateLater")}>
            {outside.length > 0 && <Sheet label={p("use.private")} columns={columns(p("use.month"), costOf(spent(outside)))} rows={outside.map((i) => ({ id: i.id, cells: [p("use.outside"), ...numbers(spent([i]))] }))} />}
          </Box>
        );
        if (!each.length) return <><p className="soft" role="status">{p("use.noGroup")}</p><div className="cp-dash cp-apart">{apart}</div></>;
        return (
          <div className="cp-dash" aria-busy={days.isPlaceholderData || read.isPlaceholderData}>
            <div className="cp-figures">
              <Sum title={cost} of={<Cost of={sum} alone />} says={[sum.unpriced + sum.untold > 0 && p("use.notWhole")]} />
              <Sum title={p("use.tokens")} of={told(tokensOf(sum))} says={[!!sum.input && sum.cached !== null && p("use.cachedShare", { share: part(sum.cached, sum.input) }), sum.untold > 0 && pn("use.untold", sum.untold), p("use.token")]} />
              <Sum title={p("use.calls")} of={counted(sum.calls)} says={[sum.failed > 0 && pn("use.failed", sum.failed)]} />
              <p className="small soft">{p("dash.outside")}</p>
            </div>
            <Box size={8} title={p("use.perDayOf")} beside={<OneOf label={p("dash.shows")} value={by} onChoose={(to) => show({ show: to === "cost" ? undefined : to })} items={(["cost", "tokens"] as const).map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
              <DaysTaken said high={260} by={by} days={Array.from({ length: last - first + 1 }, (_, i) => { const day = dateOfDay(first + i); return { day, spent: spent(each.filter((x) => x.value === day)) }; })} />
            </Box>
            <Box size={4} title={p("dash.by.model")} note={p("use.tokens")}><Shown read={whole(byModel)} what={p("read.usage")} high={260}>{({ items }) => <WentTo items={items} by="model" most={8} said />}</Shown></Box>
            <Box size={12} title={p("use.split")} beside={<OneOf label={p("use.split")} value={split} onChoose={(to) => show({ split: to === "job" ? undefined : to })} items={SPLITS.map((s) => ({ value: s, label: p(`use.split.${s}`) }))} />}>
              <Shown read={inside} what={p("read.usage")} high={220}>{({ items: rows }) => <Sheet label={p("page.usage")} columns={columns(p(`use.split.${split}`), cost)} sorts={sorts} rows={ordered(rows, split).map((i) => ({ id: i.id, cells: [named(i), ...numbers(spent([i]))], is: values(split === "day" ? i.value! : named(i), spent([i])) }))} />}</Shown>
            </Box>
            {apart}
            <Prices />
          </div>
        );
      }}</Shown>
    </>
  );
}

/** What each row of the table has, whatever it is split by. */
const columns = (name: string, cost: string) => [{ name, by: "name" }, ...([["calls", p("use.calls")], ["in", p("use.in")], ["cached", p("use.cached")], ["out", p("use.out")], ["cost", cost]] as const).map(([by, name]) => ({ name, by, number: true }))];
/** What they are put in order by. Costs in more than one currency are not compared. */
const values = (name: string, s: Spent) => ({ name, calls: s.calls, in: s.input, cached: s.cached, out: s.output, cost: s.cost.length === 1 ? s.cost[0]!.amount : null });
const inGroups = (items: UsageItem[]) => items.filter((i) => i.value !== null);
/** What belongs to units. The one sum that does not has a place of its own, and that it is still missing is said there. */
const whole = ({ data, error, dataUpdatedAt }: { data?: { payload: { items: UsageItem[] } | null } | undefined; error: unknown; dataUpdatedAt: number }) => ({ data: data && { payload: data.payload && { items: inGroups(data.payload.items), complete: true } }, error, dataUpdatedAt });
const ordered = (items: UsageItem[], split: Split) => [...items].sort((a, b) => (split === "day" ? b.value!.localeCompare(a.value!) : b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens));
const numbers = (s: Spent) => [<>{counted(s.calls)}{s.untold > 0 && s.untold < s.calls && <span className="small soft">{` ${pn("use.without", s.untold)}`}</span>}</>, told(s.input), told(s.cached), told(s.output), <Cost of={s} />];

const Sum = ({ title, of, says }: { title: string; of: ReactNode; says: (string | false)[] }) => { const id = useId(); return <section aria-labelledby={id}><h2 id={id}>{title}</h2><p className="cp-figure">{of}</p>{says.map((s) => s && <p key={s} className="small soft">{s}</p>)}</section>; };
