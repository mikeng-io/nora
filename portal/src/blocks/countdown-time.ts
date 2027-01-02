// Time left to an event, on the calendar that the page brings: the event's day and hour are
// meant there. The figure is computed from an injected `now` (epoch ms) so it is testable and
// the component can keep the clock to itself.

export type Remaining =
  | { kind: "days"; days: number }
  | { kind: "hours"; hours: number; minutes: number }
  | { kind: "today" }
  | { kind: "passed" };

const MINUTE = 60_000;
const DAY = 86_400_000;

/** Where the event's day and hour are meant: the date there at a moment, and the moment of a date and time there, NaN when it cannot be read. */
export type Calendar = { dateAt: (now: number) => string; instant: (date: string, time?: string) => number };

/** Whole calendar days from one YYYY-MM-DD to a later one (both read as UTC dates, so no clock enters). */
function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY);
}

/**
 * Calendar days to a later day (tomorrow is "1 day" at any hour); hours and minutes on the day
 * itself; "today" once it has started, which without a time is at 00:00; "passed" from the next
 * day. null when the target cannot be read.
 */
export function remaining(date: string, time: string | undefined, now: number, calendar: Calendar): Remaining | null {
  const target = calendar.instant(date, time);
  if (!Number.isFinite(target) || !Number.isFinite(now)) return null;
  const today = calendar.dateAt(now);
  if (date > today) {
    // A day with no time that is still ahead of today's date is a whole number of days away.
    return { kind: "days", days: daysBetween(today, date) };
  }
  const diff = target - now;
  if (diff > 0) {
    const total = Math.ceil(diff / MINUTE);
    return { kind: "hours", hours: Math.floor(total / 60), minutes: total % 60 };
  }
  return date === today ? { kind: "today" } : { kind: "passed" };
}
