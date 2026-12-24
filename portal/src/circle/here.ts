// Who is at which place at a moment. Now it is as Nora says it with each position, and before as the
// record of the day has it; the map, the list and a place's own page all take it from here.
import { store } from "../shell/store";
import { duration } from "../time";
import { t } from "../i18n";
import type { Week } from "./data";
import { startOf } from "./moment";
import { legAt, type Track } from "./movement";
import { knownUntil, placed, signal } from "./signal";
import { staysFor } from "./words";

export type When = { ms: number; day: number; live: boolean };

/** The place somebody is at, by its id. Nobody is put anywhere by a position that has gone quiet. */
export function whichPlace(week: Week, track: Track, { ms, day, live }: When): string | null {
  const id = track.person.id;
  if (day > 0 || !placed(id, ms)) return null;
  if (!live) return legAt(track, Math.min(ms, knownUntil(id)))?.place ?? null;
  const newest = signal.get().heard.get(id);
  return (newest && !newest.driving && week.placeNow(newest)?.id) || null;
}

/** How long somebody had been there by then; null where that is not known. */
export function lengthAt(track: Track, { ms, day, live }: When): string | null {
  if (live) { const newest = signal.get().heard.get(track.person.id); return newest ? staysFor(newest, ms) : null; }
  const l = legAt(track, Math.min(ms, knownUntil(track.person.id)));
  if (l?.kind !== "stay") return null;
  // What was going on at midnight had begun on another day.
  const from = l.since ?? l.from, time = duration(ms - from);
  return l.atLeast || (!l.since && from <= startOf(day)) ? t("move.atLeast", { time }) : time;
}

/** Those drawn on a place's mark now, by the place, in the order they stand. */
export const here = store<ReadonlyMap<string, readonly string[]>>(new Map());
