import type { HealthPart, Interruption, PartState, Read } from "../api/proposed";

const MINUTE = 60_000, OLD = 5 * MINUTE;
/** A stretch shorter than this does not make a day one on which something was wrong. */
const COUNTS = 5 * MINUTE;
export const DAYS = 90;

/** The parts in the order people think of them. One that this page does not know yet comes last. */
const GROUPS = {
  hears: ["platform.", "voice", "transcription"],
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
export const atPresent = ({ when, payload }: Read<HealthPart[]>, now: number): HealthPart[] =>
  old(when, now) ? (payload ?? []).map((p) => ({ ...p, state: "unknown", reason: null, since: when })) : payload ?? [];

/** What is wrong, by how much it weighs: every state that some part is in, but the good one. */
export const faults = (parts: HealthPart[]) =>
  (["unavailable", "degraded", "unknown"] as const).map((state) => ({ state, parts: parts.filter((p) => p.state === state) })).filter((f) => f.parts.length);

export type Past = { items: Interruption[]; complete: boolean };
/** A day that nobody measured has no state. */
export type Day = { at: number; state: Exclude<PartState, "unknown"> | null };

/** From when on it is known what a part was, or null where nothing is. An answer that was cut short knows nothing before its last row. */
export function knownFrom({ recorded_since }: HealthPart, { items, complete }: Past): number | null {
  const oldest = items.at(-1)?.from;
  if (!recorded_since || (!complete && !oldest)) return null;
  return Math.max(Date.parse(recorded_since), complete ? 0 : Date.parse(oldest!));
}

/** The last days, oldest first, each by what it was for more than a few minutes. `told` is when Nora said so: of what came after it nothing is known. A day works only if most of it was measured, today as far as it has come. */
export function days(part: HealthPart, past: Past, now: number, told: number): Day[] {
  const from = knownFrom(part, past) ?? Infinity, today = new Date(now);
  const day = (n: number) => new Date(today.getFullYear(), today.getMonth(), today.getDate() - n).getTime();
  return Array.from({ length: DAYS }, (_, i) => {
    const at = day(DAYS - 1 - i), over = Math.min(day(DAYS - 2 - i), now), begins = Math.max(at, from), ends = Math.min(over, told);
    const lasted = (...states: PartState[]) => past.items.filter((s) => states.includes(s.state)).reduce((sum, s) => sum + Math.max(0, Math.min(ends, s.until ? Date.parse(s.until) : ends) - Math.max(begins, Date.parse(s.from))), 0);
    if (lasted("unavailable") >= COUNTS) return { at, state: "unavailable" };
    if (lasted("unavailable", "degraded") >= COUNTS) return { at, state: "degraded" };
    return { at, state: (ends - begins - lasted("unknown")) * 2 > over - at ? "ok" : null };
  });
}
