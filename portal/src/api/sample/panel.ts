// The sample's Nora as the control panel tells of her: invented models, numbers and changes, and no words of anybody (see ../panel.ts).
import { nowMs } from "../../now";
import { calendarDay, dateOfDay, dayOfDate, onDay } from "../../time";
import type { Behaviour, Changed, Connection, Deed, Declared, Narrowed, Pass, Setting, Span, Spent, Split, Standing, Step, Tokens, Usage } from "../panel";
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

const tokens = (input: number, cached: number, output: number): Tokens => ({ input, cached, output });
type Told = Omit<Pass, "id" | "what" | "at" | "group" | "trace">;
const answer = (woken_by: Pass["woken_by"], seconds: number, input: number, tools: string[], more: Partial<Told> = {}): Told => ({
  kind: "answer", outcome: "done", woken_by, duration_ms: seconds * 1_000, tools, sent: { messages: 1, arrived: true },
  models: [{ model: "talker-large", calls: tools.length + 1, ...tokens(input, Math.round(input * 0.84), 90 + tools.length * 130) }], ...more,
});
const reflects = (seconds: number, input: number, more: Partial<Told> = {}): Told => ({
  kind: "reflection", outcome: "done", woken_by: "messages", duration_ms: seconds * 1_000, tools: [], sent: null,
  models: [{ model: "thinker-small", calls: 6, ...tokens(input, Math.round(input * 0.72), 4_200) }], ...more,
});
/** What one day of hers looks like: how many minutes before the end of it, in which group, and what. */
const DAY: [number, keyof typeof GROUPS, Told | "document_revised" | "document_made" | "liked"][] = [
  [18, "friends", answer("mention", 6.2, 14_100, ["Places"])],
  [30, "friends", reflects(48, 188_000)],
  [94, "books", answer("reply", 3.8, 9_400, [])],
  [131, "friends", "document_revised"],
  [133, "friends", answer("mention", 21, 38_600, ["Documents", "Transport"], { sent: { messages: 2, arrived: true } })],
  [172, "friends", answer("mention", 2.1, 9_800, [], { outcome: "silent", sent: null })],
  [240, "books", reflects(39, 121_000)],
  [305, "friends", { ...answer("timer", 7.4, 12_900, ["Weather"]), kind: "own" }],
  [410, "books", answer("mention", 20, 11_200, ["Web search"], { outcome: "failed", sent: null, models: [{ model: "talker-large", calls: 1, input: null, cached: null, output: null }] })],
  [466, "friends", answer("event", 5.1, 16_700, ["Music"], { sent: { messages: 1, arrived: null } })],
  [540, "friends", "liked"],
];
const DAYS = 9;
function did(): Deed[] {
  const now = nowMs();
  return Array.from({ length: DAYS }, (_, day) => DAY.filter((_, i) => day === 0 || (i * 7 + day * 3) % 5 !== 0).map(([minutes, group, told], i): Deed => {
    const at = new Date(now - day * 24 * HOUR - (minutes + day * 11) * MINUTE).toISOString(), id = `${day}-${i}`;
    if (typeof told === "string") return { id, what: "act", at, kind: "act", group: GROUPS[group], outcome: "done", act: told };
    return { id, what: "pass", at, group: GROUPS[group], trace: "https://traces.example/", ...told };
  })).flat().sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}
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
function narrow<T extends Deed | Changed>(all: T[], { group, kind, outcome, day, by }: Narrowed, cursor: string | null) {
  const left = all.filter((d) => (!group || d.group?.id === group) && (!kind || d.kind === kind) && (!outcome || d.outcome === outcome) && (!day || dateOfDay(calendarDay(Date.parse(d.at))) === day) && (!by || (d.what === "change" && d.by?.id === by)));
  const from = left.findIndex((d) => d.id === cursor) + 1, items = left.slice(from, from + LONG);
  return { items, complete: true, next_cursor: from + LONG < left.length ? items.at(-1)!.id : null };
}
export const deeds = (narrowed: Narrowed, cursor: string | null) => narrow(did(), narrowed, cursor);
export const changed = (narrowed: Narrowed, cursor: string | null) => narrow(changes(), narrowed, cursor);

/* what it took */

/** Of a usual day: which model did which job for which group, in how many calls, with how many thousand tokens in, from the cache and out, and what a million of each cost. */
const TAKES: [job: string, model: string, group: keyof typeof GROUPS, calls: number, input: number, cached: number, output: number, price: [number, number, number] | null, untold: number][] = [
  ["talking", "talker-large", "friends", 61, 254, 213, 7.2, [1.1, 0.11, 4.4], 0], ["talking", "talker-large", "books", 26, 96, 79, 2.6, [1.1, 0.11, 4.4], 1],
  ["remembering", "thinker-small", "friends", 118, 1_640, 1_190, 41, [0.3, 0.03, 1.2], 0], ["remembering", "thinker-small", "books", 54, 760, 540, 18, [0.3, 0.03, 1.2], 0],
  ["looking", "looker-1", "friends", 13, 25, 0, 3.1, null, 0], ["listening", "hearer-2", "friends", 4, 0, 0, 0, [0.2, 0.2, 0.2], 4],
];
const NONE: Spent = { calls: 0, input: null, cached: null, output: null, untold: 0, unpriced: 0, cost: [] };
const plus = (a: number | null, b: number | null) => (a === null || b === null ? (a ?? b) : a + b);
const sum = (all: Spent[]): Spent => all.reduce((a, b) => {
  const amount = [...a.cost, ...b.cost].reduce((s, c) => s + c.amount, 0);
  return { calls: a.calls + b.calls, input: plus(a.input, b.input), cached: plus(a.cached, b.cached), output: plus(a.output, b.output), untold: a.untold + b.untold, unpriced: a.unpriced + b.unpriced, cost: amount ? [{ amount, currency: "USD" }] : [] };
}, NONE);
function took([, , , calls, input, cached, output, price, untold]: (typeof TAKES)[number], much: number): Spent {
  const [i, c, o] = [input, cached, output].map((k) => Math.round(k * 1_000 * much)) as [number, number, number], all = Math.max(1, Math.round(calls * much)), none = untold >= calls;
  return { calls: all, input: none ? null : i, cached: none ? null : c, output: none ? null : o, untold: none ? all : Math.min(untold, all), unpriced: price ? 0 : all, cost: price && !none ? [{ amount: ((i - c) * price[0] + c * price[1] + o * price[2]) / 1_000_000, currency: "USD" }] : [] };
}
/** How busy a day was beside a usual one: more at the end of a week, and never two alike. */
const busy = (day: number) => 0.62 + ((day * 37) % 11) / 18 + ([5, 6].includes(new Date(day * 86_400_000).getUTCDay()) ? 0.45 : 0);
export function usage(split: Split, span: Span): Usage {
  const today = calendarDay(nowMs()), some = { today: 1, week: 7, month: 30 }[span];
  // Of today only what has gone by of it.
  const gone = Math.max(0.12, (nowMs() - onDay(today)) / (24 * HOUR));
  const days = Array.from({ length: some }, (_, i) => today - some + 1 + i), much = (day: number) => busy(day) * (day === today ? gone : 1);
  const all = days.flatMap((day) => TAKES.map((take) => ({ job: take[0], model: take[1], group: GROUPS[take[2]].id, day: dateOfDay(day), spent: took(take, much(day)) })));
  const keys = [...new Set(all.map((a) => a[split]))], items = keys.map((id) => ({ id, name: split === "group" ? Object.values(GROUPS).find((g) => g.id === id)!.name : null, ...sum(all.filter((a) => a[split] === id).map((a) => a.spent)) }));
  const tokensOf = ({ input, output }: Spent) => (input ?? 0) + (output ?? 0);
  items.sort((a, b) => (split === "day" ? dayOfDate(b.id) - dayOfDate(a.id) : tokensOf(b) - tokensOf(a)));
  const month = dateOfDay(today).slice(0, 7), before = dateOfDay(dayOfDate(`${month}-01`) - 1).slice(0, 7);
  return {
    items, complete: true, total: sum(all.map((a) => a.spent)), days: days.map((day) => ({ day: dateOfDay(day), tokens: tokensOf(sum(all.filter((a) => a.day === dateOfDay(day)).map((a) => a.spent))) })),
    private: [month, before].map((m, i) => ({ month: m, ...took(["talking", "talker-large", "friends", 210, 890, 731, 24, [1.1, 0.11, 4.4], 0], i ? 1.3 : 1) })),
  };
}

/* the first set-up, of which one step is left */

export const steps = (): Whole<Step> => whole([{ id: "passkey", state: "done" }, { id: "model", state: "done" }, { id: "group", state: "done" }, { id: "account", state: "done" }, { id: "own_account", state: "open" }, { id: "room", state: "done" }]);
