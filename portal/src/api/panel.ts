// What the control panel reads that Nora's API does not serve yet, typed as its pages use it (docs/design/web/control-panel.md). Like ./proposed.ts it is a
// proposal, answered from the sample alone: with Nora herself asked, each says that no route serves it. When a route merges, its read here takes the generated types.
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import type { Language } from "../i18n";
import { Unavailable, Unserved } from "./client";
import { answered, demo, sampled } from "./demo";
import type { Person, Read, Whole } from "./proposed";

/** How one stands, as docs/design/system/connections.md names it. The last three are what *setups* tells until connections have a read of their own. */
export type Standing = "not_set_up" | "waiting" | "connecting" | "connected" | "needs_you" | "paused" | "partly" | "not_working" | "unknown";
/** One outside service she uses. Of what she is known by there it is told that there is something, since when and by whom, and never a part of it. */
export type Connection = {
  id: string; kind: "chat" | "provider"; name: string; account: string | null; state: Standing; since: string | null; last_written_at: string | null;
  credential: { since: string; by: Person | null } | null;
};

/** One value of one type. */
export type Value = string | number | boolean;
/** What a setting is called, what it does and what its choices are called, in the words of its declaration. */
export type Declared = { name: string; about: string; choices?: Record<string, string>; unit?: string };
/** One declared choice of how she behaves. `runs` is what runs now, where that is another until the next start. */
export type Setting = {
  id: string; area: "thinks" | "does" | "speaks" | "keeps"; words: Record<Language, Declared>;
  value: Value; standard: boolean; runs: Value | null; changed: { at: string; by: Person | null } | null;
};
/** Which version of each layer of her doctrine runs, and nothing of what it says. */
export type Behaviour = { items: Setting[]; complete: boolean; doctrine: Record<"character" | "law" | "practice", string> };

export type Outcome = "done" | "silent" | "failed" | "running" | "unknown";
export type Tokens = { input: number | null; cached: number | null; output: number | null };
type Group = { id: string; name: string | null };
/** One pass of *management* `passes`, as nora#2010 answers it. It tells nobody's words and nobody's name, and one of a private room has no row. */
export type PassItem = {
  id: string; began_at: string; seconds: number; unit: string; unit_name: string; occasion: "called" | "proactive" | "wake" | "review" | null; rule: string | null; outcome: Outcome;
  /** What kind it was, by what woke her. Null where the record does not say. */
  kind: "answer" | "reflection" | "own" | null;
  /** `name` as it was asked for, and which one answered, where the provider said so. */
  models: { name: string; served_model: string | null; calls: number; input_tokens: number | null; output_tokens: number | null }[]; tools: string[];
  sent: "arrived" | "partly" | "not_arrived" | "uncertain" | null; trace_id: string | null;
};
/** The same as the list of what she did has it. */
export type Pass = { id: string; what: "pass"; at: string; kind: PassItem["kind"]; group: Group; outcome: Outcome; of: PassItem };
export const toPass = (of: PassItem): Pass => ({ id: of.id, what: "pass", at: of.began_at, kind: of.kind, group: { id: of.unit, name: of.unit_name }, outcome: of.outcome, of });
/** One act that stands by itself. */
export type Act = { id: string; what: "act"; at: string; kind: "act"; group: Group; outcome: Outcome; act: "document_made" | "document_revised" | "picture_made" | "followed" | "liked" };
export type Deed = Pass | Act;
/** One change of a setting, a connection or a resource, or of access. `by` is null where a process made it. */
export type Changed = {
  id: string; what: "change"; at: string; kind: "change"; group: Group | null; outcome: Outcome; by: Person | null; process: "release" | "roster" | "service" | null;
  change: "setting" | "feature" | "credential_given" | "credential_replaced" | "connected" | "disconnected" | "room_added" | "room_changed" | "manager_given" | "manager_taken" | "version";
  /** What was changed, by its name, and from what to what where that is no secret. */
  subject: string; from: string | null; to: string | null;
};
/** By what the lists are narrowed, by the names of nora#2010. A page of one that is narrowed may be empty and the list go on all the same. `by` is asked of changes alone. */
export type Narrowed = { unit?: string; kind?: NonNullable<Deed["kind"]>; outcome?: Outcome; date?: string; by?: string };
type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };

export const SPLITS = ["job", "model", "unit", "day"] as const;
export type Split = (typeof SPLITS)[number];
/** What the calls of one day, unit, job or model took, as *management* `usage` of nora#2010 answers it. Its `value` is null for the one sum of what belongs to no unit, which is told once the month is over. */
export type UsageItem = {
  id: string; /** The month or the days that were asked for, and null for the other. */ month: string | null; days: Length | null; grouping: Split; value: string | null; name: string | null; calls: number; failed_calls: number; input_tokens: number; cached_tokens: number; output_tokens: number;
  calls_without_tokens: number; /** Those of which only the model asked for is known. */ calls_without_served_model: number; calls_without_price: number; costs: Cost[];
};
/** What calls cost in one currency and from one kind of price: the makers' public list prices, or what was set for this instance. One currency may so stand twice. */
export type Cost = { currency: string; amount: string; list_price: boolean };
/** Of when usage is asked: a month, or the last days, today among them, of which `day` tells as many before as well. A day without calls has no row. What belongs to no unit is never told by days, so by them no answer is complete, and nothing has failed by that. */
export type Span = string | Length;
/** What some calls took. `untold` counts those of which the provider told no tokens, and `unpriced` those whose model has no price, so that neither is taken for nothing. */
export type Spent = Tokens & { calls: number; failed: number; untold: number; unpriced: number; cost: { amount: number; currency: string }[]; listed: boolean };

/** What she can do in a pass, counted by how it ended. */
export const DID = ["answered", "reflected", "own", "silent", "failed"] as const;
export type Did = (typeof DID)[number];
/** How many passes. `answered`: called, and done. `reflected`: a wake or a review, done. `own`: proactive, and done. `silent`: called or proactive, and she chose to say nothing. `failed`: any that failed. */
export type Counts = Record<Did, number>;
export const LENGTHS = [14, 30] as const;
export type Length = (typeof LENGTHS)[number];
/** *management* `pass-counts?days=14|30` of nora#2010, one item, for whoever may manage settings. Passes of units alone: none of a private room is in any number, and nobody's name. Days and hours are of Nora's timezone. */
export type PassCounts = {
  id: string;
  /** Each day of twice as many as were asked for, oldest first and today last, so that the page can compare. One before her record began has no row. `middle_seconds`: the median time of that day's answers, null where there was none. */
  days: (Counts & { date: string; middle_seconds: number | null })[];
  /** Each hour of the clock, 0 to 23, over the asked days together. */
  hours: (Counts & { hour: number })[];
  /** Each unit in which she did anything in the asked days, the most first. */
  units: (Counts & { unit: string; unit_name: string })[];
  /** The median time of all answers of the asked days, and of as many days before them. It can't be made of the medians of the days. */
  middle_seconds: number | null; middle_seconds_before: number | null;
  /** Passes of the asked days that still run, whose end or occasion the record does not know, or that reflected and ended silent. They are in no other number here. The second is of as many days before. */
  uncounted: number; uncounted_before: number;
};

export const STEPS = ["passkey", "model", "group", "account", "own_account", "room"] as const;
/** One step of the first set-up. */
export type Step = { id: (typeof STEPS)[number]; state: "done" | "open" | "aside" };

type Sample = typeof import("./sample/panel");
/** Those of its reads that no route of the first release will serve. */
const LATER = ["connections", "settings", "steps", "acts", "changed"];
async function ask<T>(what: string, give: (sample: Sample) => T | null): Promise<Read<T>> {
  if (!sampled || (demo.first.get() && LATER.includes(what))) throw new Unserved();
  if (demo.offline.get()) throw new Unavailable();
  const got = await answered(async (): Promise<Read<T>> => {
    const payload = give(await import("./sample/panel"));
    return { outcome: payload ? "ok" : "nothing_found", when: new Date().toISOString(), payload };
  });
  if (got.outcome === "unavailable") throw new Unavailable(got.when);
  return got;
}

const listed = <T,>(what: string, narrowed: Narrowed, read: (sample: Sample, cursor: string | null) => Page<T>) => infiniteQueryOptions({
  queryKey: ["managed", "panel", what, narrowed],
  queryFn: ({ pageParam }) => ask(what, (s) => read(s, pageParam)),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  placeholderData: keepPreviousData,
});
/** Kept under what is managed, so that whatever makes that stale makes these so too. */
export const panel = {
  connections: queryOptions({ queryKey: ["managed", "panel", "connections"], queryFn: () => ask("connections", (s): Whole<Connection> => s.connections()), refetchInterval: 60_000 }),
  settings: queryOptions({ queryKey: ["managed", "panel", "settings"], queryFn: () => ask("settings", (s) => s.settings()) }),
  steps: queryOptions({ queryKey: ["managed", "panel", "steps"], queryFn: () => ask("steps", (s): Whole<Step> => s.steps()) }),
  passes: (narrowed: Narrowed) => listed("passes", narrowed, (s, cursor) => { const page = s.passes(narrowed, cursor); return { ...page, items: page.items.map(toPass) }; }),
  acts: (narrowed: Narrowed) => listed("acts", narrowed, (s, cursor) => s.acts(narrowed, cursor)),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (s, cursor) => s.changed(narrowed, cursor)),
  usage: (of: Span, grouping: Split) => queryOptions({ queryKey: ["managed", "panel", "usage", of, grouping], queryFn: () => ask("usage", (s): Whole<UsageItem> => s.usage(of, grouping)), /* Of other days nothing is shown as if it were of these. */ ...(typeof of === "string" && { placeholderData: keepPreviousData }) }),
  counts: (days: Length) => queryOptions({ queryKey: ["managed", "panel", "counts", days], queryFn: () => ask("counts", (s): PassCounts => s.counts(days)) }),
};
