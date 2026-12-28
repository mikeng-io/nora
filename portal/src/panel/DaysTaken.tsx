import { nowMs } from "../now";
import { BRITISH, calendarDay, dayOfDate, onDay, writer, writtenDay } from "../time";
import type { Row } from "./charts";
import { Bars } from "./dash";
import { counted, few, money, moneyAt, tokensOf } from "./parts";
import { together, type Used } from "./used";
import { p, pn } from "./words";

const short = writer({ day: "numeric", month: "short" }, BRITISH);
/** A day as a chart names it: in short below it, and whole beside the pointer. Today is not over, and says so. */
export const named = (day: string) => { const now = dayOfDate(day) === calendarDay(nowMs()); return { label: now ? p("dash.now") : short().format(onDay(dayOfDate(day))), long: now ? p("dash.today") : writtenDay(day, true), sofar: now }; };

/** Which of some days are named below them: about five, evenly from the last one back, so that today is among them. */
export const evenly = (rows: Row[]) => rows.filter((_, i) => (rows.length - 1 - i) % Math.ceil(rows.length / 5) === 0).map((r) => r.label);

/** Days by their tokens or their cost, with what is missing said below. */
export function DaysTaken({ days, by, high, said = false }: { days: Used[]; by: "tokens" | "cost"; high: number; /** That what is missing stands on the page already. */ said?: boolean }) {
  // Before the first of them on which anything was used she may not have written it down yet, and a day of nothing would say that she had.
  const some = days.slice(Math.max(0, days.findIndex((d) => d.spent.calls))), whole = together(days), label = p(by === "cost" ? (whole.listed ? "use.costListed" : "use.cost") : "use.tokens"), same = { label, first: p("use.split.day"), high, open: true } as const;
  const [one, ...more] = whole.cost, rows = some.map(({ day, spent: s }): Row => ({ ...named(day), tokens: s.calls ? tokensOf(s) : 0, cost: s.calls ? (s.cost[0]?.amount ?? null) : 0 })), drawn = { ...same, rows, every: evenly(rows) };
  if (by === "tokens") return (
    <>
      <Bars {...drawn} say={few} exact={counted} series={[{ id: "tokens", name: label, colour: "var(--c-1)" }]} />
      {!said && whole.untold > 0 && <p className="small soft">{pn("use.untold", whole.untold)}</p>}
    </>
  );
  if (!one || more.length) return <p className="soft">{p(one ? "use.currencies" : "use.nothingPriced")}</p>;
  return (
    <>
      <Bars {...drawn} broken say={(n) => money(n, one.currency)} axis={(n, step) => moneyAt(n, one.currency, step)} series={[{ id: "cost", name: label, colour: "var(--c-1)" }]} />
      {!said && whole.unpriced + whole.untold > 0 && <p className="small soft">{p("use.notWhole")}</p>}
    </>
  );
}
