// The sample's Nora as the control panel tells of her: invented models, numbers and changes, and no words of anybody (see ../panel.ts).
import { nowMs } from "../../now";
import { calendarDay, dateOfDay, dayOfDate, onDay } from "../../time";
import { DID, toPass, type Act, type Connection, type Counts, type Length, type Narrowed, type PassCounts, type PassItem, type Span, type Split, type Standing, type Step, type UsageItem } from "../panel";
import type { Whole } from "../proposed";
import { ago, people } from "./common";
import { setupList } from "./manage";

const { you, theo } = people, HOUR = 3_600_000, MINUTE = 60_000;
const GROUPS = { friends: { id: "place-friends", name: "Friends" }, books: { id: "place-books", name: "Book circle" } };
const whole = <T,>(items: T[]): Whole<T> => ({ items, complete: true });

/* connections */

const STANDS: Record<string, Standing> = { off: "not_set_up" };
const ACCOUNTS: Record<string, Pick<Connection, "account"> & { keyed?: number }> = {
  signal: { account: "…5530" }, whatsapp: { account: "…5530" }, discord: { account: "Nora#0417", keyed: 31 }, telegram: { account: "@nora_sample_bot", keyed: 24 * 12 }, life360: { account: "Friends", keyed: 24 * 40 }, instagram: { account: null },
};
export function connections(): Whole<Connection> {
  const chats = (setupList().payload?.items[0]?.connections ?? []).map(({ id, state, since, last_message_at }): Connection => {
    const { account = null, keyed } = ACCOUNTS[id] ?? {};
    return { id, kind: id === "life360" ? "provider" : "chat", name: id, account, state: STANDS[state] ?? (state as Standing), since, last_written_at: last_message_at, credential: keyed ? { since: ago(keyed), by: you } : null };
  });
  const provider = (id: string, name: string, days: number | null, by = you): Connection =>
    ({ id, kind: "provider", name, account: null, state: days === null ? "not_set_up" : "connected", since: days === null ? null : ago(24 * days), last_written_at: null, credential: days === null ? null : { since: ago(24 * days), by } });
  return whole([...chats.filter((c) => c.kind === "chat"), provider("models", "Example Models", 31), provider("maps", "Example Maps", 9, theo), ...chats.filter((c) => c.kind === "provider"), provider("search", "Example Search", null)]);
}

/* what she did */

type Told = Omit<PassItem, "id" | "began_at" | "unit" | "unit_name" | "trace_id" | "kind">;
const KIND = { called: "answer", proactive: "own", wake: "reflection", review: "reflection" } as const;
const answer = (seconds: number, input: number, tools: string[], more: Partial<Told> = {}): Told => ({
  occasion: "called", rule: null, outcome: "done", seconds, tools, sent: "arrived", models: [{ name: "talker-large", served_model: "talker-large-1209", calls: tools.length + 1, input_tokens: input, output_tokens: 90 + tools.length * 130 }], ...more,
});
const reflects = (seconds: number, input: number, more: Partial<Told> = {}): Told => ({
  occasion: "wake", rule: "quiet", outcome: "done", seconds, tools: [], sent: null, models: [{ name: "thinker-small", served_model: "thinker-small", calls: 6, input_tokens: input, output_tokens: 4_200 }], ...more,
});
/** What one day of hers looks like: how many minutes before the end of it, in which group, and what. */
const DAY: [number, keyof typeof GROUPS, Told | Act["act"]][] = [
  [18, "friends", answer(6.2, 14_100, ["Places"])],
  [30, "friends", reflects(48, 188_000)],
  [94, "books", answer(3.8, 9_400, [])],
  [131, "friends", "document_revised"],
  [133, "friends", answer(21, 38_600, ["Documents", "Transport"], { sent: "partly" })],
  [172, "friends", answer(2.1, 9_800, [], { outcome: "silent", sent: null })],
  [240, "books", reflects(39, 121_000, { occasion: "review", rule: null })],
  [305, "friends", { ...answer(7.4, 12_900, ["Weather"]), occasion: "proactive" }],
  [410, "books", answer(20, 11_200, ["Web search"], { outcome: "failed", sent: null, models: [{ name: "talker-large", served_model: null, calls: 1, input_tokens: null, output_tokens: null }] })],
  [466, "friends", answer(5.1, 16_700, ["Music"], { sent: "uncertain" })],
  [540, "friends", "liked"],
];
const DAYS = 9;
const did = () => Array.from({ length: DAYS }, (_, day) => DAY.filter((_, i) => day === 0 || (i * 7 + day * 3) % 5 !== 0).map(([minutes, group, told], i) => ({ id: `${day}-${i}`, at: new Date(nowMs() - day * 24 * HOUR - (minutes + day * 11) * MINUTE).toISOString(), group: GROUPS[group], told }))).flat().sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
const passed = () => did().flatMap(({ id, at, group, told }): PassItem[] => (typeof told === "string" ? [] : [{ ...told, kind: told.occasion && KIND[told.occasion], id, began_at: at, unit: group.id, unit_name: group.name, trace_id: "5f0c9a3e7d21" }]));
const acted = () => did().flatMap(({ id, at, group, told }): Act[] => (typeof told === "string" ? [{ id, what: "act", at, kind: "act", group, outcome: "done", act: told }] : []));
const LONG = 25;
/** One page of what is left of a list, newest first. */
export function narrow<T extends { id: string; at: string; kind?: string | null; group?: { id: string }; outcome?: string }>(all: T[], { unit, kind, outcome, date }: Narrowed, cursor: string | null) {
  const left = all.filter((d) => (!unit || d.group?.id === unit) && (!kind || d.kind === kind) && (!outcome || d.outcome === outcome) && (!date || dateOfDay(calendarDay(Date.parse(d.at))) === date));
  const from = left.findIndex((d) => d.id === cursor) + 1, items = left.slice(from, from + LONG);
  return { items, complete: true, next_cursor: from + LONG < left.length ? items.at(-1)!.id : null };
}
export const passes = (narrowed: Narrowed, cursor: string | null) => { const page = narrow(passed().map(toPass), narrowed, cursor); return { ...page, items: page.items.map((x) => x.of) }; };
export const acts = (narrowed: Narrowed, cursor: string | null) => narrow(acted(), narrowed, cursor);

/* what it took */

/** Of a usual day: which model did which job for which group, in how many calls, with how many thousand tokens in, from the cache and out, and what a million of each cost. */
const TAKES: [job: string, model: string, group: keyof typeof GROUPS, calls: number, input: number, cached: number, output: number, price: [number, number, number] | null, untold: number][] = [
  ["talking", "talker-large", "friends", 61, 254, 213, 7.2, [1.1, 0.11, 4.4], 0], ["talking", "talker-large", "books", 26, 96, 79, 2.6, [1.1, 0.11, 4.4], 1],
  ["remembering", "thinker-small", "friends", 118, 1_640, 1_190, 41, [0.3, 0.03, 1.2], 0], ["remembering", "thinker-small", "books", 54, 760, 540, 18, [0.3, 0.03, 1.2], 0],
  ["looking", "looker-1", "friends", 13, 25, 0, 3.1, null, 0], ["listening", "hearer-2", "friends", 4, 0, 0, 0, [0.2, 0.2, 0.2], 4],
];
/** How busy a day was beside a usual one: more at the end of a week, and never two alike. */
const busy = (day: number) => 0.62 + ((day * 37) % 11) / 18 + ([5, 6].includes(new Date(day * 86_400_000).getUTCDay()) ? 0.45 : 0);
/** Of today only what has gone by of it. */
const much = (day: number) => busy(day) * (day === calendarDay(nowMs()) ? Math.max(0.12, (nowMs() - onDay(day)) / (24 * HOUR)) : 1);
function took([, , , calls, input, cached, output, price, untold]: (typeof TAKES)[number], much: number) {
  const [i, c, o] = [input, cached, output].map((k) => Math.round(k * 1_000 * much)) as [number, number, number], all = Math.max(1, Math.round(calls * much)), none = untold >= calls;
  return { calls: all, failed_calls: Math.floor(all / 60), input_tokens: i, cached_tokens: c, output_tokens: o, calls_without_tokens: none ? all : Math.min(untold, all), calls_without_price: price ? 0 : all, cost: price && !none ? ((i - c) * price[0] + c * price[1] + o * price[2]) / 1_000_000 : null };
}
export function usage(of: Span, grouping: Split): Whole<UsageItem> {
  const today = calendarDay(nowMs()), month = typeof of === "string" ? of : null, first = month ? dayOfDate(`${month}-01`) : 0;
  const days = month ? Array.from({ length: 31 }, (_, i) => first + i).filter((day) => day <= today && dateOfDay(day).startsWith(month)) : Array.from({ length: grouping === "day" ? 2 * (of as Length) : (of as Length) }, (_, i) => today - i).reverse();
  const all = days.flatMap((day) => TAKES.map((take) => ({ job: take[0], model: take[1], unit: GROUPS[take[2]].id, day: dateOfDay(day), ...took(take, much(day)) })));
  const item = (value: string | null, some: ReturnType<typeof took>[]): UsageItem => {
    const sum = (what: Exclude<keyof ReturnType<typeof took>, "cost">) => some.reduce((n, s) => n + s[what], 0), priced = some.flatMap((s) => (s.cost === null ? [] : [s.cost]));
    return {
      id: value === null ? `${month}/no-unit` : `${month ?? `last-${of}-days`}/${grouping}/${value}`, month, days: month ? null : (of as Length), grouping, value, name: grouping === "unit" ? (Object.values(GROUPS).find((g) => g.id === value)?.name ?? null) : null,
      calls: sum("calls"), failed_calls: sum("failed_calls"), input_tokens: sum("input_tokens"), cached_tokens: sum("cached_tokens"), output_tokens: sum("output_tokens"), calls_without_tokens: sum("calls_without_tokens"), calls_without_price: sum("calls_without_price"),
      costs: priced.length ? [{ currency: "USD", amount: String(priced.reduce((a, b) => a + b, 0)), list_price: true }] : [], calls_without_served_model: 0,
    };
  };
  const over = !!month && !dateOfDay(today).startsWith(month);
  return { complete: over, items: [...[...new Set(all.map((a) => a[grouping]))].sort().map((value) => item(value, all.filter((a) => a[grouping] === value))), ...(over && days.length ? [item(null, [took(["talking", "talker-large", "friends", 210, 890, 731, 24, [1.1, 0.11, 4.4], 0], 1.3)])] : [])] };
}
/** How her day goes: quiet at night, something at noon, most in the evening. */
const CLOCK = [2, 1, 0, 0, 0, 0, 1, 3, 6, 7, 6, 8, 12, 9, 6, 5, 6, 8, 11, 15, 18, 17, 12, 6];
/** Of a usual day in each group: how many she answered, reflected on, wrote by herself, kept silent about and failed at. */
const USUAL: [keyof typeof GROUPS, Counts][] = [["friends", { answered: 19, reflected: 7, own: 1.4, silent: 3.2, failed: 0.3 }], ["books", { answered: 8, reflected: 4, own: 0.6, silent: 1.1, failed: 0.2 }]];
export function counts(length: Length): PassCounts {
  const today = calendarDay(nowMs()), days = Array.from({ length: 2 * length }, (_, i) => today - 2 * length + 1 + i), asked = days.slice(length);
  const on = (usual: Counts, day: number) => Object.fromEntries(DID.map((did, i) => [did, Math.round(usual[did] * much(day) * (did === "answered" && day < asked[0]! ? 0.86 : 1) + ((day * 7 + i * 5) % 9) / 10 - 0.4)])) as Counts;
  const sum = (all: Counts[]) => Object.fromEntries(DID.map((did) => [did, all.reduce((n, c) => n + c[did], 0)])) as Counts, whole = sum(asked.flatMap((day) => USUAL.map(([, usual]) => on(usual, day)))), beats = CLOCK.reduce((a, b) => a + b, 0);
  // Each of them is given its hour one after the other, so that the hours together are the days together.
  const gone: Counts = { answered: 0, reflected: 0, own: 0, silent: 0, failed: 0 };
  let share = 0;
  const hours = CLOCK.map((beat, hour) => { share += beat; return { hour, ...(Object.fromEntries(DID.map((did) => { const upTo = Math.round((whole[did] * share) / beats), here = upTo - gone[did]; gone[did] = upTo; return [did, here]; })) as Counts) }; });
  return {
    id: "pass-counts", days: days.map((day) => ({ date: dateOfDay(day), ...sum(USUAL.map(([, usual]) => on(usual, day))), middle_seconds: 5.2 + ((day * 13) % 17) / 6 })), hours,
    units: USUAL.map(([group, usual]) => ({ unit: GROUPS[group].id, unit_name: GROUPS[group].name, ...sum(asked.map((day) => on(usual, day))) })),
    middle_seconds: 6.3, middle_seconds_before: 7.1, uncounted: 2, uncounted_before: 0,
  };
}

/* the first set-up, of which one step is left */

export const steps = (): Whole<Step> => whole([{ id: "passkey", state: "done" }, { id: "model", state: "done" }, { id: "group", state: "done" }, { id: "account", state: "done" }, { id: "own_account", state: "open" }, { id: "room", state: "done" }]);
