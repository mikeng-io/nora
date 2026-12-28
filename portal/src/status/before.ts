// The days before of each part. By itself, for the menu on every page tells only of now.
import type { Schemas } from "../api/client";
import { calendarDay, onDay } from "../time";
import type { HealthPart, PartState } from "./vitals";

/** A stretch that was not well, or not known, newest first. What is not listed was well for as long as `covers` says. */
export type Interruption = Schemas["InterruptionItem"];
/** A stretch shorter than this does not make a day one on which something was wrong. */
const COUNTS = 5 * 60_000;
export const DAYS = 90;

export type Past = Pick<Schemas["CoveredPagePayload_InterruptionItem_"], "items" | "covers">;
/** A day that nobody measured has no state. */
export type Day = { at: number; state: Exclude<PartState, "unknown"> | null };

/** From when on it is known what a part was, or null where nothing is. */
const knownFrom = ({ first_recorded_at }: HealthPart, { covers }: Past) => (first_recorded_at ? Math.max(Date.parse(first_recorded_at), Date.parse(covers.since)) : null);

/** Whether a stretch was already so when what is told begins, so that nobody can say when it began. */
export const fromBefore = ({ first_recorded_at }: HealthPart, { covers }: Past, { since }: Interruption) => { const first = Date.parse(covers.since); return Date.parse(since) <= first && !(first_recorded_at && Date.parse(first_recorded_at) >= first); };

/** When what is so now began. One that is a day old is told by the days before alone, and one from before those by nobody. */
export function begun(part: HealthPart, past: Past | null | undefined): number | null {
  if (part.state === "ok") return null;
  if (part.since) return Date.parse(part.since);
  const going = past?.items.find((s) => s.until === null && s.state === part.state);
  return going && !fromBefore(part, past!, going) ? Date.parse(going.since) : null;
}

/** The last days, oldest first, each by what it was for more than a few minutes. Of what came after the time an answer speaks for nothing is known. A day works only if most of it was measured, today as far as it has come. */
export function days(part: HealthPart, past: Past, now: number): Day[] {
  const from = knownFrom(part, past) ?? Infinity, told = Date.parse(past.covers.until), today = calendarDay(now);
  const day = (n: number) => onDay(today - n);
  return Array.from({ length: DAYS }, (_, i) => {
    const at = day(DAYS - 1 - i), over = Math.min(day(DAYS - 2 - i), now), begins = Math.max(at, from), ends = Math.min(over, told);
    const lasted = (...states: PartState[]) => past.items.filter((s) => states.includes(s.state)).reduce((sum, s) => sum + Math.max(0, Math.min(ends, s.until ? Date.parse(s.until) : ends) - Math.max(begins, Date.parse(s.since))), 0);
    if (lasted("unavailable") >= COUNTS) return { at, state: "unavailable" };
    if (lasted("unavailable", "degraded") >= COUNTS) return { at, state: "degraded" };
    return { at, state: (ends - begins - lasted("unknown")) * 2 > over - at ? "ok" : null };
  });
}
