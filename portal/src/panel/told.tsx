import { useQuery } from "@tanstack/react-query";
import { BookOpenText, CircleQuestionMark, FileText, Heart, Image, LoaderCircle, MessageCircle, Moon, PenLine, SlidersHorizontal, Sparkles, UserPlus, type LucideIcon } from "lucide-react";
import { panel, type Act, type Changed, type Deed, type Many, type Pass, type PassItem, type SetRates } from "../api/panel";
import { inLanguage, t } from "../i18n";
import { nameOf } from "../shell/people";
import { calendarDay, dateOfDay, hourMinute, writtenDay } from "../time";
import { addressOfWay, nameOfService } from "./Connections";
import type { PageName } from "./names";
import { counted, Is, took } from "./parts";
import { inShort } from "./Price";
import { declared, valued } from "./Setting";
import * as words from "./words";
import { en, type Word } from "./words";

/* What one thing of the audit log says of itself, in a sentence of the page's own words: what happened, what came of it, how it ended and what somebody can do. */

/** Chinese has a space beside a number or a name in other letters, and none between two of its own: what is filled in is one or the other. */
const close = (text: string) => text.replace(/([\p{Script=Han}）」”]) (?=[\p{Script=Han}「“])/gu, "$1");
const p = (...of: Parameters<typeof words.p>) => close(words.p(...of)), pn = (...of: Parameters<typeof words.pn>) => close(words.pn(...of));

const joined = inLanguage((l) => new Intl.ListFormat(l === "en" ? "en-GB" : l, { type: "conjunction" }));
/** Some things in one breath: "a, b and c". */
const all = (said: string[]) => joined().format(said).replace(/([和及])(?=\d)/g, "$1 ");
/** What something of this kind is called, and one without a word of its own something else. */
const kindOf = (of: string, kind: string) => (`${of}.${kind}` in en || `${of}.${kind}.one` in en ? `${of}.${kind}` : `${of}.other`);
const many = ({ kind, count }: Many) => pn(kindOf("log.new", kind) as "log.new.other", count, { count: counted(count) });
/** What was new for it, counted, and where nobody counted, what it was about at all. */
const newsOf = ({ woken_by, occasion }: PassItem) => (woken_by?.length ? all(woken_by.map(many)) : p(occasion === "review" ? "log.new.review" : "log.new.untold"));
/** The same for the page of one, where what is not known is said. */
export const wasNew = (of: PassItem) => (of.woken_by === null ? null : of.woken_by.length ? all(of.woken_by.map(many)) : p("log.nothing"));
export const lookedIn = (kind: string) => p(kindOf("log.looked", kind) as Word);
export const changedIn = (kind: string) => p(kindOf("log.changed", kind) as Word);
const looksOf = ({ looked_at }: PassItem) => (looked_at.length ? p("log.looked", { where: all(looked_at.map(({ kind }) => lookedIn(kind))) }) : null);

/** A moment as a row of another one tells it: with its day where that is not the same, today too, for a time alone would be taken for one of the row's own day. */
const beside = (at: string, other: string) => { const ms = Date.parse(at), day = calendarDay(ms), time = hourMinute(ms); return day === calendarDay(Date.parse(other)) ? time : p("log.onDay", { time, day: writtenDay(dateOfDay(day)) }); };
const messages = ({ woken_by }: PassItem) => woken_by?.find((x) => x.kind === "message")?.count ?? 1;
const cutOff = ({ outcome, reason }: PassItem) => outcome === "failed" && reason === "restarted";
/** What happened. */
export function headOf(row: Deed): string {
  if (row.what === "act") return p(`did.${row.act}`);
  const { kind, outcome, of } = row, again = of.taken_up_again;
  if (kind === null) return p("did.unnamed");
  if (cutOff(of)) return again ? p("log.brokeOff.again", { time: beside(again.began_at, of.began_at) }) : p("log.brokeOff");
  if (kind === "reflection") return p(`log.reflection.${outcome === "silent" ? "done" : outcome}`, { new: newsOf(of) });
  const end = outcome === "failed" && (of.reason === "not_delivered" || of.sent === "not_arrived") ? "lost" : outcome;
  return kind === "own" ? p(`log.own.${end}`) : pn(`log.answer.${end}`, messages(of));
}
/** What came of it, or else what it was at. */
export function moreOf(row: Deed): string | null {
  if (row.what === "act" || row.kind === null) return null;
  const { kind, outcome, of } = row, looks = looksOf(of);
  if (cutOff(of)) return said([kind === "answer" ? pn("log.answer.was", messages(of)) : p(`log.${kind}.was`, { new: newsOf(of) }), looks]);
  if (kind === "reflection" && outcome === "done") return keptOf(of);
  return outcome === "failed" && of.taken_up_again ? said([looks, p("log.takenUp", { time: beside(of.taken_up_again.began_at, of.began_at) })]) : looks;
}
const said = (sentences: (string | null)[]) => sentences.filter(Boolean).join(t("join.sentences"));
function keptOf({ kept: { claims, intentions } }: PassItem): string {
  if (claims && intentions) return pn("log.kept.both", claims, { more: counted(intentions) });
  return claims ? pn("log.kept.claims", claims) : intentions ? pn("log.kept.intentions", intentions) : p("log.kept.none");
}

const MARKS: Record<NonNullable<Pass["kind"]> | Act["act"], LucideIcon> = { answer: MessageCircle, reflection: Moon, own: Sparkles, document_made: FileText, document_revised: PenLine, picture_made: Image, followed: UserPlus, liked: Heart };
export function MarkOf({ row }: { row: Deed | Changed }) {
  const Icon = row.what === "change" ? (row.change === "version" ? BookOpenText : SlidersHorizontal) : row.what === "act" ? MARKS[row.act] : row.kind ? MARKS[row.kind] : CircleQuestionMark;
  return <Icon className="i" aria-hidden="true" />;
}
/** Who did it: she herself, a person, or what made it where that was nobody. */
export const whoOf = (row: Deed | Changed) => (row.what !== "change" ? "Nora" : row.by ? nameOf(row.by) : p(row.process ? `did.process.${row.process}` : "did.atHost"));

/** The setting that was changed, while this release still has it. Null: it has none of that name. */
export function useSetting(id: string | null) {
  const { data } = useQuery({ ...panel.settings, refetchOnMount: false, enabled: !!id });
  return id && data ? (data.payload?.items.find((s) => s.id === id) ?? null) : undefined;
}
/** Of a price all of what was set is told, and of the rest a value. */
export const isRates = (it: Changed["after"]): it is SetRates => typeof it === "object" && it !== null;
/** From what to what, in the words of what was changed. Of a setting nothing stored means that the default holds, and of a price that none was set here. Of the rest it was not told. */
function fromTo({ change, subject, before, after }: Changed, one: ReturnType<typeof useSetting>) {
  if (before === after || (change !== "setting" && change !== "price" && (before === null || after === null))) return null;
  const says = one ? declared(one) : { name: subject, about: "", choices: {}, unit: null };
  const say = (v: Changed["after"]) => (isRates(v) ? inShort(v) : v !== null ? valued(v, says) : change === "price" ? p("price.notSet") : one && one.default !== null ? p("log.default", { value: valued(one.default, says) }) : p("set.default"));
  return { from: say(before), to: say(after) };
}
export function useFromTo(of: Changed | null) { const one = useSetting(of?.change === "setting" ? of.subject : null), moved = of && fromTo(of, one); return moved && p("did.fromTo", moved); }
/** What a change was of, by the name that people know. One without such a name is no name for anybody, and is told as that. */
function nameOfChanged({ change, subject, name }: Changed, one: ReturnType<typeof useSetting>): string | null {
  if (change === "setting") return one ? declared(one).name : null;
  if (change === "feature") return subject === "gallery" ? t("manage.nora.feature.gallery") : name;
  if (change === "price") return name ?? subject;
  if (change.startsWith("manager_")) return name ?? t("graph.somebody");
  return change.startsWith("room_") || change.startsWith("group_") ? (name ?? t("room.unnamed")) : nameOfService(subject, name);
}
/** A change as a sentence, in every place that names it. One that failed is not told as if it had been done. */
export function ChangeLine({ of, called = "Nora" }: { of: Changed; called?: string }) {
  const { change, group, before, after, outcome } = of, one = useSetting(change === "setting" ? of.subject : null), moved = fromTo(of, one), what = nameOfChanged(of, one);
  if (change === "version") return <>{moved ? p("log.version", moved) : p("change.version")}</>;
  // Until her settings are read none of them has a name.
  if (what === null) return <>{p(change === "setting" && one === undefined ? "log.setting" : "log.nameless")}</>;
  if (change === "price" && after === null) return <>{p("change.priceBack", { what })}</>;
  if (moved && (change === "setting" || (change === "feature" && before !== null))) return <>{p("log.set", { what, ...moved })}</>;
  const says = outcome === "failed" && `log.not.${change}` in en ? `log.not.${change}` : `change.${change}`;
  return <>{says in en ? p(says as Word, { what, where: group ? (group.name ?? t("room.unnamed")) : called }) : p("log.nameless")}</>;
}

/** Why a change failed, as it is said once that is over: what to do about it stands with the connection. */
const WHY: Record<NonNullable<Changed["reason"]>, Word> = {
  turned_away: "con.why.turned_away", other_account: "con.why.other_account", left: "con.why.left", not_allowed: "con.why.not_allowed", at_host: "con.why.at_host", not_offered: "con.why.not_offered",
  no_answer: "deed.why.no_answer", waiting: "deed.why.waiting", lapsed: "deed.why.lapsed", failed: "deed.why.failed", stale_revision: "deed.why.stale_revision", not_connected: "deed.why.not_connected", no_such_attempt: "deed.why.no_such_attempt",
};
/** `waited`: for how many seconds no model had answered, where its calls are read. */
export function whyOf(row: Deed | Changed, waited?: number | null): string | null {
  if (row.outcome !== "failed") return null;
  if (row.what === "change") return row.reason && p(WHY[row.reason] ?? "deed.why.failed", { name: nameOfService(row.subject, row.name) });
  if (row.what === "act") return p("log.why.error");
  return row.of.reason === "provider_timeout" && waited ? p("log.why.waited", { time: took(waited) }) : p(kindOf("log.why", row.of.reason ?? "error").replace(/other$/, "error") as Word);
}
/** How it ended, in a word. */
export const Ended = ({ row }: { row: Deed | Changed }) => {
  if (row.outcome === "failed") return <Is mood="bad">{p("did.outcome.failed")}</Is>;
  if (row.outcome === "silent") return <Is mood="soft">{p("did.outcome.silent")}</Is>;
  if (row.outcome === "running") return <Is mood="soft" mark={LoaderCircle}>{p("did.outcome.running")}</Is>;
  if (row.outcome === "unknown") return <Is mood="soft" mark={CircleQuestionMark}>{p("did.outcome.unknown")}</Is>;
  if (row.what !== "pass" || !row.of.sent) return <Is mood="ok">{p("did.outcome.done")}</Is>;
  const { sent } = row.of;
  return <Is mood={sent === "arrived" ? "ok" : sent === "uncertain" ? "soft" : "bad"}>{p(`did.sent.${sent}`)}</Is>;
};
/** The same with why it failed, or from when it counts. */
export function Result({ row, waited }: { row: Deed | Changed; waited?: number | null }) {
  const why = whyOf(row, waited), one = useSetting(row.what === "change" && row.change === "setting" ? row.subject : null);
  if (why) return <Is mood="bad">{p("log.failed", { why })}</Is>;
  // Only while it is so: what was set last week counts since the start after it.
  if (row.what === "change" && row.outcome === "done" && one && one.runs !== null && (row.after ?? one.default) === one.value) return <Is mood="ok">{p("log.done.nextStart")}</Is>;
  return <Ended row={row} />;
}

const AT_PROVIDER: (PassItem["reason"])[] = ["provider_error", "provider_timeout", "rate_limited"];
/** Where somebody can do something about it, by a fixed list, for whoever may open that page. */
export function wayOut(row: Deed | Changed, pages: PageName[]): { to: string; says: string } | null {
  if (row.outcome !== "failed" || !pages.includes("connections") || row.what === "act") return null;
  if (row.what === "change") return `log.not.${row.change}` in en ? { to: addressOfWay(row.subject), says: p("log.see.connection") } : null;
  return AT_PROVIDER.includes(row.of.reason) || row.of.reason === "not_delivered" ? { to: "/panel/connections", says: p("log.see.connections") } : null;
}
