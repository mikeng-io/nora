import { BRITISH, dayOfDate, onDay, writer, writtenDay } from "../time";
import type { Row } from "./charts";
import { Bars } from "./dash";
import { counted, few, money } from "./parts";
import { together, type Used } from "./used";
import { p, pn } from "./words";

const short = writer({ day: "numeric", month: "short" }, BRITISH);
/** A day as a chart names it: in short below it, and whole beside the pointer. */
export const named = (day: string) => ({ label: short().format(onDay(dayOfDate(day))), long: writtenDay(day, true) });

/** Days by their tokens or their cost, with what is missing said below. */
export function DaysTaken({ days, by, high }: { days: Used[]; by: "tokens" | "cost"; high: number }) {
  const whole = together(days), label = p(by === "cost" ? (whole.listed ? "use.costListed" : "use.cost") : "use.tokens"), same = { label, first: p("use.split.day"), high, open: true } as const;
  if (by === "tokens") return (
    <>
      <Bars {...same} rows={days.map(({ day, spent: s }): Row => ({ ...named(day), fresh: s.calls ? s.input === null ? null : s.input - (s.cached ?? 0) : 0, cached: s.calls ? s.cached : 0, out: s.calls ? s.output : 0 }))} say={few} exact={counted}
        series={[{ id: "cached", name: p("use.cached"), colour: "var(--c-2)" }, { id: "fresh", name: p("use.fresh"), colour: "var(--c-1)" }, { id: "out", name: p("use.out"), colour: "var(--c-3)" }]} />
      {whole.untold > 0 && <p className="small soft">{pn("use.untold", whole.untold)}</p>}
    </>
  );
  const [one, ...more] = whole.cost;
  if (!one || more.length) return <p className="soft">{p(one ? "use.currencies" : "use.nothingPriced")}</p>;
  return (
    <>
      <Bars {...same} broken rows={days.map(({ day, spent: s }): Row => ({ ...named(day), cost: s.calls ? (s.cost[0]?.amount ?? null) : 0 }))} say={(n) => money(n, one.currency)} series={[{ id: "cost", name: label, colour: "var(--c-1)" }]} />
      {whole.unpriced > 0 && <p className="small soft">{p("use.notWhole")}</p>}
    </>
  );
}
