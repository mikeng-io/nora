import { Refused, Unavailable, Unserved, type Schemas } from "../api/client";

/** One part of Nora that is switched on: `platform.signal`, `messages`, `positions`. Of a person's place in it nothing is said, so what is null is only that. */
export type HealthPart = Schemas["RecordedHealthPart"];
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
export const atPresent = ({ when, payload }: Schemas["health.list"], now: number): HealthPart[] =>
  (payload?.items ?? []).map((p) => (old(when, now) ? { ...p, state: "unknown", reason: null, since: when } : p));

/** She was asked properly and no answer came. */
export const silent = (error: unknown) => error instanceof Unavailable && !(error instanceof Refused || error instanceof Unserved);

/** What decides whether she can answer people: her model and her work on messages, as far as each is there. */
export const hers = (parts: HealthPart[]) => parts.filter((p) => p.id === "model" || p.id === "messages");

/** How she is as a whole: whether she can answer people, that nobody can say, or that she gives no answer at all. */
export type HerState = "awake" | "unavailable" | "unknown" | "silent";
/** Null until it was read. */
export function herState({ data, error, errorUpdateCount }: { data?: Schemas["health.list"] | undefined; error: unknown; errorUpdateCount: number }, now: number): HerState | null {
  // A read that failed and is being made again has not been answered yet.
  if (silent(error) || (!data && !error && errorUpdateCount > 0)) return "silent";
  if (!data) return error ? "unknown" : null;
  const parts = hers(atPresent(data, now));
  if (parts.some((p) => p.state === "unavailable")) return "unavailable";
  return parts.length && parts.every((p) => p.state !== "unknown") ? "awake" : "unknown";
}

/** What is wrong, by how much it weighs: every state that some part is in, but the good one. */
export const faults = (parts: HealthPart[]) =>
  (["unavailable", "degraded", "unknown"] as const).map((state) => ({ state, parts: parts.filter((p) => p.state === state) })).filter((f) => f.parts.length);

export type Past = Pick<Schemas["CoveredPagePayload_InterruptionItem_"], "items" | "covers">;
/** A day that nobody measured has no state. */
export type Day = { at: number; state: Exclude<PartState, "unknown"> | null };

/** From when on it is known what a part was, or null where nothing is. */
const knownFrom = ({ recorded_since }: HealthPart, { covers }: Past) => (recorded_since ? Math.max(Date.parse(recorded_since), Date.parse(covers.since)) : null);

/** Whether a stretch was already so when what is told begins, so that nobody can say when it began. */
export const fromBefore = ({ recorded_since }: HealthPart, { covers }: Past, { from }: Interruption) => { const first = Date.parse(covers.since); return Date.parse(from) <= first && !(recorded_since && Date.parse(recorded_since) >= first); };

/** When what is so now began. One that is a day old is told by the days before alone, and one from before those by nobody. */
export function begun(part: HealthPart, past: Past | null | undefined): number | null {
  if (part.state === "ok") return null;
  if (part.since) return Date.parse(part.since);
  const going = past?.items.find((s) => s.until === null && s.state === part.state);
  return going && !fromBefore(part, past!, going) ? Date.parse(going.from) : null;
}

/** The last days, oldest first, each by what it was for more than a few minutes. Of what came after the time an answer speaks for nothing is known. A day works only if most of it was measured, today as far as it has come. */
export function days(part: HealthPart, past: Past, now: number): Day[] {
  const from = knownFrom(part, past) ?? Infinity, told = Date.parse(past.covers.until), today = new Date(now);
  const day = (n: number) => new Date(today.getFullYear(), today.getMonth(), today.getDate() - n).getTime();
  return Array.from({ length: DAYS }, (_, i) => {
    const at = day(DAYS - 1 - i), over = Math.min(day(DAYS - 2 - i), now), begins = Math.max(at, from), ends = Math.min(over, told);
    const lasted = (...states: PartState[]) => past.items.filter((s) => states.includes(s.state)).reduce((sum, s) => sum + Math.max(0, Math.min(ends, s.until ? Date.parse(s.until) : ends) - Math.max(begins, Date.parse(s.from))), 0);
    if (lasted("unavailable") >= COUNTS) return { at, state: "unavailable" };
    if (lasted("unavailable", "degraded") >= COUNTS) return { at, state: "degraded" };
    return { at, state: (ends - begins - lasted("unknown")) * 2 > over - at ? "ok" : null };
  });
}
