// The one time the whole map shows (docs/design/web/map.md): now, a minute of a past day, or a
// day ahead; and who or which place is looked at. Every part of the page reads it from here.
import { useEffect, useState } from "react";
import { sampled } from "../api/demo";
import type { LngLat } from "../api/proposed";
import { nowMs } from "../now";
import { store } from "../shell/store";
import { zone } from "../zone";
import { calendarDay, dateOfDay, dayOfDate as numbered, minuteOf, onDay } from "../time";

export type Kind = "people" | "events" | "places";
export type View = {
  day: number; live: boolean; playing: boolean;
  /** The one person, place or event looked at. An event is named by its thread. */
  who: string | null; place: string | null; event: string | null;
  /** What is being put on the map, if anything. */
  adding: "event" | "place" | null;
  /** The kinds taken off the map and its list for now. */
  hidden: readonly Kind[];
  /** Points to have in view instead of what the rest of the view would show. */
  look: LngLat[] | null;
};

/** Now, with everyone in view. */
export const startView: View = { day: 0, live: true, playing: false, who: null, place: null, event: null, adding: null, hidden: [], look: null };
export const view = store(startView);
export const change = (to: Partial<View>) => {
  const was = view.get();
  if (Object.entries(to).some(([k, v]) => was[k as keyof View] !== v)) view.set({ ...was, ...to });
};

export const MINUTE = 60_000;

const today = () => calendarDay(nowMs());
/** When the clock shows so many minutes past midnight on a day. */
export const atTime = (day: number, minutes: number) => onDay(today() + day, minutes);
export const startOf = (day: number) => atTime(day, 0);
export const dayOf = (ms: number) => calendarDay(ms) - today();
/** A day as it is asked for: its date, YYYY-MM-DD. What was read is kept under it, so it stays that day's when the next one begins. */
export const dateOf = (day: number) => dateOfDay(today() + day);
/** Which day a date is. */
export const dayOfDate = (date: string) => numbered(date) - today();
/** Today's date, told again when the next day begins, and at once when the days turn out to be those of another zone. */
export function useToday(): string {
  const [today, setToday] = useState(() => dateOf(0)), there = zone.use();
  useEffect(() => {
    const tell = () => setToday(dateOf(0));
    tell();
    const timer = setInterval(tell, 5_000);
    return () => clearInterval(timer);
  }, [there]);
  return today;
}

let at = nowMs();
/** Told whenever a hand moves the moment within the same day, so that what is said of it follows at once. */
const turned = store(at);
/** The moment shown. */
export const instant = () => (view.get().live ? nowMs() : at);

/** The span the scrubber covers on a day, from midnight to midnight: today ends at now. */
export const span = (day: number): [number, number] => [startOf(day), day === 0 ? nowMs() : startOf(day + 1) - MINUTE];

/** Show a moment; the last minute of today is now itself. */
export function seek(ms: number, playing = false) {
  const day = dayOf(ms);
  const [from, to] = span(day);
  at = Math.min(to, Math.max(from, ms));
  turned.set(at);
  change({ day, live: day === 0 && ms >= to - MINUTE, playing });
}

const NOBODY = { who: null, place: null, event: null, adding: null, look: null };
export const pickPerson = (who: string) => change({ ...NOBODY, who, ...(view.get().day > 0 && { day: 0, live: true }) });
export const pickPlace = (place: string) => change({ ...NOBODY, place });
/** An event is still to come, so a day gone by gives way to now. */
export const pickEvent = (event: string) => change({ ...NOBODY, event, ...(view.get().day <= 0 && { day: 0, live: true, playing: false }) });
export const showEveryone = () => change(NOBODY);
/** What can be put on the map. An event has no route yet. */
export const ADDS: readonly ["event" | "place", ...("event" | "place")[]] = sampled ? ["event", "place"] : ["place"];
export const startAdding = (adding: "event" | "place") => change({ ...NOBODY, adding, day: 0, live: true, playing: false });
export const toggleKind = (kind: Kind) => {
  const { hidden } = view.get();
  change({ hidden: hidden.includes(kind) ? hidden.filter((k) => k !== kind) : [...hidden, kind] });
};
/** The ground under the pin while something is being added. */
export const spot = store<LngLat | null>(null);
/** Whether the city cannot be drawn, so that no spot can be chosen on it. */
export const undrawn = store(false);
/** Look at a stretch of a day, at one of its moments. */
export function showAt(ms: number, look: (LngLat | null | undefined)[]) {
  seek(ms);
  const there = look.filter((at): at is LngLat => !!at);
  change({ look: there.length ? there : null });
}

export function showDay(day: number) {
  if (day === 0) return change({ day, live: true, playing: false, look: null });
  // A day gone by keeps the time of day that was shown, or opens at noon; a day ahead has no time of its own.
  const was = view.get();
  at = Math.min(span(day)[1], atTime(day, day > 0 || was.day > 0 || was.live ? 12 * 60 : minuteOf(at)));
  change({ day, live: false, playing: false, look: null, event: null, adding: null, ...(day > 0 && { who: null, place: null }) });
}

/** Plays the day from where it stands, or once it is over from its beginning: `from` is when somebody first moved. */
export function play(from: number) {
  const { day, live } = view.get();
  const [first, to] = span(day);
  if (live || at >= to - MINUTE) at = Math.max(first, Math.min(from, to));
  change({ live: false, playing: true, look: null });
}
export const pause = () => change({ playing: false });

/** Minutes of the day passed in a second of replay: slow enough to follow someone, quick through the still hours. */
const WALK = 7;
const REST = 95;
let pace = REST;

/** Run the replay on by one frame. It stops at the end of the day, and today's runs into now. */
export function advance(dt: number, moving: (ms: number) => boolean) {
  const { day, playing } = view.get();
  if (!playing) return;
  const near = [0, 4, 9].some((m) => moving(at + m * MINUTE));
  pace += ((near ? WALK : REST) - pace) * (1 - Math.exp(-dt / (near ? 110 : 420)));
  at += (dt / 1000) * pace * MINUTE;
  const end = span(day)[1];
  if (at < end) return;
  at = end;
  change(day === 0 ? { live: true, playing: false } : { playing: false });
}

/** The moment shown, read again as it moves: often in a replay, once a second otherwise. */
export function useInstant(): number {
  const { playing } = view.use();
  const [ms, setMs] = useState(instant);
  useEffect(() => {
    const read = () => setMs(instant());
    read();
    const timer = setInterval(read, playing ? 120 : 1000);
    const offs = [view.subscribe(read), turned.subscribe(read)];
    return () => (clearInterval(timer), offs.forEach((off) => off()));
  }, [playing]);
  return ms;
}
