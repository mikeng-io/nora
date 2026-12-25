import type { Schemas, ThreadItem } from "../api/client";
import { dated, notOver } from "../circle/data";
import { eventTime } from "../circle/Events";
import { t } from "../i18n";
import { dayOrClock } from "../time";
import { eventOf } from "./event";

/** When something holds, as Nora was told, seen from now: when it begins, then until when it goes on. Null when nobody said, and once it is over. */
export function spanTime({ since, until }: Pick<Schemas["ClaimItem"], "since" | "until">, now: number): string | null {
  if (since && Date.parse(since) > now) return dayOrClock(since);
  return until && Date.parse(until) > now ? t("span.until", { time: dayOrClock(until, true) }) : null;
}

/** When a thread's matter takes place: by its event, or by the span of the situation it is. Null once that is over, for it is not to come. */
export function threadTime(thread: ThreadItem, now: number): string | null {
  const day = dated(eventOf(thread));
  return day ? (notOver(day) ? eventTime(day) : null) : spanTime(thread, now);
}
