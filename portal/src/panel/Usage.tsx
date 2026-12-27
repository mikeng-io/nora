import { useQuery } from "@tanstack/react-query";
import { panel, SPLITS, type Spent, type Split, type UsageItem } from "../api/panel";
import { useId, useState, type ReactNode } from "react";
import { t } from "../i18n";
import { nowMs } from "../now";
import { OneOf } from "../shell/OneOf";
import { calendarDay, dateOfDay, dayOfDate, onDay, writer, writtenDay } from "../time";
import { Box, Shown } from "./dash";
import { DaysTaken } from "./DaysTaken";
import { Choice, Cost, counted, Head, jobName, part, Sheet, tokensOf, told } from "./parts";
import { WentTo } from "./Overview";
import { monthsTo, spent } from "./used";
import { p, pn } from "./words";

const monthName = writer({ month: "long", year: "numeric" });
/** For how many months back there is one to choose. She keeps them for 400 days. */
const BACK = 13;

/** What her model calls took in a month, split one way at a time. */
export function UsagePage() {
  const months = monthsTo(calendarDay(nowMs()), BACK), [month, setMonth] = useState(months[0]!), [split, setSplit] = useState<Split>("job"), [by, setBy] = useState<"tokens" | "cost">("cost");
  const days = useQuery(panel.usage(month, "day")), read = useQuery(panel.usage(month, split)), byModel = useQuery(panel.usage(month, "model"));
  const named = ({ value, name }: UsageItem) => (split === "job" ? jobName(value!) : split === "day" ? writtenDay(value!, true) : split === "unit" ? (name ?? t("room.unnamed")) : value!);
  const items = whole(days), inside = whole(read);
  return (
    <>
      <Head title={p("page.usage")} lede={p("lede.usage")}><Choice label={p("use.month")} value={month} onChoose={setMonth} items={months.map((m) => ({ value: m, label: monthName().format(onDay(dayOfDate(`${m}-15`))) }))} /></Head>
      <Shown read={items} what={p("read.usage")} high={420} none={p("use.none")}>{({ items: each }) => {
        const all = spent(each), outside = days.data?.payload?.items.filter((i) => i.value === null) ?? [], first = dayOfDate(`${month}-01`), last = Math.min(calendarDay(nowMs()), ...Array.from({ length: 4 }, (_, i) => first + 28 + i).filter((d) => !dateOfDay(d).startsWith(month)).map((d) => d - 1));
        const cost = p(all.listed ? "use.costListed" : "use.cost");
        const columns = (name: string) => [{ name }, ...[p("use.calls"), p("use.in"), p("use.cached"), p("use.out"), cost].map((c) => ({ name: c, number: true }))];
        return (
          <div className="cp-dash" aria-busy={days.isPlaceholderData || read.isPlaceholderData}>
            <div className="cp-figures">
              <Sum title={cost} of={<Cost of={all} alone />} says={[all.unpriced + all.untold > 0 && p("use.notWhole")]} />
              <Sum title={p("use.tokens")} of={told(tokensOf(all))} says={[!!all.input && all.cached !== null && p("use.cachedShare", { share: part(all.cached, all.input) }), all.untold > 0 && pn("use.untold", all.untold), p("use.token")]} />
              <Sum title={p("use.calls")} of={counted(all.calls)} says={[all.failed > 0 && pn("use.failed", all.failed)]} />
              <p className="small soft">{p("dash.outside")}</p>
            </div>
            <Box size={8} title={p("use.perDayOf")} beside={<OneOf label={p("dash.shows")} value={by} onChoose={setBy} items={(["cost", "tokens"] as const).map((s) => ({ value: s, label: p(`dash.by.${s}`) }))} />}>
              <DaysTaken said high={260} by={by} days={Array.from({ length: last - first + 1 }, (_, i) => { const day = dateOfDay(first + i); return { day, spent: spent(each.filter((x) => x.value === day)) }; })} />
            </Box>
            <Box size={4} title={p("dash.by.model")} note={p("use.tokens")}><Shown read={whole(byModel)} what={p("read.usage")} high={260}>{({ items }) => <WentTo items={items} by="model" most={8} said />}</Shown></Box>
            <Box size={12} title={p("use.split")} beside={<OneOf label={p("use.split")} value={split} onChoose={setSplit} items={SPLITS.map((s) => ({ value: s, label: p(`use.split.${s}`) }))} />}>
              <Shown read={inside} what={p("read.usage")} high={220}>{({ items: rows }) => <Sheet label={p("page.usage")} columns={columns(p(`use.split.${split}`))} rows={ordered(rows, split).map((i) => ({ id: i.id, cells: [named(i), ...numbers(spent([i]))] }))} />}</Shown>
            </Box>
            <Box size={12} title={p("use.private")} note={p(outside.length ? "use.privateNote" : days.data?.payload?.complete ? "use.privateNone" : "use.privateLater")}>
              {outside.length > 0 && <Sheet label={p("use.private")} columns={columns(p("use.month"))} rows={outside.map((i) => ({ id: i.id, cells: [p("use.outside"), ...numbers(spent([i]))] }))} />}
            </Box>
            <p className="cp-price small soft">{p("use.priceNote")}</p>
          </div>
        );
      }}</Shown>
    </>
  );
}

/** What belongs to units. The one sum that does not has a place of its own, and that it is still missing is said there. */
const whole = ({ data, error, dataUpdatedAt }: { data?: { payload: { items: UsageItem[] } | null } | undefined; error: unknown; dataUpdatedAt: number }) => ({ data: data && { payload: data.payload && { items: data.payload.items.filter((i) => i.value !== null), complete: true } }, error, dataUpdatedAt });
const ordered = (items: UsageItem[], split: Split) => [...items].sort((a, b) => (split === "day" ? b.value!.localeCompare(a.value!) : b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens));
const numbers = (s: Spent) => [<>{counted(s.calls)}{s.untold > 0 && s.untold < s.calls && <span className="small soft">{` ${pn("use.without", s.untold)}`}</span>}</>, told(s.input), told(s.cached), told(s.output), <Cost of={s} />];

const Sum = ({ title, of, says }: { title: string; of: ReactNode; says: (string | false)[] }) => { const id = useId(); return <section aria-labelledby={id}><h2 id={id}>{title}</h2><p className="cp-figure">{of}</p>{says.map((s) => s && <p key={s} className="small soft">{s}</p>)}</section>; };
