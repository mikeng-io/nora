import { t } from "../i18n";
import { nowMs } from "../now";
import { clock, hourMinute } from "../time";
import { useWeek, type Week } from "./data";
import { legAt, seenAt, type Leg, type Track } from "./movement";
import { knownUntil, patience, placed, signal } from "./signal";

/** Where someone is, was or was going, in words that never say more than is known. */
export function whereabouts(week: Week, track: Track, ms: number, live: boolean): { line: string; age: string } {
  const id = track.person.id;
  const { down, heard: all, sharing } = signal.get();
  const last = all.get(id);
  if (live && (down !== null || !last)) return { line: down === null && !sharing ? "" : t("circle.cantCheck"), age: "" };
  const until = knownUntil(id);
  const l = legAt(track, Math.min(ms, until));
  if (!l || l.from > until) return { line: live ? "" : t("circle.cantCheck"), age: "" };
  if (live && last!.stale) return { line: t("move.lost", { time: clock(new Date(last!.at).toISOString()) }), age: minutes(ms - last!.at, 1) };
  if (l.kind === "stay") return { line: week.nameOf(l.place!), age: live ? minutes(ms - last!.at) : spanOf(l, until, placed(id)) };
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  if (!live) return { line: l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to }), age: spanOf(l, until, placed(id)) };
  if (l.by === "train") {
    const seen = seenAt(l, until);
    return { line: t("move.train", { place: seen.name }), age: minutes(ms - seen.at) };
  }
  return { line: t(l.by === "foot" ? "move.walking" : "move.driving", { place: from, time: hourMinute(l.from) }), age: minutes(ms - last!.at) };
}

/** Where anyone is now, on a page that is not the map. Someone the read of positions leaves out does not share with the viewer. */
export function useWhereNow(): (person: string, ms: number) => string {
  const week = useWeek();
  const { down, sharing } = signal.use();
  return (person, ms) => {
    const track = week?.tracks(0).find((tr) => tr.person.id === person);
    if (track) return whereabouts(week!, track, ms, true).line;
    const how = sharing?.get(person);
    if (how === "not_sharing") return t("circle.notSharing");
    if (!sharing) return down === null ? "" : t("circle.cantCheck");
    return t(how || down !== null ? "circle.cantCheck" : "circle.notSharing");
  };
}

const minutes = (ms: number, least = 0) => {
  const count = Math.max(least, Math.floor(ms / 60_000));
  return count < 1 ? t("circle.justNow") : t("circle.minutesAgo", { count });
};

/** From when to when; since when while it is known to go on `still`; or up to when it was last seen going on. */
export function spanOf(l: { from: number; to: number }, until: number, still: boolean): string {
  const from = hourMinute(l.from);
  if (l.to <= until) return t("circle.span", { from, to: hourMinute(l.to) });
  return !still || until < nowMs() - patience() ? t("circle.spanSeen", { from, to: hourMinute(until) }) : t("circle.spanNow", { from });
}

/** A leg by where it was, or by where it began while its end is not known. */
export function legName(week: Week, l: Leg, until = nowMs()): string {
  if (l.kind === "stay") return week.nameOf(l.place!);
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  return l.to > until ? t("move.from", { from }) : t("move.fromTo", { from, to });
}

export const legHow = (l: Leg) => (l.by === "train" ? t("move.byTrain") : l.by === "road" ? t("move.byRoad") : l.by === "foot" ? t("move.onFoot") : null);
