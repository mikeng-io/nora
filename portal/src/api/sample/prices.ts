// What the models of the sample's Nora cost: what their makers list, and what is set for her instead while the page is open.
import { nowMs } from "../../now";
import { calendarDay } from "../../time";
import type { Price, Rates, SetPrice, UnsetPrice } from "../panel";
import type { Whole } from "../proposed";
import { people } from "./common";
import { record } from "./record";

const usd = (input: string, cached: string, output: string): Rates => ({ currency: "USD", input, cached, output });
const LISTED: Record<string, Rates | null> = { "hearer-2": usd("0.2", "0.2", "0.2"), "looker-1": null, "talker-large": usd("1.1", "0.11", "4.4"), "thinker-small": usd("0.3", "0.03", "1.2") };
const own = new Map<string, { price: Rates; valid_from: string | null; at: string }>();
let turn = 0;

export const prices = (): Whole<Price> => ({
  complete: true,
  items: Object.entries(LISTED).map(([id, listed]) => {
    const set = own.get(id);
    return { id, listed, price: set?.price ?? listed, source: set ? "set" : listed ? "listed" : null, changed: set ? { at: set.at, by: people.you, valid_from: set.valid_from } : null, revision: `${id}/${turn}` };
  }),
});
/** What the calls of one day are told by, and whether that is the maker's list. */
export function rateOn(model: string, day: number): { price: Rates; listed: boolean } | null {
  const set = own.get(model), listed = LISTED[model] ?? null;
  if (set && (!set.valid_from || calendarDay(Date.parse(set.valid_from)) <= day)) return { price: set.price, listed: false };
  return listed && { price: listed, listed: true };
}
const told = (rates: Rates | null | undefined) => (rates ? `${rates.input} / ${rates.cached} / ${rates.output} ${rates.currency}` : null);
export function changePrice(op: SetPrice | UnsetPrice) {
  const now = prices().items.find((p) => p.id === op.subject);
  if (!now) return { reason: "no_such_resource" };
  if (now.revision !== op.revision) return { reason: "stale_revision" };
  turn++;
  if (op.kind === "set_price") own.set(op.subject, { price: op.price, valid_from: op.valid_from, at: new Date(nowMs()).toISOString() });
  else own.delete(op.subject);
  record("price", op.subject, { name: op.subject, before: told(now.price), after: op.kind === "set_price" ? told(op.price) : null });
  return { reason: null };
}
