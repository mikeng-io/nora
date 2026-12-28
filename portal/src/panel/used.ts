import { useQuery } from "@tanstack/react-query";
import { panel, type Length, type PassWhole, type Spent, type UsageItem } from "../api/panel";
import { nowMs } from "../now";
import { calendarDay, dateOfDay, dayOfDate } from "../time";

/** What some calls took, in the words of the page: where no provider told anything the tokens are not known, and not none. */
export function spent(items: UsageItem[]): Spent {
  const sum = (what: "calls" | "failed_calls" | "input_tokens" | "cached_tokens" | "output_tokens" | "calls_without_tokens" | "calls_without_price") => items.reduce((n, i) => n + i[what], 0);
  const calls = sum("calls"), untold = sum("calls_without_tokens"), known = calls > untold, cost = new Map<string, number>();
  for (const { currency, amount } of items.flatMap((i) => i.costs)) cost.set(currency, (cost.get(currency) ?? 0) + Number(amount));
  return {
    calls, failed: sum("failed_calls"), untold, unpriced: sum("calls_without_price"), cost: [...cost].map(([currency, amount]) => ({ currency, amount })),
    input: known ? sum("input_tokens") : null, cached: known ? sum("cached_tokens") : null, output: known ? sum("output_tokens") : null, listed: items.every((i) => i.costs.every((c) => c.list_price)),
  };
}
/** What one pass took, as its own calls tell it. */
export function spentOn({ calls, costs, calls_without_price, calls_without_tokens: untold }: PassWhole): Spent {
  const of = (what: "input_tokens" | "cached_tokens" | "output_tokens") => calls.map((c) => c[what]).reduce(plus, null);
  return { calls: calls.length, failed: calls.filter((c) => c.outcome !== "ok").length, untold, unpriced: calls_without_price, input: of("input_tokens"), cached: of("cached_tokens"), output: of("output_tokens"), cost: costs.map(({ currency, amount }) => ({ currency, amount: Number(amount) })), listed: costs.every((c) => c.list_price) };
}
const monthOf = (day: number) => dateOfDay(day).slice(0, 7);
/** The month of `day` and so many before it, the newest first. */
export const monthsTo = (day: number, count: number) => Array.from({ length: count }).reduce<string[]>((all) => [...all, monthOf(all.length ? dayOfDate(`${all.at(-1)}-01`) - 1 : day)], []);

export type Used = { day: string; spent: Spent };
/** What each of the last days took and each of as many before them, oldest first, a day on which nothing was used among them. */
export function useDays(length: Length) {
  const { data, error, isFetched, dataUpdatedAt } = useQuery(panel.usage(length, "day")), items = data?.payload?.items ?? [], today = calendarDay(nowMs());
  const days = Array.from({ length: 2 * length }, (_, i): Used => { const day = dateOfDay(today - 2 * length + 1 + i); return { day, spent: spent(items.filter((x) => x.value === day)) }; });
  return { data: data && { payload: { items: items.length ? days : [], complete: true } }, error, isFetched, dataUpdatedAt };
}

/** What some days took together. What is not known is left out of a sum, and counted beside it. */
export const together = (days: Used[]): Spent => (days.length ? days.map((d) => d.spent) : [spent([])]).reduce((a, b) => ({
  calls: a.calls + b.calls, failed: a.failed + b.failed, untold: a.untold + b.untold, unpriced: a.unpriced + b.unpriced, listed: a.listed && b.listed, input: plus(a.input, b.input), cached: plus(a.cached, b.cached), output: plus(a.output, b.output),
  cost: [...new Set([...a.cost, ...b.cost].map((c) => c.currency))].map((currency) => ({ currency, amount: [...a.cost, ...b.cost].reduce((n, c) => n + (c.currency === currency ? c.amount : 0), 0) })),
}));
function plus(a: number | null, b: number | null) { return a === null || b === null ? (a ?? b) : a + b; }

/** Whether what is shown of a sum leaves something out: calls of which the provider told nothing, or that have no price. Where nothing of it is known, that is said in its place. */
export const incomplete = ({ calls, untold, unpriced, cost }: Spent) => (untold > 0 && untold < calls) || (cost.length > 0 && unpriced + untold > 0);
/** What it cost as one amount, where it was one currency. */
export const amountOf = ({ cost }: Spent) => (cost.length === 1 ? cost[0]! : null);
/** Whether so many calls are left out of a cost, a tenth or more, that it is only the least that was spent. */
export const muchMissing = ({ calls, untold, unpriced }: Spent) => (unpriced + untold) * 10 >= calls;
const lengthOf = (date: string) => new Date(Date.UTC(Number(date.slice(0, 4)), Number(date.slice(5, 7)), 0)).getUTCDate();
/** How much more a month cost than the one before it, as a part of that: of two whole months by what a day of each cost, or of the days of each before the day `upTo` of its month. Null where the two can't be held against each other, and then nothing is said of it. */
export function against(mine: UsageItem[], before: UsageItem[], upTo: number | null): number | null {
  const on = (i: UsageItem) => Number(i.value!.slice(8)), cut = (items: UsageItem[]) => spent(upTo === null ? items : items.filter((i) => on(i) < upTo));
  // ponytail: a month recorded from its third day on only, or with a tenth of its calls left out of the cost, is not compared.
  if (!mine.length || !before.length || Math.min(...before.map(on)) > 2) return null;
  // Days that the earlier month never had are held against nothing.
  if (upTo !== null && upTo - 1 > lengthOf(before[0]!.value!)) return null;
  const sums = [cut(mine), cut(before)], [a, b] = sums.map(amountOf);
  const perDay = upTo === null ? lengthOf(before[0]!.value!) / lengthOf(mine[0]!.value!) : 1;
  return !a || !b || a.currency !== b.currency || !b.amount || sums.some(muchMissing) ? null : (a.amount / b.amount) * perDay - 1;
}
