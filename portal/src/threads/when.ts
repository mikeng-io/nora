import type { Schemas, ThreadItem } from "../api/client";
import { dated, notOver } from "../circle/data";
import { eventTime } from "../circle/Events";
import { t } from "../i18n";
import { clock, dayLabel, minuteOf } from "../time";
import { eventOf } from "./event";

/** An instant in a few words. One at the very start or end of a day stands for that day alone. */
const instant = (iso: string) => (minuteOf(Date.parse(iso)) % (24 * 60 - 1) < 1 ? dayLabel(Date.parse(iso)) : clock(iso));

/** When something holds, as Nora was told, seen from now: when it begins, then until when it goes on. Null when nobody said, and once it is over. */
export function spanTime({ since, until }: Pick<Schemas["ClaimItem"], "since" | "until">, now: number): string | null {
  if (since && Date.parse(since) > now) return instant(since);
  return until && Date.parse(until) > now ? t("span.until", { time: instant(until) }) : null;
}

/** When a thread's matter takes place: by its event, or by the span of the situation it is. Null once that is over, for it is not to come. */
export function threadTime(thread: ThreadItem, now: number): string | null {
  const day = dated(eventOf(thread));
  return day ? (notOver(day) ? eventTime(day) : null) : spanTime(thread, now);
}
