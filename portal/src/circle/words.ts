import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs } from "../now";
import { clock, hourMinute } from "../time";
import { useWeek, type Week } from "./data";
import { legAt, seenAt, type Leg, type Track } from "./movement";
import { knownUntil, lostSince, placed, signal } from "./signal";

/** Where someone is, was or was going, in words that never say more than is known. */
export function whereabouts(week: Week, track: Track, ms: number, live: boolean): { line: string; age: string } {
  const id = track.person.id;
  if (live && !placed(id)) return { line: t(signal.get().hidden.has(id) ? "circle.notSharing" : "circle.cantCheck"), age: "" };
  const until = knownUntil(id);
  const l = legAt(track, Math.min(ms, until));
  if (!l) return { line: "", age: "" };
  const lost = live ? lostSince(id) : null;
  if (lost !== null) return { line: t("move.lost", { time: clock(new Date(lost).toISOString()) }), age: minutes(ms - lost, 1) };
  const taken = signal.get().heard.get(id)?.at;
  const heard = taken === undefined ? "" : minutes(ms - taken);
  if (l.kind === "stay") return { line: week.nameOf(l.place!), age: live ? heard : spanOf(l, until) };
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  if (!live) return { line: l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to }), age: spanOf(l, until) };
  if (l.by === "train") {
    const seen = seenAt(l, ms);
    return { line: t("move.train", { place: seen.name }), age: minutes(ms - seen.at) };
  }
  return { line: t(l.by === "foot" ? "move.walking" : "move.driving", { place: from, time: hourMinute(l.from) }), age: heard };
}

/** Where anyone is now, on a page that is not the map: someone the map does not have is not sharing, or cannot be told. */
export function useWhereNow(): (person: string, ms: number) => string {
  const week = useWeek();
  const failed = useQuery(q.week).isError;
  const { down, hidden } = signal.use();
  return (person, ms) => {
    const track = week?.tracks(0).find((tr) => tr.person.id === person);
    if (track) return whereabouts(week!, track, ms, true).line;
    return t(hidden.has(person) || (week && !failed && down === null && !signal.get().unsure.has(person)) ? "circle.notSharing" : "circle.cantCheck");
  };
}

const minutes = (ms: number, least = 0) => {
  const count = Math.max(least, Math.floor(ms / 60_000));
  return count < 1 ? t("circle.justNow") : t("circle.minutesAgo", { count });
};

/** From when to when; since when while it still goes on; or up to when it was last seen going on. */
export function spanOf(l: { from: number; to: number }, until = nowMs()): string {
  const from = hourMinute(l.from);
  if (l.to <= until) return t("circle.span", { from, to: hourMinute(l.to) });
  return until < nowMs() - 60_000 ? t("circle.spanSeen", { from, to: hourMinute(until) }) : t("circle.spanNow", { from });
}

/** A leg by where it was, or by where it began while its end is not known. */
export function legName(week: Week, l: Leg, until = nowMs()): string {
  if (l.kind === "stay") return week.nameOf(l.place!);
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  return l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to });
}

export const legHow = (l: Leg) => (l.by === "train" ? t("move.byTrain") : l.by === "road" ? t("move.byRoad") : l.by === "foot" ? t("move.onFoot") : null);
