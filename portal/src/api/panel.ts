// What the control panel reads that Nora's API does not serve yet, typed as its pages use it (docs/design/web/control-panel.md). Like ./proposed.ts it is a
// proposal, answered from the sample alone: with Nora herself asked, each says that no route serves it. When a route merges, its read here takes the generated types.
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import type { Language } from "../i18n";
import { Unavailable, Unserved } from "./client";
import { answered, demo, sampled } from "./demo";
import type { Person, Read, Whole } from "./proposed";

/** The two management actions that stand on the instance alone, which the contract does not name yet. */
export type InstanceAction = "manage_settings" | "manage_credentials";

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
  models: { name: string; calls: number; input_tokens: number | null; output_tokens: number | null }[]; tools: string[];
  sent: "arrived" | "partly" | "not_arrived" | "uncertain" | null; trace_id: string | null;
};
/** The same as the list of what she did has it. Where the record does not say what woke her, nobody says what kind it was. */
export type Pass = { id: string; what: "pass"; at: string; kind: "answer" | "reflection" | "own" | null; group: Group; outcome: Outcome; of: PassItem };
const KIND = { called: "answer", proactive: "own", wake: "reflection", review: "reflection" } as const;
export const toPass = (of: PassItem): Pass => ({ id: of.id, what: "pass", at: of.began_at, kind: of.occasion && KIND[of.occasion], group: { id: of.unit, name: of.unit_name }, outcome: of.outcome, of });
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
/** The route of passes takes `unit` alone as yet. The page needs the kind, the outcome and the day of it too, for of a long list only a page is here to look through. */
export type Narrowed = { group?: string; kind?: NonNullable<Deed["kind"]>; outcome?: Outcome; day?: string; by?: string };
type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };

export const SPLITS = ["job", "model", "unit", "day"] as const;
export type Split = (typeof SPLITS)[number];
/** What the calls of one day, unit, job or model took in a month, as *management* `usage` of nora#2010 answers it. Its `value` is null for the one sum of what belongs to no unit, which is told once the month is over. */
export type UsageItem = {
  id: string; month: string; grouping: Split; value: string | null; name: string | null; calls: number; failed_calls: number; input_tokens: number; cached_tokens: number; output_tokens: number;
  calls_without_tokens: number; calls_without_price: number; costs: { currency: string; amount: string }[];
  /** PROPOSED: whether every price in `costs` is the maker's public list price, and none was set by whoever runs her. */
  list_price: boolean;
};
/** What some calls took. `untold` counts those of which the provider told no tokens, and `unpriced` those whose model has no price, so that neither is taken for nothing. */
export type Spent = Tokens & { calls: number; failed: number; untold: number; unpriced: number; cost: { amount: number; currency: string }[]; listed: boolean };

/** What she can do in a pass, counted by how it ended. */
export const DID = ["answered", "reflected", "own", "silent", "failed"] as const;
export type Did = (typeof DID)[number];
/** How many passes. `answered`: called, and done. `reflected`: a wake or a review, done. `own`: proactive, and done. `silent`: called or proactive, and she chose to say nothing. `failed`: any that failed. */
export type Counts = Record<Did, number>;
export const LENGTHS = [14, 30] as const;
export type Length = (typeof LENGTHS)[number];
/** PROPOSED: *management* `pass_counts?days=14|30`, one item, for whoever may manage settings. Passes of units alone: none of a private room is in any number, and nobody's name. Days and hours are of Nora's timezone. */
export type PassCounts = {
  /** Each day of twice as many as were asked for, oldest first and today last, so that the page can compare. One before her record began has no row. `middle_seconds`: the median time of that day's answers, null where there was none. */
  days: (Counts & { day: string; middle_seconds: number | null })[];
  /** Each hour of the clock, 0 to 23, over the asked days together. */
  hours: (Counts & { hour: number })[];
  /** Each unit in which she did anything in the asked days, the most first. */
  units: (Counts & { unit: string; unit_name: string })[];
  /** The median time of all answers of the asked days, and of as many days before them. It can't be made of the medians of the days. */
  middle_seconds: number | null; middle_seconds_before: number | null;
  /** Passes of the asked days that still run or whose end the record does not know. They are in no other number here. */
  uncounted: number;
};

export const STEPS = ["passkey", "model", "group", "account", "own_account", "room"] as const;
/** One step of the first set-up. */
export type Step = { id: (typeof STEPS)[number]; state: "done" | "open" | "aside" };

type Sample = typeof import("./sample/panel");
async function ask<T>(give: (sample: Sample) => T | null): Promise<Read<T>> {
  if (!sampled) throw new Unserved();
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
  queryFn: ({ pageParam }) => ask((s) => read(s, pageParam)),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  placeholderData: keepPreviousData,
});
/** Kept under what is managed, so that whatever makes that stale makes these so too. */
export const panel = {
  connections: queryOptions({ queryKey: ["managed", "panel", "connections"], queryFn: () => ask((s): Whole<Connection> => s.connections()), refetchInterval: 60_000 }),
  settings: queryOptions({ queryKey: ["managed", "panel", "settings"], queryFn: () => ask((s) => s.settings()) }),
  steps: queryOptions({ queryKey: ["managed", "panel", "steps"], queryFn: () => ask((s): Whole<Step> => s.steps()) }),
  passes: (narrowed: Narrowed) => listed("passes", narrowed, (s, cursor) => { const page = s.passes(narrowed, cursor); return { ...page, items: page.items.map(toPass) }; }),
  acts: (narrowed: Narrowed) => listed("acts", narrowed, (s, cursor) => s.acts(narrowed, cursor)),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (s, cursor) => s.changed(narrowed, cursor)),
  usage: (month: string, grouping: Split) => queryOptions({ queryKey: ["managed", "panel", "usage", month, grouping], queryFn: () => ask((s): Whole<UsageItem> => s.usage(month, grouping)), placeholderData: keepPreviousData }),
  counts: (days: Length) => queryOptions({ queryKey: ["managed", "panel", "counts", days], queryFn: () => ask((s): PassCounts => s.counts(days)), placeholderData: keepPreviousData }),
};
