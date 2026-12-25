// Invented people, rooms and places for the sample data. Nothing here is anyone real.
import { now as clockNow } from "../../now";
export const UNIT = "unit-sample";

export const people = {
  you: { id: "person-you", name: "Ines" },
  theo: { id: "person-theo", name: "Theo" },
  mei: { id: "person-mei", name: "Mei" },
  ravi: { id: "person-ravi", name: "Ravi" },
};

export const rooms = {
  hikers: { id: "room-hikers", platform: "signal", unit: UNIT, unit_name: "Friends", unit_primary: true, name: "Sunday hikers", server: null },
  flat: { id: "room-flat", platform: "whatsapp", unit: UNIT, unit_name: "Friends", unit_primary: true, name: "Flat 12", server: null },
  crag: { id: "room-crag-general", platform: "discord", unit: UNIT, unit_name: "Friends", unit_primary: true, name: "#general", server: "Crag club" },
};

export const HOUR = 3_600_000;

/** A room as a row that came from it names it. */
export const roomRef = ({ id, name }: { id: string; name: string }) => ({ id, name });

/** A time some days from now, at an hour and minute of the local clock. */
export function at(days: number, hour: number, minute = 0, now = clockNow()): string {
  const d = new Date(now);
  d.setDate(d.getDate() + days);
  d.setHours(hour, minute, 0, 0);
  return d.toISOString();
}

export function ago(hours: number, now = clockNow()): string {
  return new Date(now.getTime() - hours * HOUR).toISOString();
}

/** Days until the next of a weekday (0 is Sunday), never today. */
export function nextWeekday(day: number, now = clockNow()): number {
  return ((day - now.getDay() + 7) % 7) || 7;
}

const source = { source: "sample", complete: true, failed: [] as string[] };

/** A read's envelope as the door answers it. */
export function ok<T>(payload: T, when = clockNow().toISOString()) {
  return { outcome: "ok" as const, when, from: source, scope: null, trace: null, payload };
}

export function nothing(when = clockNow().toISOString()) {
  return { outcome: "nothing_found" as const, when, from: source, scope: null, trace: null, payload: null };
}

export function page<T>(items: T[], order = "default") {
  return { items, order, complete: true, next_cursor: null };
}
