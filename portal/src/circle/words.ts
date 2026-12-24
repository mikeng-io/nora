import { language, t, type MessageKey } from "../i18n";
import { LAG } from "../api/queries";
import { nowMs } from "../now";
import { BRITISH, clock, duration, hourMinute, writer, yearOf } from "../time";
import { useWeek, type Week } from "./data";
import { dayOf, startOf } from "./moment";
import { legAt, type Heard, type Leg, type Track } from "./movement";
import { knownUntil, placed, signal } from "./signal";

/** Where someone is, and how old that is. Wherever the one is told, so is the other; `seen` says it beside a length of time, which it would else be taken for. */
type Said = { line: string; age: string; seen?: string };
export const told = ({ line, age, seen }: Said) => [line, seen ?? age].filter(Boolean).join(" · ");

/** How long somebody has been where they are, up to now; none of whoever is in no stay, or was not heard of lately. */
export function staysFor({ stay, stale }: Pick<Heard, "stay" | "stale">, ms: number): string | null {
  if (!stay || stale) return null;
  const time = duration(Math.max(0, ms - stay.since));
  return stay.atLeast ? t("move.atLeast", { time }) : time;
}

/** Where someone is, was or was going, in words that never say more than is known. */
export function whereabouts(week: Week, track: Track, ms: number, live: boolean): Said {
  if (live) return now(week, track, ms);
  const id = track.person.id, until = knownUntil(id), today = ms >= startOf(0);
  if (today && until <= startOf(0)) return { line: t("circle.cantCheck"), age: "" };
  const at = Math.min(ms, until), l = legAt(track, at);
  if (l) return { line: legName(week, l, until), age: spanOf(l, until, [id]) };
  // Only a day that was read whole says that somebody was not seen, or not yet.
  const { part } = week.day(dayOf(ms));
  if (part !== "whole") return { line: part === "partly" || part === "unread" ? t("circle.cantCheck") : "", age: "" };
  return { line: t(at >= (track.legs.at(-1)?.to ?? 0) && nowMs() - at < LAG ? "move.notYet" : "move.unseen"), age: "" };
}

/** Where someone is now and since when, told from their newest position alone, for the record of the day runs behind it. */
function now(week: Week, track: Track, ms: number): Said {
  const { down, heard, sharing } = signal.get(), last = heard.get(track.person.id);
  if (down !== null || !last) return { line: down === null && !sharing ? "" : t("circle.cantCheck"), age: "" };
  const age = ago(ms - last.at);
  if (last.stale) return { line: t("move.lost", { time: clock(new Date(last.at).toISOString()) }), age: ago(ms - last.at, 1) };
  if (last.driving) return { line: t("move.drivingNow"), age };
  const place = week.placeNow(last)?.name;
  const at = place && t("circle.togetherAt", { place }), time = staysFor(last, ms);
  if (time) return { line: `${at ?? t("move.onePlace")} · ${time}`, age, seen: ago(ms - last.at, 0, ["move.seenNow", "move.seenAgo"]) };
  return at ? { line: at, age } : { line: ago(ms - last.at, 0, ["move.seenNow", "move.seenAgo"]), age: "" };
}

/** Where anyone is now and how old that is, on a page that is not the map. Of someone whom the read of positions leaves out nothing is said, not even that they do not share. */
export function useWhereNow(): (person: string, ms: number) => string {
  const week = useWeek();
  const { down, sharing } = signal.use();
  return (person, ms) => {
    const track = week.tracks(0).find((tr) => tr.person.id === person);
    if (track) return told(whereabouts(week, track, ms, true));
    const how = sharing?.get(person);
    if (how === "not_sharing") return t("circle.notSharing");
    return how || down !== null ? t("circle.cantCheck") : "";
  };
}

/** How long ago that was: "Just now", "5 min ago", "8 h 40 min ago". */
const ago = (ms: number, least = 0, [soon, before] = ["circle.justNow", "circle.ago"] as [MessageKey, MessageKey]) => {
  const count = Math.max(least, Math.floor(ms / 60_000));
  return count < 1 ? t(soon) : t(before, { time: duration(count * 60_000) });
};

/** From when to when; since when, while it goes on for all of those who are in it; or up to when it was last seen going on. */
export function spanOf(l: Pick<Leg, "from" | "to" | "on" | "since">, until: number, who: string[]): string {
  if (l.on && who.every((id) => placed(id))) return t("circle.spanNow", { from: clock(new Date(l.since ?? l.from).toISOString()) });
  const span = { from: hourMinute(l.from), to: hourMinute(Math.min(l.to, until)) };
  return l.on === false && l.to <= until ? t("circle.span", span) : t("circle.spanSeen", span);
}

/** A leg by where it was, or by where it began while its end is not known. A place is called what it is called now. */
export function legName(week: Week, l: Leg, until = nowMs()): string {
  const somewhere = t("move.somewhere");
  if (l.kind === "stay") return (l.place && week.placeOf(l.place)?.name) || l.name || somewhere;
  const from = l.ends![0] ?? somewhere, to = l.ends![1] ?? somewhere;
  return l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to });
}

/** What a time without a position on a trip probably was, once it is over. It is a guess, and always says so. */
export const guessesOf = (l: Leg, until: number): string[] => (l.guessed ?? []).filter((g) => g.to <= until).map(({ names }) => {
  const of = (name: Record<string, string>) => name[language.get() === "zh-Hant-HK" ? "zh-Hant" : language.get()];
  const line = of(names.line) ?? Object.values(names.line)[0]!, from = of(names.from), to = of(names.to);
  return from && to ? t("move.probably", { line, from, to }) : t("move.probablyOn", { line });
});

const near = writer({ weekday: "short", day: "numeric", month: "short" }, BRITISH);
const far = writer({ weekday: "short", day: "numeric", month: "short", year: "numeric" }, BRITISH);
/** A day that is not today: a weekday alone would be any of them. */
export const dayWords = (ms: number) => (yearOf(ms) === yearOf(nowMs()) ? near : far)().format(ms);
