// The settings of the sample's Nora. Their words and values are invented, and each shows something that a declaration may say.
import { demo } from "../demo";
import type { Behaviour, Declared, Setting, SettingChanged, SetSetting, UnsetSetting, Value } from "../panel";
import { ago, people } from "./common";
import { record } from "./record";
import { announce } from "./state";

const { you, theo } = people;
const words = (en: Declared, hant: Declared, hans: Declared): Setting["words"] => ({ en, "zh-Hant-HK": hant, "zh-Hans": hans });
const says = (name: string, about: string, more: Partial<Declared> = {}): Declared => ({ name, about, ...more });

type Told = Pick<Setting, "id" | "area" | "words" | "default"> & Partial<Setting>;
const flag = (id: string, area: Setting["area"], standard: boolean, of: Setting["words"], more: Partial<Setting> = {}): Told => ({ id, area, words: of, default: standard, kind: "flag", ...more });
const number = (id: string, area: Setting["area"], standard: number, [least, most]: [number, number], of: Setting["words"], more: Partial<Setting> = {}): Told => ({ id, area, words: of, default: standard, kind: "number", least, most, whole: true, ...more });
const text = (id: string, area: Setting["area"], standard: string | null, of: Setting["words"], more: Partial<Setting> = {}): Told => ({ id, area, words: of, default: standard, kind: "text", ...more });

/** The one that the release allows and whose key she lacks. */
const SECOND = "models-2";
const DECLARED: Told[] = [
  text("talking.provider", "thinks", "models", words(
    says("Provider", "Who runs the model that answers people.", { choices: { models: "Example Models", [SECOND]: "Second Models" } }),
    says("供應商", "由誰運行回答大家的模型。", { choices: { models: "Example Models", [SECOND]: "Second Models" } }),
    says("供应商", "由谁运行回答大家的模型。", { choices: { models: "Example Models", [SECOND]: "Second Models" } })), { choices: ["models", SECOND], applies: "next_start" }),
  text("talking.model", "thinks", null, words(says("Talking", "The model that answers people."), says("對話", "回答大家的模型。"), says("对话", "回答大家的模型。")), { choices: ["talker-small", "talker-large", "talker-grand"], open: true, more: "costs" }),
  text("talking.effort", "thinks", "medium", words(
    says("Effort when talking", "How long she thinks before she answers. More is slower.", { choices: { low: "Low", medium: "Medium", high: "High" } }),
    says("對話時的思考程度", "她回答前想多久。愈高愈慢。", { choices: { low: "低", medium: "中", high: "高" } }),
    says("对话时的思考程度", "她回答前想多久。越高越慢。", { choices: { low: "低", medium: "中", high: "高" } })), { choices: ["low", "medium", "high"], more: "costs" }),
  text("reflection.model", "thinks", "thinker-small", words(says("Reflection", "The model that reads back and learns."), says("反思", "回看對話並從中學習的模型。"), says("反思", "回看对话并从中学习的模型。")), { more: "costs" }),
  text("looking.model", "thinks", "looker-1", words(says("Looking at pictures", "The model that describes a picture to her."), says("看圖片", "向她描述圖片的模型。"), says("看图片", "向她描述图片的模型。")), { at_host: true }),
  flag("web.search", "does", true, words(says("Search the web", "She may look something up while she answers."), says("搜尋網頁", "她回答時可以上網查找。"), says("搜索网页", "她回答时可以上网查找。")), { more: "costs" }),
  flag("documents.make", "does", true, words(says("Make documents", "She may write a plan or a list as a page of its own."), says("製作文件", "她可以把計劃或清單寫成獨立的頁面。"), says("制作文档", "她可以把计划或清单写成独立的页面。"))),
  flag("pictures.make", "does", true, words(says("Make pictures", "She may draw something when she is asked to."), says("製作圖片", "有人要求時，她可以畫圖。"), says("制作图片", "有人要求时，她可以画图。")), { more: "costs" }),
  number("work.at_once", "does", 2, [1, 8], words(says("Conversations at once", "How many she works on at the same time."), says("同時處理的對話", "她同一時間處理多少個對話。"), says("同时处理的对话", "她同一时间处理多少个对话。")), { applies: "next_start", more: "costs" }),
  text("life.timezone", "does", "Asia/Hong_Kong", words(says("Time zone", "Whose clock she goes by when somebody says “tomorrow at nine”."), says("時區", "有人說「明早九點」時，她以哪個時區為準。"), says("时区", "有人说“明早九点”时，她以哪个时区为准。")), { choices: Intl.supportedValuesOf("timeZone"), applies: "next_start" }),
  flag("unasked.on", "speaks", false, words(says("Speaks without being asked", "Only in the room of each group that is set for it."), says("主動發言", "只限每個群組指定的聊天室。"), says("主动发言", "只限每个群组指定的聊天室。")), { more: "reaches" }),
  number("unasked.most", "speaks", 3, [1, 20], words(says("At most in a day", "After that she waits until the next day.", { unit: "times" }), says("每天最多", "之後她會等到第二天。", { unit: "次" }), says("每天最多", "之后她会等到第二天。", { unit: "次" })), { more: "reaches" }),
  text("unasked.quiet", "speaks", "22:00–08:00", words(says("Quiet hours", "She writes nothing by herself in this time."), says("安靜時段", "這段時間她不會主動寫訊息。"), says("安静时段", "这段时间她不会主动写消息。"))),
  number("record.days", "keeps", 90, [7, 365], words(says("What she did", "How long the pages Activity and Usage go back.", { unit: "days" }), says("她做過的事", "「活動」和「用量」頁可以回看多久。", { unit: "日" }), says("她做过的事", "“活动”和“用量”页可以回看多久。", { unit: "天" })), { more: "keeps" }),
  number("positions.days", "keeps", 30, [1, 90], words(says("Where people were", "How long the map goes back.", { unit: "days" }), says("大家去過的地方", "地圖可以回看多久。", { unit: "日" }), says("大家去过的地方", "地图可以回看多久。", { unit: "天" })), { more: "keeps", ignored: 400 }),
];

type Stored = { value: Value; at: string; by: typeof you };
const by = (value: Value, hours: number, who = you): Stored => ({ value, at: ago(hours), by: who });
/** What is set; of the rest the default holds. */
const stored = new Map<string, Stored>([
  ["talking.model", by("talker-large", 24 * 9)], ["talking.effort", by("low", 4)], ["pictures.make", by(false, 24 * 20)], ["work.at_once", by(4, 26)], ["unasked.on", by(true, 24 * 9, theo)], ["unasked.quiet", by("23:00–08:00", 24 * 9)],
]);
/** What she started with, of those that are read at a start alone and were changed since. */
const started = new Map<string, Value>([["work.at_once", 2]]);
/** Those whose stored value this release does not take. Setting it, or back, ends that. */
const passed = new Set(["positions.days"]);

function told({ ignored = null, ...of }: Told): Setting {
  const is = stored.get(of.id), value = is?.value ?? of.default, runs = started.get(of.id) ?? null;
  return { kind: "text", choices: null, open: false, least: null, most: null, whole: false, applies: "at_once", more: null, at_host: false, ...of, value, standard: !is, runs: runs === value ? null : runs, ignored: passed.has(of.id) ? ignored : null, changed: is ? { at: is.at, by: is.by } : null };
}
export const settings = (): Behaviour => ({ complete: true, doctrine: { character: "3f9a1c", law: "8.1.0", practice: "8.1.0" }, items: DECLARED.map(told) });

function put(of: Told, value: Value | null, who = you) {
  const now = told(of);
  // What ran before the first of the changes since the start runs on until the next one.
  if (now.applies === "next_start" && !started.has(of.id) && now.value !== null) started.set(of.id, now.value);
  if (value === null) stored.delete(of.id);
  else stored.set(of.id, { value, at: new Date().toISOString(), by: who });
  passed.delete(of.id);
  const say = (v: Value | null) => (typeof v === "boolean" ? (v ? "on" : "off") : v === null ? null : String(v));
  record("setting", of.id, { by: who, from: say(now.value), to: say(told(of).value) });
}
/** Something else than what is set, as somebody else might choose it. */
const other = ({ value, choices, kind, most }: Setting): Value => (kind === "flag" ? !value : kind === "number" ? (value === most ? Number(value) - 1 : Number(value) + 1) : choices ? choices.find((c) => c !== value)! : "00:00–07:00");

/** Sets one or sets it back, in the order in which Nora looks. */
export function changeSetting(op: SetSetting | UnsetSetting): SettingChanged {
  const of = DECLARED.find((s) => s.id === op.subject);
  if (!of) return { reason: "no_such_setting" };
  if (told(of).at_host) return { reason: "at_host" };
  if (demo.meanwhile.get()) { demo.meanwhile.set(false); put(of, other(told(of)), theo); announce("manage"); }
  const now = told(of), current = now.standard ? null : now.value;
  if (current !== op.seen && !(op.kind === "unset_setting" && now.ignored !== null)) return { reason: "stale_revision", current };
  if (op.kind === "set_setting") {
    const { value } = op, { kind, choices, open, least, most, whole } = now;
    const fits = kind === "flag" ? typeof value === "boolean" : kind === "number" ? typeof value === "number" && value >= (least ?? -Infinity) && value <= (most ?? Infinity) && (!whole || Number.isInteger(value)) : typeof value === "string" && !!value.trim() && (!choices || open || choices.includes(value));
    if (!fits || (of.id === "unasked.quiet" && !/^\d\d:\d\d–\d\d:\d\d$/.test(String(value)))) return { reason: "not_allowed" };
    if (value === SECOND) return { reason: "no_credential", names: [SECOND] };
    const small = (id: string, wanted: Value) => (of.id === id ? value : told(DECLARED.find((s) => s.id === id)!).value) === wanted;
    if (/^talking\.(model|effort)$/.test(of.id) && small("talking.model", "talker-small") && small("talking.effort", "high")) return { reason: "clash", names: [of.id === "talking.model" ? "talking.effort" : "talking.model"] };
  }
  put(of, op.kind === "set_setting" ? op.value : null);
  return { reason: null };
}
