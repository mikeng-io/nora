import { Refused, Unavailable, Unserved, type Schemas } from "../api/client";

/** One part of Nora that is switched on: `platform.signal`, `messages`, `positions`. Of a person's place in it nothing is said, so what is null is only that. */
export type HealthPart = Schemas["RecordedHealthPart"] & { /** How it stands by what is known beside its record, such as of its account. */ stand?: Stand };
export type PartState = HealthPart["state"];
/** How anything of hers stands, on every page. There is no other state, and each has one mark and one word (./stands.tsx). `needs_you` is what stays down until somebody lets her in again. */
export type Stand = "works" | "slow" | "needs_you" | "down" | "off" | "unchecked";
const STATES: readonly string[] = ["ok", "degraded", "unavailable", "unknown"] satisfies PartState[];
/** Where only somebody can mend it: she is told why to whoever looks after something, and to them alone. */
const OURS: readonly HealthPart["reason"][] = ["signed_out", "refused"];
export const standOf = ({ state, reason, stand }: Pick<HealthPart, "state" | "reason" | "stand">): Stand => stand ?? (state === "ok" ? "works" : state === "degraded" ? "slow" : state !== "unavailable" ? "unchecked" : OURS.includes(reason) ? "needs_you" : "down");
/** How many of her parts work, and of how many: of all that whoever asks is told of. It is counted here alone, so no page can come to another number. */
export const working = (parts: HealthPart[]) => ({ count: parts.filter((p) => standOf(p) === "works").length, all: parts.length });

const MINUTE = 60_000, OLD = 5 * MINUTE;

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
/** What is so now, which an answer that grew old while the page was open does not say. A state that only a newer Nora knows is one that nobody here can tell of. */
export function atPresent({ when, payload }: Schemas["health.list"], now: number): HealthPart[] {
  return (payload?.items ?? []).map((p) => (old(when, now) ? { ...p, state: "unknown", reason: null, since: when } : STATES.includes(p.state) ? p : { ...p, state: "unknown", reason: null, since: null }));
}
/** Whether nothing is known of it only because she has asked nothing there since she started or was given another key, in a quiet house for hours. That is no fault. */
export const yet = ({ reason }: Pick<HealthPart, "reason">) => reason === "not_asked";

/** She was asked properly and no answer came. One that carries a time is her own answer, that she cannot tell. */
export const silent = (error: unknown) => error instanceof Unavailable && !error.when && !(error instanceof Refused || error instanceof Unserved);

/** What decides whether she can answer people: her model and her work on messages, as far as each is there. */
export const hers = (parts: HealthPart[]) => parts.filter((p) => p.id === "model" || p.id === "messages");

/** How she is as a whole: whether she can answer people, that she takes messages and has yet to answer the first since she started or was given another key, that nobody can say, or that she gives no answer at all. */
export type HerState = "awake" | "fresh" | "unavailable" | "unknown" | "silent";
/** Told from what decides that; null while it is being read. */
export function herState({ data, error }: { data?: Schemas["health.list"] | undefined; error: unknown }, now: number): HerState | null {
  if (error) return silent(error) ? "silent" : "unknown";
  if (!data) return null;
  const parts = hers(atPresent(data, now));
  if (parts.some((p) => p.state === "unavailable")) return "unavailable";
  if (!parts.length || parts.some((p) => p.state === "unknown" && !yet(p))) return "unknown";
  return parts.some(yet) ? "fresh" : "awake";
}

/** What is wrong, by how much it weighs: every way to stand that some part is in, but the good one, and but what only has yet to show. */
export const faults = (parts: HealthPart[]) =>
  (["down", "needs_you", "slow", "unchecked"] as const).map((stand) => ({ stand, parts: parts.filter((p) => standOf(p) === stand && !yet(p)) })).filter((f) => f.parts.length);
