// The sample's Nora as the control panel tells of her: invented models, numbers and changes, and no words of anybody (see ../panel.ts).
import { nowMs } from "../../now";
import { calendarDay, dateOfDay, dayOfDate, onDay } from "../../time";
import { DID, toPass, type Act, type Behaviour, type Changed, type Connection, type Counts, type Deed, type Declared, type Length, type Narrowed, type PassCounts, type PassItem, type Setting, type Span, type Split, type Standing, type Step, type UsageItem } from "../panel";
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

/* settings, as a declaration names them */

const words = (en: Declared, hant: Declared, hans: Declared): Setting["words"] => ({ en, "zh-Hant-HK": hant, "zh-Hans": hans });
const says = (name: string, about: string, more: Partial<Declared> = {}): Declared => ({ name, about, ...more });
const set = (id: string, area: Setting["area"], value: Setting["value"], of: Setting["words"], hours: number | null = null, more: Partial<Setting> = {}): Setting =>
  ({ id, area, words: of, value, standard: hours === null, runs: null, changed: hours === null ? null : { at: ago(hours), by: you }, ...more });
export const settings = (): Behaviour => ({
  complete: true, doctrine: { character: "3f9a1c", law: "8.1.0", practice: "8.1.0" },
  items: [
    set("talking.model", "thinks", "talker-large", words(says("Talking", "The model that answers people."), says("對話", "回答大家的模型。"), says("对话", "回答大家的模型。")), 24 * 9),
    set("talking.effort", "thinks", "low", words(
      says("Effort when talking", "How long she thinks before she answers. More is slower and costs more.", { choices: { low: "Low", medium: "Medium", high: "High" } }),
      says("對話時的思考程度", "她回答前想多久。愈高愈慢，費用也愈多。", { choices: { low: "低", medium: "中", high: "高" } }),
      says("对话时的思考程度", "她回答前想多久。越高越慢，费用也越多。", { choices: { low: "低", medium: "中", high: "高" } })), 4),
    set("reflection.model", "thinks", "thinker-small", words(says("Reflection", "The model that reads back and learns."), says("反思", "回看對話並從中學習的模型。"), says("反思", "回看对话并从中学习的模型。"))),
    set("looking.model", "thinks", "looker-1", words(says("Looking at pictures", "The model that describes a picture to her."), says("看圖片", "向她描述圖片的模型。"), says("看图片", "向她描述图片的模型。"))),
    set("web.search", "does", true, words(says("Search the web", "She may look something up while she answers."), says("搜尋網頁", "她回答時可以上網查找。"), says("搜索网页", "她回答时可以上网查找。"))),
    set("documents.make", "does", true, words(says("Make documents", "She may write a plan or a list as a page of its own."), says("製作文件", "她可以把計劃或清單寫成獨立的頁面。"), says("制作文档", "她可以把计划或清单写成独立的页面。"))),
    set("pictures.make", "does", false, words(says("Make pictures", "Each picture costs extra."), says("製作圖片", "每張圖片都會額外收費。"), says("制作图片", "每张图片都会额外收费。")), 24 * 20),
    set("work.at_once", "does", 4, words(says("Conversations at once", "How many she works on at the same time."), says("同時處理的對話", "她同一時間處理多少個對話。"), says("同时处理的对话", "她同一时间处理多少个对话。")), 26, { runs: 2 }),
    set("unasked.on", "speaks", true, words(says("Speaks without being asked", "Only in the room of each group that is set for it."), says("主動發言", "只限每個群組指定的聊天室。"), says("主动发言", "只限每个群组指定的聊天室。"))),
    set("unasked.most", "speaks", 3, words(says("At most in a day", "After that she waits until the next day.", { unit: "times" }), says("每天最多", "之後她會等到第二天。", { unit: "次" }), says("每天最多", "之后她会等到第二天。", { unit: "次" }))),
    set("unasked.quiet", "speaks", "23:00–08:00", words(says("Quiet hours", "She writes nothing by herself in this time."), says("安靜時段", "這段時間她不會主動寫訊息。"), says("安静时段", "这段时间她不会主动写消息。")), 24 * 9),
    set("record.days", "keeps", 90, words(says("What she did", "How long the pages Activity and Usage go back.", { unit: "days" }), says("她做過的事", "「活動」和「用量」頁可以回看多久。", { unit: "日" }), says("她做过的事", "“活动”和“用量”页可以回看多久。", { unit: "天" }))),
    set("positions.days", "keeps", 30, words(says("Where people were", "How long the map goes back.", { unit: "days" }), says("大家去過的地方", "地圖可以回看多久。", { unit: "日" }), says("大家去过的地方", "地图可以回看多久。", { unit: "天" }))),
  ],
});

/* what she did and who changed what */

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
const change = (id: string, hours: number, what: Changed["change"], subject: string, more: Partial<Changed> = {}): Changed =>
  ({ id, what: "change", at: ago(hours), kind: "change", group: null, outcome: "done", by: you, process: null, change: what, subject, from: null, to: null, ...more });
const changes = (): Changed[] => [
  change("c1", 4, "setting", "talking.effort", { from: "medium", to: "low" }),
  change("c2", 26, "setting", "work.at_once", { from: "2", to: "4" }),
  change("c3", 27, "manager_given", "Theo", { group: GROUPS.books }),
  change("c4", 31, "version", "Nora", { by: null, process: "release", from: "8.0.31", to: "8.1.0" }),
  change("c5", 48, "feature", "gallery", { by: theo, from: "off", to: "on" }),
  change("c6", 73, "room_added", "#lifts", { by: null, process: "roster", group: GROUPS.friends }),
  change("c7", 24 * 9 + 1, "credential_replaced", "maps", { by: theo }),
  change("c8", 24 * 9 + 2, "credential_replaced", "maps", { by: theo, outcome: "failed" }),
];

const LONG = 25;
/** One page of what is left of a list, newest first. */
function narrow<T extends Deed | Changed>(all: T[], { unit, kind, outcome, date, by }: Narrowed, cursor: string | null) {
  const left = all.filter((d) => (!unit || d.group?.id === unit) && (!kind || d.kind === kind) && (!outcome || d.outcome === outcome) && (!date || dateOfDay(calendarDay(Date.parse(d.at))) === date) && (!by || (d.what === "change" && d.by?.id === by)));
  const from = left.findIndex((d) => d.id === cursor) + 1, items = left.slice(from, from + LONG);
  return { items, complete: true, next_cursor: from + LONG < left.length ? items.at(-1)!.id : null };
}
export const passes = (narrowed: Narrowed, cursor: string | null) => { const page = narrow(passed().map(toPass), narrowed, cursor); return { ...page, items: page.items.map((x) => x.of) }; };
export const acts = (narrowed: Narrowed, cursor: string | null) => narrow(acted(), narrowed, cursor);
export const changed = (narrowed: Narrowed, cursor: string | null) => narrow(changes(), narrowed, cursor);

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
