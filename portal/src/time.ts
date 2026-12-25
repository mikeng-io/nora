// Every hour, day and date of the page, told by the clock of the installation's zone wherever the device is.
import { inLanguage, language, t } from "./i18n";
import { now as clockNow, nowMs } from "./now";
import { zone } from "./zone";

const MINUTE = 60_000, QUARTER = 15 * MINUTE, DAY = 86_400_000;
/** The day before the month, as everywhere else in the portal. */
export const BRITISH = (l: string) => (l === "en" ? "en-GB" : l);

/** What writes a time in the reader's language and the installation's zone, made once for each. */
export function writer(as: Intl.DateTimeFormatOptions, tag: (language: string) => string = (l) => l): () => Intl.DateTimeFormat {
  const made = new Map<string, Intl.DateTimeFormat>();
  return () => {
    const l = language.get(), timeZone = zone.get(), key = `${l} ${timeZone}`;
    if (!made.has(key)) made.set(key, new Intl.DateTimeFormat(tag(l), { timeZone, ...as }));
    return made.get(key)!;
  };
}

const hands = writer({ year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", hourCycle: "h23" }, () => "en-US");
const shifts = new Map<number, number>();
zone.subscribe(() => shifts.clear());
/** How far the zone is ahead of UTC at a moment. Clocks are only ever changed at a quarter of an hour, so each quarter is asked for once. */
function ahead(ms: number): number {
  const at = Math.floor(ms / QUARTER) * QUARTER;
  if (Number.isNaN(at)) return NaN;
  if (!shifts.has(at)) {
    const [month, day, year, hour, minute] = hands().formatToParts(at).filter((p) => p.type !== "literal").map((p) => Number(p.value)) as [number, number, number, number, number];
    shifts.set(at, Date.UTC(year, month - 1, day, hour, minute) - at);
  }
  return shifts.get(at)!;
}

/** What the clock on the wall there shows at a moment, written as if it were UTC, so that days and hours can be reckoned with. */
export const wall = (ms: number) => ms + ahead(ms);
/** The moment at which that clock shows this. What it leaves out in spring is counted on from before, and what it shows twice is the first. */
export function fromWall(shown: number): number {
  const before = shown - ahead(shown - DAY), after = shown - ahead(shown + DAY);
  return wall(before) === shown || wall(after) !== shown ? before : after;
}

/** A day by its number in the calendar: the next one is one more, be it 23 hours long or 25. */
export const calendarDay = (ms: number) => Math.floor(wall(ms) / DAY);
/** When such a day begins, or when its clock shows so many minutes past midnight. */
export const onDay = (day: number, minutes = 0) => fromWall(day * DAY + minutes * MINUTE);
/** Its date, as YYYY-MM-DD, and the day that a date is. */
export const dateOfDay = (day: number) => new Date(day * DAY).toISOString().slice(0, 10);
export const dayOfDate = (date: string) => Date.parse(`${date}T00:00:00Z`) / DAY;
/** How many minutes past midnight the clock shows. */
export const minuteOf = (ms: number) => (wall(ms) - calendarDay(ms) * DAY) / MINUTE;
export const yearOf = (ms: number) => new Date(wall(ms)).getUTCFullYear();
/** The same calendar, for what counts down to a day and an hour as they were written. */
export const calendar = {
  dateAt: (ms: number) => dateOfDay(calendarDay(ms)),
  instant: (date: string, time = "00:00") => fromWall(Date.parse(`${date}T${time}:00Z`)),
};

const zoneName = writer({ timeZoneName: "longGeneric" }, BRITISH);
/** What the zone is called in the reader's language, while the device's own clock shows another time; otherwise null. */
export function elsewhere(ms = nowMs()): string | null {
  if (ahead(ms) === -new Date(ms).getTimezoneOffset() * MINUTE) return null;
  return zoneName().formatToParts(ms).find((p) => p.type === "timeZoneName")!.value;
}

const hm = writer({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const weekday = writer({ weekday: "short" });
const dayMonth = writer({ day: "numeric", month: "short" }, BRITISH);
const dayMonthYear = writer({ day: "numeric", month: "short", year: "numeric" }, BRITISH);
/** A day with its year, unless it is this one. */
const dated = (then: number, now: Date) => (yearOf(then) === yearOf(now.getTime()) ? dayMonth : dayMonthYear)().format(then);
const daysTo = (then: number, now: Date) => calendarDay(then) - calendarDay(now.getTime());
const relative = inLanguage((l) => new Intl.RelativeTimeFormat(l, { numeric: "auto" }));

/** When something happens or happened, as short as the distance from now allows. */
export function clock(iso: string, now = clockNow()): string {
  const then = Date.parse(iso), days = daysTo(then, now);
  if (days === 0) return hm().format(then);
  if (Math.abs(days) < 7) return `${weekday().format(then)} ${hm().format(then)}`;
  return dated(then, now);
}

/** From when to when something went on, with the day it began: "Thu 19:02–19:20". */
export function stretch(from: string, to: string, now = clockNow()): string {
  const [a, b] = [Date.parse(from), Date.parse(to)], hours = (ms: number) => (Math.abs(daysTo(ms, now)) < 7 ? clock(new Date(ms).toISOString(), now) : `${dated(ms, now)} ${hm().format(ms)}`);
  if (b - a < MINUTE) return hours(a);
  return `${hours(a)}–${calendarDay(a) === calendarDay(b) ? hm().format(b) : hours(b)}`;
}

/** How old something is: "5 minutes ago", "3 days ago". Days are those of the calendar, so yesterday is never the day before it. */
export function age(iso: string, now = clockNow()): string {
  const then = Date.parse(iso), seconds = (then - now.getTime()) / 1000, days = daysTo(then, now);
  if (Math.abs(seconds) >= 86_400 && days) return relative().format(days, "day");
  for (const [unit, size] of [["hour", 3_600], ["minute", 60]] as const) {
    if (Math.abs(seconds) >= size) return relative().format(Math.round(seconds / size), unit);
  }
  return t("time.justNow");
}

const lengths = { minute: MINUTE, hour: 3_600_000, day: DAY } as const;
const spans = inLanguage((l) => Object.fromEntries(Object.keys(lengths).map((unit) => [unit, new Intl.NumberFormat(l, { style: "unit", unit, unitDisplay: "long" })])) as Record<keyof typeof lengths, Intl.NumberFormat>);
/** How long something went on, in the one unit that says it best: "47 minutes", "3 days". */
export function lasted(ms: number): string {
  const unit = ms >= 2 * DAY ? "day" : ms >= 1.5 * lengths.hour ? "hour" : "minute";
  return spans()[unit].format(Math.max(1, Math.round(ms / lengths[unit])));
}

/** How long something has gone on, short and to the minute: "1 h 20 min", "2 d 5 h". */
export function duration(ms: number): string {
  const minutes = Math.max(1, Math.floor(ms / MINUTE)), hours = Math.floor(minutes / 60), days = Math.floor(hours / 24);
  if (days) return hours % 24 ? t("length.daysHours", { days, hours: hours % 24 }) : t("length.daysShort", { days });
  if (hours) return minutes % 60 ? t("length.hoursMinutes", { hours, minutes: minutes % 60 }) : t("length.hoursShort", { hours });
  return t("length.minutesShort", { minutes });
}

/** Only the time of day, for a list that already says which day it is. */
export const hourMinute = (ms: number) => hm().format(ms);

const dayName = writer({ weekday: "long" });
/** A day's name, long or short. */
export const weekdayOf = (ms: number, long = false) => (long ? dayName : weekday)().format(ms);

/** A day for a heading: its name within a week, its date beyond. */
export function dayLabel(ms: number, now = clockNow()): string {
  return Math.abs(daysTo(ms, now)) < 7 ? dayName().format(ms) : dated(ms, now);
}

/** The last moment before an end, for what ends at midnight ends with the day before. */
export const lastOf = (iso: string) => Date.parse(iso) - 1;
/** An instant in a few words. One at the very start or end of a day stands for that day alone, and an end at midnight for the day before. */
export function dayOrClock(iso: string, ends = false, now = clockNow()): string {
  const day = minuteOf(Date.parse(iso)) % (24 * 60 - 1) < 1;
  return day ? dayLabel(ends ? lastOf(iso) : Date.parse(iso), now) : clock(iso, now);
}

/** A day that a list is parted by: today and yesterday by those words, and with its year when it is not this one. */
export function dayHeading(ms: number, now = clockNow()): string {
  const days = daysTo(ms, now);
  if (days === 0 || days === -1) return relative().format(days, "day").replace(/^\p{Ll}/u, (c) => c.toUpperCase());
  return dayLabel(ms, now);
}

const wholeDay = (more: Intl.DateTimeFormatOptions) => writer({ day: "numeric", month: "long", timeZone: "UTC", ...more }, BRITISH);
const written = { near: wholeDay({}), far: wholeDay({ year: "numeric" }), nearLong: wholeDay({ weekday: "long" }), farLong: wholeDay({ weekday: "long", year: "numeric" }) };

/** A date written as YYYY-MM-DD, in the reader's words and with its year unless it is this one. One no calendar has stays as it was written. */
export function writtenDay(date: string, long = false, now = clockNow()): string {
  const ms = Date.parse(`${date}T00:00:00Z`);
  if (Number.isNaN(ms) || new Date(ms).toISOString().slice(0, 10) !== date) return date;
  const near = date.startsWith(`${yearOf(now.getTime())}-`);
  return written[`${near ? "near" : "far"}${long ? "Long" : ""}`]().format(ms);
}
