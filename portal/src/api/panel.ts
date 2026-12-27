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

export type Outcome = "done" | "silent" | "failed";
export type Tokens = { input: number | null; cached: number | null; output: number | null };
type Group = { id: string; name: string | null };
/** One pass. It tells nobody's words and nobody's name, and one of a private room has no row. */
export type Pass = {
  id: string; what: "pass"; at: string; kind: "answer" | "reflection" | "own"; group: Group; outcome: Outcome;
  woken_by: "mention" | "reply" | "messages" | "timer" | "event" | "herself"; duration_ms: number;
  models: ({ model: string; calls: number } & Tokens)[]; tools: string[];
  /** What she sent, and whether it arrived. */
  sent: { messages: number; arrived: boolean | null } | null; trace: string | null;
};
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
export type Narrowed = { group?: string; kind?: Deed["kind"]; outcome?: Outcome; day?: string; by?: string };
type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };

export const SPLITS = ["job", "model", "group", "day"] as const, SPANS = ["today", "week", "month"] as const;
export type Split = (typeof SPLITS)[number];
export type Span = (typeof SPANS)[number];
/** What some calls took. `untold` counts those of which the provider told no tokens, and `unpriced` those whose model has no price, so that neither is taken for nothing. */
export type Spent = Tokens & { calls: number; untold: number; unpriced: number; cost: { amount: number; currency: string }[] };
/** `private` is all private rooms together, one sum for each month and in no other figure. */
export type Usage = { items: (Spent & { id: string; name: string | null })[]; complete: boolean; total: Spent; days: { day: string; tokens: number }[]; private: (Spent & { month: string })[] };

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
  deeds: (narrowed: Narrowed) => listed("deeds", narrowed, (s, cursor) => s.deeds(narrowed, cursor)),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (s, cursor) => s.changed(narrowed, cursor)),
  usage: (split: Split, span: Span) => queryOptions({ queryKey: ["managed", "panel", "usage", split, span], queryFn: () => ask((s) => s.usage(split, span)), placeholderData: keepPreviousData }),
};
