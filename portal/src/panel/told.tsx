import { useQuery } from "@tanstack/react-query";
import { BookOpenText, CircleQuestionMark, FileText, Heart, Image, LoaderCircle, MessageCircle, Moon, PenLine, SlidersHorizontal, Sparkles, UserPlus, type LucideIcon } from "lucide-react";
import { panel, type Act, type Changed, type Deed, type Many, type Outcome, type Pass, type PassItem, type SetRates } from "../api/panel";
import { inLanguage, t } from "../i18n";
import { nameOf } from "../shell/people";
import { calendarDay, dateOfDay, hourMinute, writtenDay } from "../time";
import { nameOfService } from "./Connections";
import { counted, Is, took, type Mood } from "./parts";
import { inShort } from "./Price";
import { declared, valued } from "./Setting";
import { addressOfWay } from "./wayAddress";
import * as words from "./words";
import { en, type Word } from "./words";

/* What one thing of the audit log says of itself, in a sentence of the page's own words: what happened, what came of it, how it ended and what somebody can do. */

/** Chinese has a space beside a number or a name in other letters, and none between two of its own: what is filled in is one or the other. */
const close = (text: string) => text.replace(/([\p{Script=Han}）」”]) (?=[\p{Script=Han}「“])/gu, "$1");
const p = (...of: Parameters<typeof words.p>) => close(words.p(...of)), pn = (...of: Parameters<typeof words.pn>) => close(words.pn(...of));

const joined = inLanguage((l) => new Intl.ListFormat(l === "en" ? "en-GB" : l, { type: "conjunction" }));
/** Some things in one breath: "a, b and c". */
const all = (said: string[]) => joined().format(said).replace(/([和及])(?=\d)/g, "$1 ");
/** What this page has for a word of Nora's, and nothing for one that it doesn't know, for a newer Nora may say more than this version has words for. What is missing here is told as not known: never as the nearest word, and least of all as done. */
export const known = <K extends string, T>(all: Record<K, T>, said: string | null | undefined): T | undefined => (said && Object.hasOwn(all, said) ? all[said as K] : undefined);
/** How something stands: a mark with its word. */
type Look = [mood: Mood, word: Word, mark?: LucideIcon];
const NOT_KNOWN: Look = ["soft", "log.notKnown", CircleQuestionMark];
export const Shown = ({ as: [mood, word, mark] = NOT_KNOWN }: { as: Look | undefined }) => <Is mood={mood} {...(mark && { mark })}>{p(word)}</Is>;

const ENDS: Record<Outcome, Look> = { done: ["ok", "did.outcome.done"], silent: ["soft", "did.outcome.silent"], failed: ["bad", "did.outcome.failed"], running: ["soft", "did.outcome.running", LoaderCircle], unknown: NOT_KNOWN };
export const SENT: Record<NonNullable<PassItem["sent"]>, Look> = { arrived: ["ok", "did.sent.arrived"], partly: ["bad", "did.sent.partly"], not_arrived: ["bad", "did.sent.not_arrived"], uncertain: ["soft", "did.sent.uncertain"] };
const KINDS: Record<NonNullable<Pass["kind"]>, LucideIcon> = { answer: MessageCircle, reflection: Moon, own: Sparkles };
const ACTS: Record<Act["act"], LucideIcon> = { document_made: FileText, document_revised: PenLine, picture_made: Image, followed: UserPlus, liked: Heart };
/** What each change is one of. */
const CHANGES: Record<Changed["change"], "setting" | "price" | "connection" | "feature" | "place" | "person" | "version"> = {
  setting: "setting", price: "price", feature: "feature", version: "version", manager_given: "person", manager_taken: "person",
  credential_given: "connection", credential_replaced: "connection", connected: "connection", disconnected: "connection", paused: "connection", resumed: "connection",
  room_added: "place", room_changed: "place", room_moved: "place", room_removed: "place", group_added: "place", group_changed: "place",
};
export const sortOf = ({ change }: Changed) => known(CHANGES, change);
const PROCESSES: Record<NonNullable<Changed["process"]>, Word> = { release: "did.process.release", roster: "did.process.roster", service: "did.process.service" };
const REASONS: Record<NonNullable<PassItem["reason"]>, Word> = {
  restarted: "log.why.restarted", provider_error: "log.why.provider_error", provider_timeout: "log.why.provider_timeout", rate_limited: "log.why.rate_limited", not_delivered: "log.why.not_delivered", refused: "log.why.refused", error: "log.why.error",
};
const endOf = ({ outcome }: { outcome: Outcome }): Outcome => (known(ENDS, outcome) ? outcome : "unknown");

/** How many there were of each sort that this page has a word for. All the others together are something else, and one of which there was none is left out. */
function counts(of: "log.new" | "log.looked" | "log.changed", all: Many[] | null): { word: string; count: number }[] {
  const n = new Map<string, number>();
  for (const { kind, count } of all ?? []) { const word = wordFor(of, kind); if (count > 0) n.set(word, (n.get(word) ?? 0) + count); }
  return [...n].map(([word, count]) => ({ word, count }));
}
const wordFor = (of: "log.new" | "log.looked" | "log.changed", kind: string | null) => (`${of}.${kind}` in en || `${of}.${kind}.one` in en ? `${of}.${kind}` : `${of}.other`);
const news = (of: PassItem) => counts("log.new", of.took_up).map(({ word, count }) => pn(word as "log.new.other", count, { count: counted(count) }));
/** What was new for it, counted, and where nobody counted, what it was about at all. */
const newsOf = (of: PassItem) => { const said = news(of); return said.length ? all(said) : p(of.occasion === "review" ? "log.about.review" : "log.about.new"); };
/** The same for the page of one, where what is not known is said. */
export const wasNew = (of: PassItem) => { const said = news(of); return of.took_up === null ? null : said.length ? all(said) : p("log.nothing"); };
export const lookedIn = (kind: string | null) => p(wordFor("log.looked", kind) as Word);
export const changedIn = (kind: string | null) => p(wordFor("log.changed", kind) as Word);
/** What it looked something up in, and how often. */
export const looksOf = (of: PassItem) => counts("log.looked", of.looks).map(({ word, count }) => ({ where: p(word as Word), count }));
const lookedOf = (of: PassItem) => { const looks = looksOf(of); return looks.length ? p("log.looked", { where: all(looks.map(({ where }) => where)) }) : null; };

/** A moment as a row of another one tells it: with its day where that is not the same, today too, for a time alone would be taken for one of the row's own day. */
const beside = (at: string, other: string) => { const ms = Date.parse(at), day = calendarDay(ms), time = hourMinute(ms); return day === calendarDay(Date.parse(other)) ? time : p("log.onDay", { time, day: writtenDay(dateOfDay(day)) }); };
const messages = ({ took_up }: PassItem) => took_up?.find((x) => x.kind === "message")?.count || 1;
export const cutOff = ({ outcome, reason }: PassItem) => outcome === "failed" && reason === "restarted";
/** What happened. */
export function headOf(row: Deed): string {
  if (row.what === "act") return p(known(ACTS, row.act) ? `did.${row.act}` : "log.newer");
  const { kind, of } = row, outcome = endOf(row), again = of.taken_up_again;
  if (kind === null) return p("did.unnamed");
  if (!known(KINDS, kind)) return p("log.newer");
  if (cutOff(of)) return again ? p("log.brokeOff.again", { time: beside(again.began_at, of.began_at) }) : p("log.brokeOff");
  if (kind === "reflection") return p(`log.reflection.${outcome === "silent" ? "done" : outcome}`, { new: newsOf(of) });
  const end = outcome === "failed" && (of.reason === "not_delivered" || of.sent === "not_arrived") ? "lost" : outcome;
  return kind === "own" ? p(`log.own.${end}`) : pn(`log.answer.${end}`, messages(of));
}
/** What came of it, or else what it was at. */
export function moreOf(row: Deed): string | null {
  if (row.what === "act") return null;
  const { kind, outcome, of } = row, looks = lookedOf(of);
  if (kind === null || !known(KINDS, kind)) return looks;
  if (cutOff(of)) return said([kind === "answer" ? pn("log.answer.was", messages(of)) : p(`log.${kind}.was`, { new: newsOf(of) }), looks]);
  if (kind === "reflection" && outcome === "done") return keptOf(of);
  return outcome === "failed" && of.taken_up_again ? said([looks, p("log.takenUp", { time: beside(of.taken_up_again.began_at, of.began_at) })]) : looks;
}
const said = (sentences: (string | null)[]) => sentences.filter(Boolean).join(t("join.sentences"));
function keptOf({ kept: { claims, intentions } }: PassItem): string {
  if (claims && intentions) return pn("log.kept.both", claims, { more: counted(intentions) });
  return claims ? pn("log.kept.claims", claims) : intentions ? pn("log.kept.intentions", intentions) : p("log.kept.none");
}

export function MarkOf({ row }: { row: Deed | Changed }) {
  const Icon = (row.what === "act" ? known(ACTS, row.act) : row.what === "pass" ? known(KINDS, row.kind) : sortOf(row) && (sortOf(row) === "version" ? BookOpenText : SlidersHorizontal)) ?? CircleQuestionMark;
  return <Icon className="i" aria-hidden="true" />;
}
/** Who did it: she herself, a person, or what made it where that was nobody. */
export const whoOf = (row: Deed | Changed) => (row.what !== "change" ? "Nora" : row.by ? nameOf(row.by) : p(row.process ? (known(PROCESSES, row.process) ?? "log.notKnown") : "did.atHost"));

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
function nameOfChanged(of: Changed, one: ReturnType<typeof useSetting>): string | null {
  const { subject, name } = of, sort = sortOf(of);
  if (sort === "setting") return one ? declared(one).name : null;
  if (sort === "feature") return subject === "gallery" ? t("manage.nora.feature.gallery") : name;
  if (sort === "price") return name ?? subject;
  if (sort === "version") return "Nora";
  if (sort === "person") return name ?? t("graph.somebody");
  return sort === "place" ? (name ?? t("room.unnamed")) : sort ? nameOfService(subject, name) : null;
}
/** A change as a sentence, in every place that names it. One that failed, and one of which it isn't known yet, is not told as if it had been done. */
export function ChangeLine({ of, called = "Nora" }: { of: Changed; called?: string }) {
  const { change, group, before, after } = of, sort = sortOf(of), end = endOf(of), one = useSetting(sort === "setting" ? of.subject : null), moved = fromTo(of, one), what = nameOfChanged(of, one);
  // Until her settings are read none of them has a name. Of one without a name that isn't done it isn't said that anything was changed.
  if (what === null) return <>{p(end !== "done" ? "log.newer" : sort === "setting" && one === undefined ? "log.setting" : "log.nameless")}</>;
  if (end !== "done") { const how = end === "failed" ? "log.not" : "log.began"; return <>{p((sort === "connection" ? `${how}.${change}` : `${how}.other`) as Word, { what })}</>; }
  if (sort === "version") return <>{moved ? p("log.version", moved) : p("change.version")}</>;
  if (sort === "price" && after === null) return <>{p("change.priceBack", { what })}</>;
  if (moved && (sort === "setting" || (sort === "feature" && before !== null))) return <>{p("log.set", { what, ...moved })}</>;
  return <>{p(`change.${change}` as Word, { what, where: group ? (group.name ?? t("room.unnamed")) : called })}</>;
}

/** Why a change failed, as it is said once that is over: what to do about it stands with the connection. */
const WHY: Record<NonNullable<Changed["reason"]>, Word> = {
  turned_away: "con.why.turned_away", other_account: "con.why.other_account", left: "con.why.left", not_allowed: "con.why.not_allowed", at_host: "con.why.at_host", not_offered: "con.why.not_offered",
  no_answer: "deed.why.no_answer", waiting: "deed.why.waiting", lapsed: "deed.why.lapsed", failed: "deed.why.failed", stale_revision: "deed.why.stale_revision", not_connected: "deed.why.not_connected", no_such_attempt: "deed.why.no_such_attempt",
};
/** `waited`: for how many seconds no model had answered, where its calls are read. */
export function whyOf(row: Deed | Changed, waited?: number | null): string | null {
  if (row.outcome !== "failed") return null;
  if (row.what === "change") return row.reason && p(known(WHY, row.reason) ?? "deed.why.failed", { name: nameOfService(row.subject, row.name) });
  if (row.what === "act") return p("log.why.error");
  return row.of.reason === "provider_timeout" && waited ? p("log.why.waited", { time: took(waited) }) : p(known(REASONS, row.of.reason) ?? "log.why.error");
}
/** How it ended. Of what this version has no name for it isn't said that it went well. */
function endLook(row: Deed | Changed): Look {
  if (row.outcome !== "done") return known(ENDS, row.outcome) ?? NOT_KNOWN;
  if (row.what === "act" ? !known(ACTS, row.act) : row.what === "change" ? !sortOf(row) : row.kind !== null && !known(KINDS, row.kind)) return NOT_KNOWN;
  return row.what === "pass" && row.of.sent ? (known(SENT, row.of.sent) ?? NOT_KNOWN) : ENDS.done;
}
export const wentWell = (row: Deed | Changed) => endLook(row)[0] === "ok";
export const Ended = ({ row }: { row: Deed | Changed }) => <Shown as={endLook(row)} />;
/** The same with why it failed, or from when it counts. */
export function Result({ row, waited }: { row: Deed | Changed; waited?: number | null }) {
  const why = whyOf(row, waited), one = useSetting(row.what === "change" && row.change === "setting" ? row.subject : null);
  if (why) return <Is mood="bad">{p("log.failed", { why })}</Is>;
  // Only while it is so: what was set last week counts since the start after it.
  if (row.what === "change" && row.outcome === "done" && one && one.runs !== null && (row.after ?? one.default) === one.value) return <Is mood="ok">{p("log.done.nextStart")}</Is>;
  return <Ended row={row} />;
}

const AT_PROVIDER: (PassItem["reason"])[] = ["provider_error", "provider_timeout", "rate_limited"];
/** Where somebody can do something about it, by a fixed list. `keys`: whether they may manage her connections, for nobody else can. */
export function wayOut(row: Deed | Changed, keys: boolean): { to: string; says: string } | null {
  if (row.outcome !== "failed" || !keys || row.what === "act") return null;
  if (row.what === "change") return sortOf(row) === "connection" ? { to: addressOfWay(row.subject), says: p("log.see.connection") } : null;
  return AT_PROVIDER.includes(row.of.reason) || row.of.reason === "not_delivered" ? { to: "/panel/connections", says: p("log.see.connections") } : null;
}
