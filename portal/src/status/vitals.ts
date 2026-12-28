import { Refused, Unavailable, Unserved, type Schemas } from "../api/client";
import { calendarDay, onDay } from "../time";

/** One part of Nora that is switched on: `platform.signal`, `messages`, `positions`. Of a person's place in it nothing is said, so what is null is only that. */
export type HealthPart = Schemas["RecordedHealthPart"] & { /** That nothing is known of it yet, and that this is no fault (`atPresent`). */ yet?: true };
export type PartState = HealthPart["state"];
/** A stretch that was not well, or not known, newest first. What is not listed was well for as long as `covers` says. */
export type Interruption = Schemas["InterruptionItem"];

const MINUTE = 60_000, OLD = 5 * MINUTE;
/** A stretch shorter than this does not make a day one on which something was wrong. */
const COUNTS = 5 * MINUTE;
export const DAYS = 90;

/** The parts in the order people think of them. One that this page does not know yet comes last. */
const GROUPS = {
  hears: ["platform.", "messages", "voice", "transcription"],
  thinks: ["model", "reflection"],
  reaches: ["positions", "activity", "social", "files", "computer"],
  enters: ["sign_in"],
  other: [""],
};
export type Group = keyof typeof GROUPS;

export function grouped(parts: HealthPart[]): [Group, HealthPart[]][] {
  const place = (id: string): [Group, number] => {
    for (const [group, ids] of Object.entries(GROUPS)) { const i = ids.findIndex((k) => (k.endsWith(".") ? id.startsWith(k) : id === k)); if (i >= 0) return [group as Group, i]; }
    return ["other", 0];
  };
  return (Object.keys(GROUPS) as Group[]).map((group): [Group, HealthPart[]] => [group, parts.filter((p) => place(p.id)[0] === group).sort((a, b) => place(a.id)[1] - place(b.id)[1] || a.id.localeCompare(b.id))]).filter(([, all]) => all.length);
}

/** Whether an answer is too old to say anything of now. */
export const old = (when: string, now: number) => now - Date.parse(when) > OLD;
/** What is so now, which an answer that grew old while the page was open does not say. */
export function atPresent({ when, payload }: Schemas["health.list"], now: number): HealthPart[] {
  const parts = (payload?.items ?? []).map((p): HealthPart => (old(when, now) ? { ...p, state: "unknown", reason: null, since: when } : p));
  // That she takes messages is written down for as long as she runs, and how her model is only once it has answered her, or has failed her for a few minutes. So where the one is known and the other is not, nobody has had an answer since she started: in a quiet house for hours.
  return parts.some((p) => p.id === "messages" && p.state === "ok") ? parts.map((p) => (p.id === "model" && p.state === "unknown" ? { ...p, yet: true } : p)) : parts;
}

/** She was asked properly and no answer came. One that carries a time is her own answer, that she cannot tell. */
export const silent = (error: unknown) => error instanceof Unavailable && !error.when && !(error instanceof Refused || error instanceof Unserved);

/** What decides whether she can answer people: her model and her work on messages, as far as each is there. */
export const hers = (parts: HealthPart[]) => parts.filter((p) => p.id === "model" || p.id === "messages");

/** How she is as a whole: whether she can answer people, that she takes messages and has yet to answer the first since she started, that nobody can say, or that she gives no answer at all. */
export type HerState = "awake" | "fresh" | "unavailable" | "unknown" | "silent";
/** Told from what decides that; null while it is being read. */
export function herState({ data, error }: { data?: Schemas["health.list"] | undefined; error: unknown }, now: number): HerState | null {
  if (error) return silent(error) ? "silent" : "unknown";
  if (!data) return null;
  const parts = hers(atPresent(data, now));
  if (parts.some((p) => p.state === "unavailable")) return "unavailable";
  if (parts.some((p) => p.yet)) return "fresh";
  return parts.length && parts.every((p) => p.state !== "unknown") ? "awake" : "unknown";
}

/** What is wrong, by how much it weighs: every state that some part is in, but the good one, and but what only has yet to show. */
export const faults = (parts: HealthPart[]) =>
  (["unavailable", "degraded", "unknown"] as const).map((state) => ({ state, parts: parts.filter((p) => p.state === state && !p.yet) })).filter((f) => f.parts.length);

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
