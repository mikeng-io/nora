// The settings of the sample's Nora: those that feat/settings-operations declares, in their own words, with invented values.
import { now, nowMs } from "../../now";
import { befalls } from "../demo";
import type { Declared, DoctrineLayer, Setting, SettingChanged, SetSetting, UnsetSetting, Value } from "../panel";
import type { Whole } from "../types";
import { ago, people } from "./common";
import { record } from "./record";
import { announce, sampleState } from "./state";

const { you, theo } = people;
type Say = [name: string, about: string, choices?: Record<string, string>, unit?: string];
const words = (...three: [en: Say, hant: Say, hans: Say]): Setting["words"] => {
  const [en, hant, hans] = three.map(([name, about, choices = {}, unit = undefined]): Declared => ({ name, about, choices, unit: unit ?? null })) as [Declared, Declared, Declared];
  return { en, "zh-Hant-HK": hant, "zh-Hans": hans };
};

type Told = Pick<Setting, "id" | "slug" | "area" | "words" | "default" | "kind"> & Partial<Pick<Setting, "choices" | "least" | "most" | "whole" | "applies" | "more" | "readers">>;
const flag = (id: string, slug: string, area: Setting["area"], of: Setting["words"], more: Partial<Told> = {}): Told => ({ id, slug, area, words: of, default: false, kind: "flag", ...more });
const text = (id: string, slug: string, area: Setting["area"], standard: string | null, of: Setting["words"], more: Partial<Told> = {}): Told => ({ id, slug, area, words: of, default: standard, kind: "text", ...more });

const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"], SEARCHES = { tavily: "Tavily", exa: "Exa" };
const efforts = (...called: string[]) => Object.fromEntries(EFFORTS.map((effort, i) => [effort, called[i]!]));
/** Without these two she answers nobody. While she runs without a model they count at once. */
const MODEL = ["llm.provider", "llm.model"];
/** One that the host's file names and that she has no key for. */
const SECOND = "anthropic";
const DECLARED: Told[] = [
  text("llm.provider", "model-provider", "thinks", "", words(["Model provider", "Where her main model runs."], ["模型供應商", "她的主要模型在哪裏運行。"], ["模型供应商", "她的主要模型在哪里运行。"]), { choices: ["openrouter", SECOND] }),
  text("llm.model", "main-model", "thinks", null, words(["Main model", "The model that answers people, by the name its provider gives it."], ["主要模型", "回答大家的模型，以供應商所用的名稱填寫。"], ["主要模型", "回答大家的模型，用供应商所用的名称填写。"]), { more: "costs" }),
  text("llm.reasoning_effort", "reasoning-effort", "thinks", "low", words(
    ["Effort", "How much she thinks before she answers. More is slower and costs more.", efforts("None", "Minimal", "Low", "Medium", "High", "Very high", "Maximum")],
    ["思考程度", "她回答前思考多少。越多越慢，費用也越高。", efforts("不思考", "極少", "低", "中", "高", "很高", "最高")],
    ["思考程度", "她回答前思考多少。越多越慢，费用也越高。", efforts("不思考", "极少", "低", "中", "高", "很高", "最高")]), { choices: EFFORTS, more: "costs" }),
  text("model_routes.lesson_check.provider", "second-model-provider", "thinks", "", words(["Second model's provider", "Where the model that checks what she learns runs. Another one than her main model's counts once the model is named too."], ["第二個模型的供應商", "核對她所學的模型在哪裏運行。若與主要模型的供應商不同，填寫模型後才生效。"], ["第二个模型的供应商", "核对她所学的模型在哪里运行。如果与主要模型的供应商不同，填写模型后才生效。"]), { choices: ["openrouter", SECOND] }),
  text("model_routes.lesson_check.model", "second-model", "thinks", "", words(["Second model", "The model that checks what she learns before she keeps it. It can't be the one she reflects with."], ["第二個模型", "她學到的事由它核對過才會留下。不可以是她用來反思的模型。"], ["第二个模型", "她学到的事由它核对过才会留下。不能是她用来反思的模型。"]), { more: "costs" }),
  text("media.describe.image.model", "picture-model", "thinks", "", words(["Looking at pictures", "The model that describes a picture to her."], ["看圖片", "向她描述圖片的模型。"], ["看图片", "向她描述图片的模型。"]), { more: "costs" }),
  { id: "cognition.quiet_seconds", slug: "quiet-before-reflection", area: "thinks", kind: "number", default: 1800, least: 0, words: words(
    ["Quiet before she reflects", "How long a room is quiet before she looks back at what was said.", {}, "seconds"], ["反思前的安靜時間", "聊天室安靜多久之後，她才回看說過的話。", {}, "秒"], ["反思前的安静时间", "聊天室安静多久之后，她才回看说过的话。", {}, "秒"]) },
  text("cognition.timezone", "time-zone", "thinks", "Asia/Hong_Kong", words(["Time zone", "The time zone she lives in: when her day begins and what today is."], ["時區", "她生活的時區，決定她的一天何時開始、今天是哪一天。"], ["时区", "她生活的时区，决定她的一天何时开始、今天是哪一天。"]), { choices: Intl.supportedValuesOf("timeZone") }),
  flag("search.enabled", "web-search", "does", words(["Search the web", "She may look something up while she answers."], ["搜尋網頁", "她回答時可以上網查找。"], ["搜索网页", "她回答时可以上网查找。"]), { more: "costs" }),
  text("search.provider", "search-service", "does", "tavily", words(["Search service", "The service she searches the web with.", SEARCHES], ["搜尋服務", "她用來搜尋網頁的服務。", SEARCHES], ["搜索服务", "她用来搜索网页的服务。", SEARCHES]), { choices: ["tavily", "exa"] }),
  flag("image_gen.enabled", "picture-making", "does", words(["Make pictures", "She may make a picture. Each one costs extra."], ["製作圖片", "她可以製作圖片，每張都會額外收費。"], ["制作图片", "她可以制作图片，每张都会额外收费。"]), { more: "costs" }),
  flag("social.enabled", "social-networks", "does", words(["Read social networks", "She reads what members post on their linked accounts."], ["閱讀社交網絡", "她會閱讀成員在已連結帳戶上發佈的內容。"], ["阅读社交网络", "她会阅读成员在已关联账号上发布的内容。"]), { more: "keeps" }),
  flag("presence.enabled", "member-locations", "does", words(["Follow where members are", "She keeps where members who share it are."], ["留意成員的位置", "她會保存願意分享位置的成員身在何處。"], ["留意成员的位置", "她会保存愿意分享位置的成员身在何处。"]), { more: "keeps", readers: ["position_collector"] }),
  flag("speech.stt.enabled", "voice-notes", "does", words(["Listen to voice notes", "She turns voice notes into text, so that she can answer."], ["聆聽語音訊息", "她會把語音訊息轉成文字，從而能夠回答。"], ["聆听语音消息", "她会把语音消息转成文字，从而能够回答。"]), { more: "costs" }),
  flag("speech.tts.enabled", "voice-channels", "does", words(["Speak in voice channels", "She answers aloud where people talk in a voice channel."], ["在語音頻道說話", "大家在語音頻道交談時，她會開口回答。"], ["在语音频道说话", "大家在语音频道交谈时，她会开口回答。"]), { more: "costs" }),
  text("speech.tts.voice", "voice", "does", "", words(["Voice", "The voice she speaks with, by the name its service gives it."], ["聲音", "她說話的聲音，以服務所用的名稱填寫。"], ["声音", "她说话的声音，用服务所用的名称填写。"])),
  flag("heartbeat.enabled", "speaking-unasked", "speaks", words(["Speak without being asked", "She writes by herself when something is due."], ["主動發言", "有事情到期時，她會自行寫訊息。"], ["主动发言", "有事情到期时，她会自行写消息。"]), { applies: "at_once", more: "reaches" }),
];

type Stored = { value: Value; at: string; by: typeof you | null };
const by = (value: Value, hours: number, who: typeof you | null = you): Stored => ({ value, at: ago(hours), by: who });
/** What is stored; of the rest the default holds. One was set by a release that knew it, and this one does not take it. */
const stored = new Map<string, Stored>([
  ["llm.provider", by("openrouter", 24 * 31, null)], ["llm.model", by("talker-large", 24 * 9)], ["llm.reasoning_effort", by("medium", 4)], ["media.describe.image.model", by("looker-1", 24 * 31, null)], ["cognition.quiet_seconds", by(1200, 26)],
  ["search.enabled", by(true, 24 * 9)], ["search.provider", by("brave", 24 * 200)], ["social.enabled", by(true, 24 * 20, theo)], ["presence.enabled", by(true, 24 * 40)], ["speech.stt.enabled", by(true, 24 * 20)], ["heartbeat.enabled", by(true, 24 * 9, theo)],
]);
/** What she started with, of those that are read at a start alone and were changed since. */
const started = new Map<string, Value>([["llm.reasoning_effort", "low"], ["cognition.quiet_seconds", 1800]]);

const fits = ({ kind, choices, least = null, most = null, whole = false, default: standard }: Told, value: Value) =>
  kind === "flag" ? typeof value === "boolean" : kind === "number" ? typeof value === "number" && value >= (least ?? -Infinity) && value <= (most ?? Infinity) && (!whole || Number.isInteger(value)) : typeof value === "string" && (standard !== null || !!value.trim()) && (!choices || choices.includes(value));
function told(of: Told): Setting {
  const is = stored.get(of.id), passed = !!is && !fits(of, is.value), value = is && !passed ? is.value : of.default, runs = started.get(of.id) ?? null;
  return { choices: null, least: null, most: null, whole: false, applies: sampleState.lacksModel && MODEL.includes(of.id) ? "at_once" : "next_start", more: null, readers: [], at_host: false, ...of, value, standard: !is, runs: runs === value || of.readers ? null : runs, runs_known: !of.readers, ignored: passed ? is.value : null, changed_at: is?.at ?? null, changed_by: is?.by ?? null };
}
export const settings = (): Whole<Setting> => ({ complete: true, items: DECLARED.map(told) });
/** What is set now, by the name of the setting. */
export const holds = (id: string) => told(DECLARED.find((s) => s.id === id)!).value;
export const layers = (): Whole<DoctrineLayer> => ({ complete: true, items: [{ id: "character", version: "3f9a1c", since: ago(31) }, { id: "law", version: "8.1.0", since: ago(31) }, { id: "practice", version: "8.1.0", since: ago(31) }] });

/** As it is before anything was set. */
export function unsetAll() {
  stored.clear();
  started.clear();
}
/** For how long she is away to start anew with the first model she is given. */
const AWAY_MS = 4_000;
function startsAnew() {
  if (sampleState.lacksModel && MODEL.every(holds)) setTimeout(() => { sampleState.lacksModel = false; sampleState.started = nowMs(); announce("manage"); }, AWAY_MS);
}
function put(of: Told, value: Value | null, who = you) {
  const was = told(of);
  // What ran before the first of the changes since the start runs on until the next one.
  if (was.applies === "next_start" && !started.has(of.id) && was.value !== null) started.set(of.id, was.value);
  record("setting", of.id, { by: who, before: stored.get(of.id)?.value ?? null, after: value });
  if (value === null) stored.delete(of.id);
  else stored.set(of.id, { value, at: now().toISOString(), by: who });
  if (MODEL.includes(of.id)) startsAnew();
}
/** Something else than what is set, as somebody else might choose it. */
const other = ({ value, choices, kind }: Setting): Value => (kind === "flag" ? !value : kind === "number" ? Number(value) + 60 : choices ? choices.find((c) => c !== value)! : `${value || "voice"}-2`);

/** Sets one or sets it back, in the order in which Nora looks. */
export function changeSetting(op: SetSetting | UnsetSetting): SettingChanged {
  const of = DECLARED.find((s) => s.id === op.subject), names = [op.subject];
  if (!of) return { reason: "no_such_setting", names };
  if (befalls("first")) { put(of, other(told(of)), theo); announce("manage"); }
  const current = stored.get(of.id)?.value ?? null;
  if (current !== op.seen) return { reason: "stale_revision", names, current };
  if (op.kind === "set_setting") {
    const { value } = op, will = (id: string) => (of.id === id ? value : told(DECLARED.find((s) => s.id === id)!).value);
    if (!fits(of, value)) return { reason: "not_allowed", names };
    if (will("llm.model") === "talker-small" && EFFORTS.indexOf(String(will("llm.reasoning_effort"))) > 3) return { reason: "clash", names, rule: { en: "The model does not think this much or this little.", "zh-Hant-HK": "這個模型不支援這麼高或這麼低的思考程度。", "zh-Hans": "这个模型不支持这么高或这么低的思考程度。" } };
  }
  put(of, op.kind === "set_setting" ? op.value : null);
  return { reason: null };
}
