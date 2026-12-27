import { useQueries } from "@tanstack/react-query";
import { panel, type Spent, type UsageItem } from "../api/panel";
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
export const monthOf = (day: number) => dateOfDay(day).slice(0, 7);
/** The month of `day` and so many before it, the newest first. */
export const monthsTo = (day: number, count: number) => Array.from({ length: count }).reduce<string[]>((all) => [...all, monthOf(all.length ? dayOfDate(`${all.at(-1)}-01`) - 1 : day)], []);

export type Used = { day: string; spent: Spent };
/** What each of the last days took, oldest first, a day on which nothing was used among them. Usage is told by the month, so every month they reach into is read. */
export function useDays(count: number) {
  const today = calendarDay(nowMs()), from = today - count + 1, months = monthsTo(today, 3).filter((m) => m >= monthOf(from));
  return useQueries({
    queries: months.map((month) => panel.usage(month, "day")),
    combine: (reads) => {
      const all = reads.flatMap((r) => r.data?.payload?.items ?? []), whole = reads.every((r) => r.data);
      const items = Array.from({ length: count }, (_, i): Used => { const day = dateOfDay(from + i); return { day, spent: spent(all.filter((x) => x.value === day)) }; });
      return { data: whole ? { payload: { items: items.some((d) => d.spent.calls) ? items : [], complete: true } } : undefined, error: reads.find((r) => r.error)?.error ?? null, dataUpdatedAt: Math.min(...reads.map((r) => r.dataUpdatedAt)) };
    },
  });
}

/** What some days took together. What is not known is left out of a sum, and counted beside it. */
export const together = (days: Used[]): Spent => days.map((d) => d.spent).reduce((a, b) => ({
  calls: a.calls + b.calls, failed: a.failed + b.failed, untold: a.untold + b.untold, unpriced: a.unpriced + b.unpriced, listed: a.listed && b.listed, input: plus(a.input, b.input), cached: plus(a.cached, b.cached), output: plus(a.output, b.output),
  cost: [...new Set([...a.cost, ...b.cost].map((c) => c.currency))].map((currency) => ({ currency, amount: [...a.cost, ...b.cost].reduce((n, c) => n + (c.currency === currency ? c.amount : 0), 0) })),
}));
const plus = (a: number | null, b: number | null) => (a === null || b === null ? (a ?? b) : a + b);
