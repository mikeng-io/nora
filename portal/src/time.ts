import { inLanguage, t } from "./i18n";
import { now as clockNow } from "./now";

const DAY = 86_400_000;
/** The day before the month, as everywhere else in the portal. */
const BRITISH = (l: string) => (l === "en" ? "en-GB" : l);

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

const hm = inLanguage((l) => new Intl.DateTimeFormat(l, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }));
const weekday = inLanguage((l) => new Intl.DateTimeFormat(l, { weekday: "short" }));
const dayMonth = inLanguage((l) => new Intl.DateTimeFormat(BRITISH(l), { day: "numeric", month: "short" }));
const dayMonthYear = inLanguage((l) => new Intl.DateTimeFormat(BRITISH(l), { day: "numeric", month: "short", year: "numeric" }));
/** A day with its year, unless it is this one. */
const dated = (then: Date, now: Date) => (then.getFullYear() === now.getFullYear() ? dayMonth : dayMonthYear)().format(then);
const relative = inLanguage((l) => new Intl.RelativeTimeFormat(l, { numeric: "auto" }));

/** When something happens or happened, as short as the distance from now allows. */
export function clock(iso: string, now = clockNow()): string {
  const then = new Date(iso);
  const days = Math.round((startOfDay(then) - startOfDay(now)) / DAY);
  if (days === 0) return hm().format(then);
  if (Math.abs(days) < 7) return `${weekday().format(then)} ${hm().format(then)}`;
  return dated(then, now);
}

/** How old something is: "5 minutes ago", "3 days ago". */
export function age(iso: string, now = clockNow()): string {
  const seconds = (new Date(iso).getTime() - now.getTime()) / 1000;
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["day", 86_400], ["hour", 3_600], ["minute", 60],
  ];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative().format(Math.round(seconds / size), unit);
  }
  return t("time.justNow");
}

const lengths = { minute: 60_000, hour: 3_600_000, day: DAY } as const;
const spans = inLanguage((l) => Object.fromEntries(Object.keys(lengths).map((unit) => [unit, new Intl.NumberFormat(l, { style: "unit", unit, unitDisplay: "long" })])) as Record<keyof typeof lengths, Intl.NumberFormat>);
/** How long something went on, in the one unit that says it best: "47 minutes", "3 days". */
export function lasted(ms: number): string {
  const unit = ms >= 2 * DAY ? "day" : ms >= 1.5 * lengths.hour ? "hour" : "minute";
  return spans()[unit].format(Math.max(1, Math.round(ms / lengths[unit])));
}

/** Only the time of day, for a list that already says which day it is. */
export const hourMinute = (ms: number) => hm().format(ms);

const dayName = inLanguage((l) => new Intl.DateTimeFormat(l, { weekday: "long" }));
/** A day's name, long or short. */
export const weekdayOf = (ms: number, long = false) => (long ? dayName : weekday)().format(ms);

/** A day for a heading: its name within a week, its date beyond. */
export function dayLabel(ms: number, now = clockNow()): string {
  const days = Math.round((startOfDay(new Date(ms)) - startOfDay(now)) / DAY);
  return Math.abs(days) < 7 ? dayName().format(ms) : dated(new Date(ms), now);
}

/** A day that a list is parted by: today and yesterday by those words, and with its year when it is not this one. */
export function dayHeading(ms: number, now = clockNow()): string {
  const days = Math.round((startOfDay(new Date(ms)) - startOfDay(now)) / DAY);
  if (days === 0 || days === -1) return relative().format(days, "day").replace(/^\p{Ll}/u, (c) => c.toUpperCase());
  return new Date(ms).getFullYear() === now.getFullYear() || Math.abs(days) < 7 ? dayLabel(ms, now) : dayMonthYear().format(ms);
}

const wholeDay = (more: Intl.DateTimeFormatOptions) => inLanguage((l) => new Intl.DateTimeFormat(BRITISH(l), { day: "numeric", month: "long", timeZone: "UTC", ...more }));
const written = { near: wholeDay({}), far: wholeDay({ year: "numeric" }), nearLong: wholeDay({ weekday: "long" }), farLong: wholeDay({ weekday: "long", year: "numeric" }) };

/** A date written as YYYY-MM-DD, in the reader's words and with its year unless it is this one. One no calendar has stays as it was written. */
export function writtenDay(date: string, long = false, now = clockNow()): string {
  const ms = Date.parse(`${date}T00:00:00Z`);
  if (Number.isNaN(ms) || new Date(ms).toISOString().slice(0, 10) !== date) return date;
  const near = date.startsWith(`${now.getFullYear()}-`);
  return written[`${near ? "near" : "far"}${long ? "Long" : ""}`]().format(ms);
}
