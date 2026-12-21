import { t } from "../i18n";
import { nowMs } from "../now";
import { clock, hourMinute } from "../time";
import { lostSince, type Week } from "./data";
import { legAt, seenAt, type Leg, type Track } from "./movement";

/** Where someone is, was or was going, in words that never say more than is known. */
export function whereabouts(week: Week, track: Track, ms: number, live: boolean): { line: string; age: string } {
  const l = legAt(track, ms);
  if (!l) return { line: "", age: "" };
  const lost = live ? lostSince(track.person.id) : null;
  if (lost !== null) return { line: t("move.lost", { time: clock(iso(lost)) }), age: minutes(ms - lost, 1) };
  if (l.kind === "stay") return { line: week.nameOf(l.place!), age: live ? t("circle.justNow") : spanOf(l) };
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  if (!live) return { line: t("move.fromTo", { from, to }), age: spanOf(l) };
  if (l.by === "train") {
    const seen = seenAt(l, ms);
    return { line: t("move.train", { place: seen.name }), age: minutes(ms - seen.at) };
  }
  return { line: t(l.by === "foot" ? "move.walking" : "move.driving", { place: from, time: hourMinute(l.from) }), age: t("circle.live") };
}

const iso = (ms: number) => new Date(ms).toISOString();
const minutes = (ms: number, least = 0) => {
  const count = Math.max(least, Math.floor(ms / 60_000));
  return count < 1 ? t("circle.justNow") : t("circle.minutesAgo", { count });
};

/** From when to when, or since when while it still goes on. */
export function spanOf(l: { from: number; to: number }): string {
  return l.to > nowMs() ? t("circle.spanNow", { from: hourMinute(l.from) }) : t("circle.span", { from: hourMinute(l.from), to: hourMinute(l.to) });
}

export function legName(week: Week, l: Leg): string {
  if (l.kind === "stay") return week.nameOf(l.place!);
  const [from, to] = l.ends!.map(week.nameOf) as [string, string];
  return l.to > nowMs() ? t("move.from", { from }) : t("move.fromTo", { from, to });
}

export const legHow = (l: Leg) => (l.by === "train" ? t("move.byTrain") : l.by === "road" ? t("move.byRoad") : l.by === "foot" ? t("move.onFoot") : null);
