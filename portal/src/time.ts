import { locale } from "./i18n";
import { now as clockNow } from "./now";

const DAY = 86_400_000;

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

const hm = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const weekday = new Intl.DateTimeFormat(locale, { weekday: "short" });
const dayMonth = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short" });
const relative = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });

/** When something happens or happened, as short as the distance from now allows. */
export function clock(iso: string, now = clockNow()): string {
  const t = new Date(iso);
  const days = Math.round((startOfDay(t) - startOfDay(now)) / DAY);
  if (days === 0) return hm.format(t);
  if (Math.abs(days) < 7) return `${weekday.format(t)} ${hm.format(t)}`;
  return dayMonth.format(t);
}

/** How old something is: "5 minutes ago", "3 days ago". */
export function age(iso: string, now = clockNow()): string {
  const seconds = (new Date(iso).getTime() - now.getTime()) / 1000;
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["day", 86_400], ["hour", 3_600], ["minute", 60],
  ];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit);
  }
  return relative.format(0, "minute");
}

/** Only the time of day, for a list that already says which day it is. */
export const hourMinute = (ms: number) => hm.format(ms);

const dayName = new Intl.DateTimeFormat(locale, { weekday: "long" });
/** A day's name, long or short. */
export const weekdayOf = (ms: number, long = false) => (long ? dayName : weekday).format(ms);

/** A day for a heading: its name within a week, its date beyond. */
export function dayLabel(ms: number, now = clockNow()): string {
  const days = Math.round((startOfDay(new Date(ms)) - startOfDay(now)) / DAY);
  return Math.abs(days) < 7 ? dayName.format(ms) : dayMonth.format(ms);
}
