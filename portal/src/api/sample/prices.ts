// What the models of the sample's Nora cost: what their makers list, and what is set for her instead while the page is open.
import { nowMs } from "../../now";
import { calendarDay } from "../../time";
import type { Price, Rates, SetPrice, SetRates, UnsetPrice } from "../panel";
import type { Whole } from "../proposed";
import { people } from "./common";
import { record } from "./record";

const usd = (input: string, cached: string, output: string): Rates => ({ currency: "USD", input, cached, output });
const LISTED: Record<string, Rates | null> = { "hearer/2": usd("0.2", "0.2", "0.2"), "looker-1": null, "talker-large": usd("1.1", "0.11", "4.4"), "thinker-small": usd("0.3", "0.03", "1.2") };
/** What was set for a model, the latest first. */
const own = new Map<string, Price["own"]>();
const from = ({ since }: Price["own"][number]) => (since ? Date.parse(since) : -Infinity);
let turn = 0;

export const prices = (): Whole<Price> => ({
  complete: true,
  items: Object.entries(LISTED).map(([id, listed]) => {
    const all = own.get(id) ?? [], set = all.find((x) => from(x) <= nowMs());
    return { id, listed, price: set?.price ?? listed, list_price: set ? false : listed ? true : null, own: all, set_as: id, revision: `${id}/${turn}` };
  }),
});
/** What the calls of one day are told by, and whether that is the maker's list. */
export function rateOn(model: string, day: number): { price: Rates; listed: boolean } | null {
  const listed = LISTED[model] ?? null, set = (own.get(model) ?? []).find((x) => !x.since || calendarDay(from(x)) <= day);
  if (set) return { price: set.price, listed: false };
  return listed && { price: listed, listed: true };
}
const told = (one: Price["own"][number] | undefined): SetRates | null => (one ? { ...one.price, since: one.since } : null);
/** A number as Nora keeps it: "1.50" is 1.5. */
const plain = (n: string) => n.replace(/^0+(?=\d)/, "").replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
export function changePrice(op: SetPrice | UnsetPrice) {
  const now = prices().items.find((p) => p.id === op.subject);
  if (!now || (op.kind === "unset_price" && !now.own.length)) return { reason: "no_such_price" };
  if (now.revision !== op.revision) return { reason: "stale_revision", revision: now.revision };
  turn++;
  const at = new Date(nowMs()).toISOString(), before = now.own.find((x) => from(x) <= nowMs());
  if (op.kind === "set_price") own.set(op.subject, [{ price: { ...op.price, input: plain(op.price.input), cached: plain(op.price.cached), output: plain(op.price.output) }, since: op.applies === "every_call" ? null : at, set_at: at, set_by: people.you }, ...(op.applies === "every_call" ? [] : now.own.filter((x) => from(x) < nowMs()))]);
  else own.delete(op.subject);
  record("price", op.subject, { before: told(before), after: told(own.get(op.subject)?.[0]) });
  return { reason: null };
}
