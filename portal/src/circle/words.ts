import { inLanguage, t, type MessageKey } from "../i18n";
import { nowMs } from "../now";
import { clock, hourMinute } from "../time";
import { useWeek, type Week } from "./data";
import { dayOf, startOf } from "./moment";
import { legAt, legOf, seenAt, type Leg, type Track } from "./movement";
import { goesOn, knownUntil, LAG, lived, patience, signal } from "./signal";

/** Where someone is, and how old that is. Wherever the one is told, so is the other. */
type Said = { line: string; age: string };
export const told = ({ line, age }: Said) => [line, age].filter(Boolean).join(" · ");

/** Where someone is, was or was going, in words that never say more than is known. */
export function whereabouts(week: Week, track: Track, ms: number, live: boolean): Said {
  if (live) return now(week, track, ms);
  const id = track.person.id, until = knownUntil(id), today = ms >= startOf(0);
  if (today && until <= startOf(0)) return { line: t("circle.cantCheck"), age: "" };
  const day = lived(track), at = Math.min(ms, until), l = legAt(day, at);
  if (l) return { line: legName(week, l, until), age: spanOf(l, until, goesOn(id, l)) };
  // Only a day that was read whole says that somebody was not seen, or not yet.
  const { part } = week.day(dayOf(ms));
  if (part !== "whole") return { line: part === "partly" || part === "unread" ? t("circle.cantCheck") : "", age: "" };
  return { line: t(at >= (day.legs.at(-1)?.to ?? 0) && nowMs() - at < LAG ? "move.notYet" : "move.unseen"), age: "" };
}

/**
 * Where someone is now, told from their newest position alone, for the record of the day runs behind it.
 * A place is named only while that position lies on its ground.
 */
function now(week: Week, track: Track, ms: number): Said {
  const { down, heard, sharing } = signal.get(), last = heard.get(track.person.id);
  if (down !== null || !last) return { line: down === null && !sharing ? "" : t("circle.cantCheck"), age: "" };
  const age = minutes(ms - last.at);
  if (last.stale) return { line: t("move.lost", { time: clock(new Date(last.at).toISOString()) }), age: minutes(ms - last.at, 1) };
  const l = legOf(lived(track), last);
  if (l?.by === "train" && l.stops.length > 1) {
    const seen = seenAt(l, last.at);
    return { line: t("move.train", { place: seen.name }), age: minutes(ms - seen.at) };
  }
  if (last.driving) {
    const from = l?.kind === "trip" && l.ends![0];
    return { line: from ? t("move.driving", { place: from, time: hourMinute(l.from) }) : t("move.drivingNow"), age };
  }
  const place = week.placeAt(last.place)?.name ?? (l?.kind === "stay" ? l.name : null);
  return place ? { line: place, age } : { line: minutes(ms - last.at, 0, ["move.seenNow", "move.seenAgo"]), age: "" };
}

/** Where anyone is now and how old that is, on a page that is not the map. Someone the read of positions leaves out does not share with the viewer. */
export function useWhereNow(): (person: string, ms: number) => string {
  const week = useWeek();
  const { down, sharing } = signal.use();
  return (person, ms) => {
    const track = week.tracks(0).find((tr) => tr.person.id === person);
    if (track) return told(whereabouts(week, track, ms, true));
    const how = sharing?.get(person);
    if (how === "not_sharing") return t("circle.notSharing");
    if (!sharing) return down === null ? "" : t("circle.cantCheck");
    return t(how || down !== null ? "circle.cantCheck" : "circle.notSharing");
  };
}

const minutes = (ms: number, least = 0, [soon, ago] = ["circle.justNow", "circle.minutesAgo"] as [MessageKey, MessageKey]) => {
  const count = Math.max(least, Math.floor(ms / 60_000));
  return count < 1 ? t(soon) : t(ago, { count });
};

/** From when to when; since when while it is known to go on `still`; or up to when it was last seen going on, unless that was elsewhere. */
export function spanOf(l: { from: number; to: number }, until: number, still: boolean | null): string {
  const from = hourMinute(l.from);
  if (l.to <= until) return t("circle.span", { from, to: hourMinute(l.to) });
  if (still === null) return t("circle.spanFrom", { from });
  return !still || until < nowMs() - patience() ? t("circle.spanSeen", { from, to: hourMinute(until) }) : t("circle.spanNow", { from });
}

/** A leg by where it was, or by where it began while its end is not known. A place is called what it is called now. */
export function legName(week: Week, l: Leg, until = nowMs()): string {
  const somewhere = t("move.somewhere");
  if (l.kind === "stay") return (l.place && week.placeOf(l.place)?.name) || l.name || somewhere;
  const from = l.ends![0] ?? somewhere, to = l.ends![1] ?? somewhere;
  return l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to });
}

export const legHow = (l: Leg) => (l.by === "train" ? t("move.byTrain") : l.by === "driving" ? t("move.byRoad") : null);

const near = inLanguage((l) => new Intl.DateTimeFormat(l === "en" ? "en-GB" : l, { weekday: "short", day: "numeric", month: "short" }));
const far = inLanguage((l) => new Intl.DateTimeFormat(l === "en" ? "en-GB" : l, { weekday: "short", day: "numeric", month: "short", year: "numeric" }));
/** A day that is not today: a weekday alone would be any of them. */
export const dayWords = (ms: number) => (new Date(ms).getFullYear() === new Date(nowMs()).getFullYear() ? near : far)().format(ms);
