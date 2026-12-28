// The sample's Nora as the control panel tells of her: invented models, numbers and changes, and no words of anybody (see ../panel.ts).
import { nowMs } from "../../now";
import { calendarDay, dateOfDay, dayOfDate, onDay } from "../../time";
import { DID, toPass, type Act, type Changed, type Counts, type Instance, type Length, type Narrowed, type PassCounts, type PassItem, type PassWhole, type Use, type Span, type Split, type UsageItem } from "../panel";
import type { Whole } from "../proposed";
import { prices as allPrices, rateOn } from "./prices";
import { changesMade, GROUPS } from "./record";
import { sampleState } from "./state";

export { steps } from "./begin";
export { connections } from "./connections";
/** What else runs where the sample's Nora does. */
export const instances = (): Whole<Instance> => ({ items: [{ id: "fern", name: "Fern", url: "https://fern.example/" }], complete: true });
export const prices = (): ReturnType<typeof allPrices> => (sampleState.anew ? { complete: true, items: [] } : allPrices());
export { layers, settings } from "./settings";

const HOUR = 3_600_000, MINUTE = 60_000;

/* what she did and who changed what */

/** Her tools by the names that they have in her code, with what each is about and whether it looks something up or changes something. */
const TOOLS: Record<string, [kind: NonNullable<Use["kind"]>, does: Use["does"]]> = {
  graph_search: ["memory", "looks"], graph_read: ["memory", "looks"], place_read: ["places", "looks"], web_fetch: ["web", "looks"], route_search: ["places", "looks"],
  web_search: ["web", "looks"], document_read: ["documents", "looks"], document_revise: ["documents", "changes"], music_read: ["music", "looks"], message_send: ["chat", "changes"],
};
/** What one pass was: its tools are told in the order in which they were used, each as often as it was. */
type Told = Omit<PassItem, "id" | "began_at" | "unit" | "unit_name" | "trace_id" | "kind" | "tools" | "looks"> & { uses: string[] };
const KIND = { called: "answer", proactive: "own", wake: "reflection", review: "reflection" } as const;
const answer = (seconds: number, input: number, uses: string[], more: Partial<Told> = {}): Told => ({
  occasion: "called", rule: null, outcome: "done", seconds, uses: [...uses, "message_send"], sent: "arrived", models: [{ name: "talker-large", served_model: "talker-large-1209", calls: uses.length + 1, input_tokens: input, output_tokens: 90 + uses.length * 130 }],
  took_up: [{ kind: "message", count: 1 }], kept: { claims: 0, intentions: 0 }, reason: null, taken_up_again: null, ...more,
});
const reflects = (seconds: number, input: number, more: Partial<Told> = {}): Told => ({
  occasion: "wake", rule: "quiet", outcome: "done", seconds, uses: ["graph_search", "graph_read", "graph_read"], sent: null, models: [{ name: "thinker-small", served_model: "thinker-small", calls: 6, input_tokens: input, output_tokens: 4_200 }],
  took_up: [{ kind: "message", count: 14 }, { kind: "file", count: 2 }], kept: { claims: 6, intentions: 1 }, reason: null, taken_up_again: null, ...more,
});
/** What one day of hers looks like: how many minutes before the end of it, in which group, and what. */
const DAY: [number, keyof typeof GROUPS, Told | Act["act"]][] = [
  [18, "friends", answer(6.2, 14_100, ["place_read"])],
  [30, "friends", reflects(48, 188_000)],
  [94, "books", answer(3.8, 9_400, [])],
  [131, "friends", "document_revised"],
  [133, "friends", answer(21, 38_600, ["document_revise", "route_search"], { sent: "partly", took_up: [{ kind: "message", count: 3 }] })],
  [172, "friends", answer(2.1, 9_800, [], { outcome: "silent", sent: null, uses: [] })],
  [196, "friends", reflects(31, 74_000, { uses: ["graph_search", "graph_read"], took_up: [{ kind: "message", count: 12 }, { kind: "post", count: 1 }], kept: { claims: 3, intentions: 0 } })],
  // A release replaced her container while the third call was under way. What had come in was taken up by the one after it.
  [204, "friends", reflects(41, 61_000, { outcome: "failed", reason: "restarted", uses: ["graph_read", "graph_read", "graph_read", "graph_read"], took_up: [{ kind: "message", count: 12 }, { kind: "post", count: 1 }], kept: { claims: 0, intentions: 0 }, models: [{ name: "thinker-small", served_model: "thinker-small", calls: 3, input_tokens: null, output_tokens: null }] })],
  [240, "books", reflects(39, 121_000, { occasion: "review", rule: null, took_up: [{ kind: "due", count: 9 }], kept: { claims: 0, intentions: 0 } })],
  [305, "friends", { ...answer(7.4, 12_900, ["web_fetch"], { took_up: [{ kind: "due", count: 1 }] }), occasion: "proactive" }],
  [410, "books", answer(20, 11_200, ["web_search"], { outcome: "failed", reason: "provider_timeout", uses: ["web_search"], sent: null, models: [{ name: "talker-large", served_model: null, calls: 2, input_tokens: null, output_tokens: null }] })],
  [466, "friends", answer(5.1, 16_700, ["music_read"], { sent: "uncertain" })],
  [540, "friends", "liked"],
];
const DAYS = 9;
// Stable across pagination and detail reads. Wake.id and review_pass use different lengths.
const sampleId = (day: number, i: number, told: Told | Act["act"]) => {
  const hex = (day * DAY.length + i + 1).toString(16);
  if (typeof told === "string") return hex.padStart(32, "a");
  return told.occasion === "review" ? `review:${hex.padStart(32, "0")}` : `wake:${hex.padStart(64, "0")}`;
};
const did = () => Array.from({ length: sampleState.anew ? 0 : DAYS }, (_, day) => DAY.filter(([, , told], i) => day === 0 || ((i * 7 + day * 3) % 5 !== 0 && (typeof told === "string" || told.reason !== "restarted"))).map(([minutes, group, told], i) => ({ id: sampleId(day, i, told), at: new Date(nowMs() - day * 24 * HOUR - (minutes + day * 11) * MINUTE).toISOString(), group: GROUPS[group], told }))).flat().sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
/** What some tools were used for, counted by what they are about. */
const about = (uses: string[]) => { const n = new Map<PassItem["looks"][number]["kind"], number>(); for (const tool of uses) { const [kind, does] = TOOLS[tool]!; if (does === "looks") n.set(kind, (n.get(kind) ?? 0) + 1); } return [...n].map(([kind, count]) => ({ kind, count })); };
const usesOf = new Map<string, string[]>();
const passed = () => did().flatMap(({ id, at, group, told }, i, all): PassItem[] => {
  if (typeof told === "string") return [];
  const { uses, ...of } = told, later = all.slice(0, i).findLast((x) => typeof x.told !== "string" && x.group === group && x.told.occasion === "wake");
  usesOf.set(id, uses);
  return [{ ...of, kind: told.occasion && KIND[told.occasion], id, began_at: at, unit: group.id, unit_name: group.name, trace_id: id.slice(-32), tools: [...new Set(uses)], looks: about(uses), taken_up_again: told.reason === "restarted" && later ? { id: later.id, began_at: later.at } : null }];
});
const acted = () => did().flatMap(({ id, at, group, told }): Act[] => (typeof told === "string" ? [{ id, what: "act", at, kind: "act", group, outcome: "done", act: told }] : []));
const LONG = 25;
/** One page of what is left of a list, newest first. */
function narrow<T extends { id: string; at: string; kind?: string | null; group?: { id: string } | null; outcome?: string }>(all: T[], { unit, kind, outcome, date }: Narrowed, cursor: string | null) {
  const left = all.filter((d) => (!unit || d.group?.id === unit) && (!kind || d.kind === kind) && (!outcome || d.outcome === outcome) && (!date || dateOfDay(calendarDay(Date.parse(d.at))) === date));
  const from = left.findIndex((d) => d.id === cursor) + 1, items = left.slice(from, from + LONG);
  return { items, complete: true, next_cursor: from + LONG < left.length ? items.at(-1)!.id : null };
}
export const passes = (narrowed: Narrowed, cursor: string | null) => { const page = narrow(passed().map(toPass), narrowed, cursor); return { ...page, items: page.items.map((x) => x.of) }; };
export const acts = (narrowed: Narrowed, cursor: string | null) => narrow(acted(), narrowed, cursor);
/** All that is told of one: its calls one after the other, a tool between each two, and what it sent at the end. */
export function pass(id: string): PassWhole | null {
  const of = passed().find((x) => x.id === id);
  if (!of) return null;
  const began = Date.parse(of.began_at), at = (share: number) => new Date(began + of.seconds * 1_000 * share).toISOString(), day = calendarDay(began), job = of.kind === "reflection" ? "remembering" : "talking", all = of.models.reduce((n, m) => n + m.calls, 0), used = usesOf.get(id)!;
  const calls = of.models.flatMap((m) => Array.from({ length: m.calls }, (_, i): PassWhole["calls"][number] => {
    // The first of them reads the most, and each later one finds what was read before in the cache.
    const part = (whole: number | null, first: number) => (whole === null ? null : i === 0 ? whole - Math.floor((whole * (1 - first)) / Math.max(1, m.calls - 1)) * (m.calls - 1) : Math.floor((whole * (1 - first)) / (m.calls - 1))), input = part(m.input_tokens, 1 / m.calls + 0.04);
    return { at: at(i / all), job, model: m.name, served_model: m.served_model, seconds: Math.round((of.seconds / all) * 8) / 10, outcome: of.outcome !== "failed" || i < m.calls - 1 ? "ok" : of.reason === "provider_timeout" ? "timeout" : "failed", input_tokens: input, cached_tokens: input === null ? null : i ? Math.round(input * 0.8) : 0, output_tokens: part(m.output_tokens, 1 / m.calls) };
  }));
  const costs = calls.map((c) => { const rate = rateOn(c.model, day); return rate && c.input_tokens !== null ? ((c.input_tokens - c.cached_tokens!) * Number(rate.price.input) + c.cached_tokens! * Number(rate.price.cached) + c.output_tokens! * Number(rate.price.output)) / 1_000_000 : null; }), known = costs.filter((c) => c !== null), rate = calls[0] && rateOn(calls[0].model, day);
  const sent = of.sent === null ? [] : of.sent === "partly" ? ["arrived", "not_arrived"] as const : [of.sent];
  return {
    ...of, calls, uses: used.map((tool, i) => { const [kind, does] = TOOLS[tool]!; return { at: at((0.85 + (i * Math.max(1, all - 1)) / Math.max(1, used.length)) / all), tool, kind, does, state: "done", seconds: ((i * 7) % 5) / 4 + 0.3, result_size: does === "looks" ? { unit: "things", amount: ((i * 5) % 9) + 2 } : null, error: null }; }), sendings: sent.map((verdict, i) => ({ at: at(0.97 + i / 50), platform: i ? null : "telegram", verdict })),
    acts: of.tools.includes("document_revise") ? [{ at: at(0.9), act: "document", state: "done" }] : [],
    costs: rate && known.length ? [{ currency: rate.price.currency, amount: String(known.reduce((a, b) => a + b, 0)), list_price: rate.listed }] : [], calls_without_price: calls.filter((c) => !rateOn(c.model, day)).length, calls_without_tokens: calls.filter((c) => c.input_tokens === null).length,
  };
}
export const change = (id: string, told: Tells = () => true) => changesMade().find((c) => c.id === id && told(c.change)) ?? null;
type Tells = (change: Changed["change"]) => boolean;
/** Nora takes no filter for these. */
export const changed = (cursor: string | null, told: Tells = () => true) => narrow(changesMade().filter((c) => told(c.change)), {}, cursor);

/* what it took */

/** Of a usual day: which model did which job for which group, in how many calls, and with how many thousand tokens in, from the cache and out. */
const TAKES: [job: string, model: string, group: keyof typeof GROUPS, calls: number, input: number, cached: number, output: number, untold: number][] = [
  ["talking", "talker-large", "friends", 61, 254, 213, 7.2, 0], ["talking", "talker-large", "books", 26, 96, 79, 2.6, 1],
  ["remembering", "thinker-small", "friends", 118, 1_640, 1_190, 41, 0], ["remembering", "thinker-small", "books", 54, 760, 540, 18, 0],
  ["looking", "looker-1", "friends", 13, 25, 0, 3.1, 0], ["listening", "hearer/2", "friends", 4, 0, 0, 0, 4],
];
/** How busy a day was beside a usual one: more at the end of a week, and never two alike. */
const busy = (day: number) => 0.62 + ((day * 37) % 11) / 18 + ([5, 6].includes(new Date(day * 86_400_000).getUTCDay()) ? 0.45 : 0);
/** Of today only what has gone by of it. */
const much = (day: number) => busy(day) * (day === calendarDay(nowMs()) ? Math.max(0.12, (nowMs() - onDay(day)) / (24 * HOUR)) : 1);
function took([, model, , calls, input, cached, output, untold]: (typeof TAKES)[number], much: number, day: number) {
  const [i, c, o] = [input, cached, output].map((k) => Math.round(k * 1_000 * much)) as [number, number, number], all = Math.max(1, Math.round(calls * much)), none = untold >= calls, at = rateOn(model, day);
  const cost = at && !none ? { currency: at.price.currency, list_price: at.listed, amount: ((i - c) * Number(at.price.input) + c * Number(at.price.cached) + o * Number(at.price.output)) / 1_000_000 } : null;
  return { calls: all, failed_calls: Math.floor(all / 60), input_tokens: i, cached_tokens: c, output_tokens: o, calls_without_tokens: none ? all : Math.min(untold, all), calls_without_price: at ? 0 : all, cost };
}
export function usage(of: Span, grouping: Split): Whole<UsageItem> {
  const today = calendarDay(nowMs()), month = typeof of === "string" ? of : null, first = month ? dayOfDate(`${month}-01`) : 0;
  // A Nora who is new used nothing yet.
  const days = sampleState.anew ? [] : month ? Array.from({ length: 31 }, (_, i) => first + i).filter((day) => day <= today && dateOfDay(day).startsWith(month)) : Array.from({ length: grouping === "day" ? 2 * (of as Length) : (of as Length) }, (_, i) => today - i).reverse();
  const all = days.flatMap((day) => TAKES.map((take) => ({ job: take[0], model: take[1], unit: GROUPS[take[2]].id, day: dateOfDay(day), ...took(take, much(day), day) })));
  const item = (value: string | null, some: ReturnType<typeof took>[]): UsageItem => {
    const sum = (what: Exclude<keyof ReturnType<typeof took>, "cost">) => some.reduce((n, s) => n + s[what], 0), costs = new Map<string, UsageItem["costs"][number] & { sum: number }>();
    for (const { cost } of some) if (cost) { const kind = `${cost.currency}/${cost.list_price}`, sum = (costs.get(kind)?.sum ?? 0) + cost.amount; costs.set(kind, { ...cost, sum, amount: String(sum) }); }
    return {
      id: value === null ? `${month}/no-unit` : `${month ?? of}/${grouping}/${value}`, month, days: month ? null : (of as Length), grouping, value, name: grouping === "unit" ? (Object.values(GROUPS).find((g) => g.id === value)?.name ?? null) : null,
      calls: sum("calls"), failed_calls: sum("failed_calls"), input_tokens: sum("input_tokens"), cached_tokens: sum("cached_tokens"), output_tokens: sum("output_tokens"), calls_without_tokens: sum("calls_without_tokens"), calls_without_price: sum("calls_without_price"),
      costs: [...costs.values()].map(({ sum: _, ...cost }) => cost), calls_without_served_model: 0,
    };
  };
  const over = !!month && !dateOfDay(today).startsWith(month);
  return { complete: over, items: [...[...new Set(all.map((a) => a[grouping]))].sort().map((value) => item(value, all.filter((a) => a[grouping] === value))), ...(over && days.length ? [item(null, [took(["talking", "talker-large", "friends", 210, 890, 731, 24, 0], 1.3, days[0]!)])] : [])] };
}
/** How her day goes: quiet at night, something at noon, most in the evening. */
const CLOCK = [2, 1, 0, 0, 0, 0, 1, 3, 6, 7, 6, 8, 12, 9, 6, 5, 6, 8, 11, 15, 18, 17, 12, 6];
/** Of a usual day in each group: how many she answered, reflected on, wrote by herself, kept silent about and failed at. */
const USUAL: [keyof typeof GROUPS, Counts][] = [["friends", { answered: 19, reflected: 7, own: 1.4, silent: 3.2, failed: 0.3 }], ["books", { answered: 8, reflected: 4, own: 0.6, silent: 1.1, failed: 0.2 }]];
export function counts(length: Length): PassCounts {
  const today = calendarDay(nowMs()), days = Array.from({ length: 2 * length }, (_, i) => today - 2 * length + 1 + i), asked = days.slice(length);
  const on = (usual: Counts, day: number) => Object.fromEntries(DID.map((did, i) => [did, sampleState.anew ? 0 : Math.round(usual[did] * much(day) * (did === "answered" && day < asked[0]! ? 0.86 : 1) + ((day * 7 + i * 5) % 9) / 10 - 0.4)])) as Counts;
  // Today is counted from the very rows that the list has, and the days before are as usual.
  const rows = passed().filter((x) => calendarDay(Date.parse(x.began_at)) === today), ended = { answer: "answered", reflection: "reflected", own: "own" } as const;
  const inRows = (unit: string) => rows.filter((x) => x.unit === unit).reduce<Counts>((n, { kind, outcome }) => { const did = outcome === "failed" || outcome === "silent" ? outcome : outcome === "done" && kind ? ended[kind] : null; return did ? { ...n, [did]: n[did] + 1 } : n; }, { answered: 0, reflected: 0, own: 0, silent: 0, failed: 0 });
  const of = ([group, usual]: (typeof USUAL)[number], day: number) => (day === today ? inRows(GROUPS[group].id) : on(usual, day));
  const sum = (all: Counts[]) => Object.fromEntries(DID.map((did) => [did, all.reduce((n, c) => n + c[did], 0)])) as Counts, whole = sum(asked.flatMap((day) => USUAL.map((one) => of(one, day)))), beats = CLOCK.reduce((a, b) => a + b, 0);
  // Each of them is given its hour one after the other, so that the hours together are the days together.
  const gone: Counts = { answered: 0, reflected: 0, own: 0, silent: 0, failed: 0 };
  let share = 0;
  const hours = CLOCK.map((beat, hour) => { share += beat; return { hour, ...(Object.fromEntries(DID.map((did) => { const upTo = Math.round((whole[did] * share) / beats), here = upTo - gone[did]; gone[did] = upTo; return [did, here]; })) as Counts) }; });
  return {
    id: String(length), days: days.map((day) => ({ date: dateOfDay(day), ...sum(USUAL.map((one) => of(one, day))), middle_seconds: sampleState.anew ? null : 5.2 + ((day * 13) % 17) / 6 })), hours,
    units: (sampleState.anew ? [] : USUAL).map((one) => ({ unit: GROUPS[one[0]].id, unit_name: GROUPS[one[0]].name, ...sum(asked.map((day) => of(one, day))) })),
    ...(sampleState.anew ? { middle_seconds: null, middle_seconds_before: null, uncounted: 0 } : { middle_seconds: 6.3, middle_seconds_before: 7.1, uncounted: 2 }), uncounted_before: 0,
  };
}
