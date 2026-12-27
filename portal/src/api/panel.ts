// What the control panel reads (docs/design/web/control-panel.md): what Nora serves, by her contract, and what no route serves yet. The latter is typed as its pages use it and
// is, like ./proposed.ts, a proposal answered from the sample alone: with Nora herself asked, each says that no route serves it. When a route merges, its read here takes the generated types.
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import { calendarDay, dateOfDay } from "../time";
import { api, read, Unavailable, Unserved, type Schemas } from "./client";
import { answered, demo, sampled } from "./demo";
import type { Person, Read, Whole } from "./proposed";

/** How one stands, as docs/design/system/connections.md names it. The last three are what *setups* tells until connections have a read of their own. */
export type Standing = "not_set_up" | "waiting" | "connecting" | "connected" | "needs_you" | "paused" | "partly" | "not_working" | "unknown";
/** One outside service she uses. Of what she is known by there it is told that there is something, since when and by whom, and never a part of it. */
export type Connection = {
  id: string; kind: "chat" | "provider"; name: string; account: string | null; state: Standing; since: string | null; last_written_at: string | null;
  credential: { since: string; by: Person | null } | null;
};

/* ───── what Nora serves, by her contract ───── */

/** One declared choice of how she behaves, with its words. What is shown of it is drawn from this alone, so one that is new needs nothing here. */
export type Setting = Schemas["SettingItem"];
export type Value = NonNullable<Setting["value"]>;
/** What a setting is called, what it does in a sentence, what its choices are called and in what it is counted. */
export type Declared = Schemas["SettingWords"];
/** Which version of one layer of her doctrine runs, and nothing of what it says. */
export type DoctrineLayer = Schemas["DoctrineLayerItem"];

export type Outcome = PassItem["outcome"];
export type Tokens = { input: number | null; cached: number | null; output: number | null };
type Group = { id: string; name: string | null };
/** One pass. It tells nobody's words and nobody's name, and one of a private room has no row. */
export type PassItem = Schemas["PassItem"];
/** The same as the list of what she did has it. */
export type Pass = { id: string; what: "pass"; at: string; kind: PassItem["kind"]; group: Group; outcome: Outcome; of: PassItem };
export const toPass = (of: PassItem): Pass => ({ id: of.id, what: "pass", at: of.began_at, kind: of.kind, group: { id: of.unit, name: of.unit_name }, outcome: of.outcome, of });
/** PROPOSED: one act that stands by itself. */
export type Act = { id: string; what: "act"; at: string; kind: "act"; group: Group; outcome: Outcome; act: "document_made" | "document_revised" | "picture_made" | "followed" | "liked" };
export type Deed = Pass | Act;
/** One change of how she is set up, as the same list has it. It belongs to no group, and one that was refused changed nothing and has no row. */
export type Changed = { id: string; what: "change"; at: string; kind: "change"; group: null; outcome: "done"; of: Schemas["ConfigurationChangeItem"] };
export const toChanged = (of: Schemas["ConfigurationChangeItem"]): Changed => ({ id: of.id, what: "change", at: of.at, kind: "change", group: null, outcome: "done", of });
/** By what the lists are narrowed, by the names Nora takes. A page of one that is narrowed may be empty and the list go on all the same. `by` is asked of changes alone. */
export type Narrowed = { unit?: string; kind?: NonNullable<Deed["kind"]>; outcome?: Outcome; date?: string; by?: string };
type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };

export const SPLITS = ["job", "model", "unit", "day"] as const;
export type Split = (typeof SPLITS)[number];
/** What the calls of one day, unit, job or model took. Its `value` is null for the one sum of what belongs to no unit, which is told once the month is over. One currency may stand twice in its costs: at list prices, and at what was set for this instance. */
export type UsageItem = Schemas["UsageItem"];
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
/** Passes of units alone, for whoever may manage settings: none of a private room is in any number, and nobody's name. Days and hours are of Nora's timezone. */
export type PassCounts = Schemas["PassCount"];

/* ───── what no route serves yet ───── */

export const STEPS = ["passkey", "model", "group", "account", "own_account", "room"] as const;
/** One step of the first set-up. */
export type Step = { id: (typeof STEPS)[number]; state: "done" | "open" | "aside" };

type Sample = typeof import("./sample/panel");
async function ask<T>(give: (sample: Sample) => T | null): Promise<Read<T>> {
  if (!sampled || demo.first.get()) throw new Unserved();
  if (demo.offline.get()) throw new Unavailable();
  const got = await answered(async (): Promise<Read<T>> => {
    const payload = give(await import("./sample/panel"));
    return { outcome: payload ? "ok" : "nothing_found", when: new Date().toISOString(), payload };
  });
  if (got.outcome === "unavailable") throw new Unavailable(got.when);
  return got;
}

type Listed<T> = { payload: Page<T> | null };
const listed = <T, R extends Listed<T>>(what: string, narrowed: Narrowed, ask: (cursor: string | null) => Promise<R>) => infiniteQueryOptions({
  queryKey: ["managed", "panel", what, narrowed],
  queryFn: ({ pageParam }) => ask(pageParam),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  placeholderData: keepPreviousData,
});
const after = (cursor: string | null) => (cursor === null ? {} : { cursor });

async function passes({ unit, kind, outcome, date }: Narrowed, cursor: string | null) {
  const { payload, ...told } = await read(api.GET("/v1/management/passes", { params: { query: { ...(unit && { unit }), ...(kind && kind !== "act" && { kind }), ...(outcome && { outcome }), ...(date && { date }), ...after(cursor) } } }));
  return { ...told, payload: payload && { ...payload, items: payload.items.map(toPass) } };
}
/** Nora narrows this list by nothing, so what was not asked for is left out here. No setting belongs to a group, and what did not end as done is not among them. */
async function changed({ unit, outcome, date, by }: Narrowed, cursor: string | null): Promise<{ payload: Page<Changed> | null }> {
  if (unit || (outcome && outcome !== "done")) return { payload: { items: [], complete: true, next_cursor: null } };
  const { payload } = await read(api.GET("/v1/management/configuration-changes", { params: { query: after(cursor) } })), day = (at: string) => dateOfDay(calendarDay(Date.parse(at)));
  if (!payload) return { payload: null };
  // Newest first, so once one is older than the day that is asked for there is no more of it.
  const over = !!date && payload.items.some((c) => day(c.at) < date);
  return { payload: { items: payload.items.filter((c) => (!date || day(c.at) === date) && (!by || c.by?.id === by)).map(toChanged), complete: payload.complete, next_cursor: over ? null : (payload.next_cursor ?? null) } };
}
async function counts(days: Length) {
  const { payload, ...told } = await read(api.GET("/v1/management/pass-counts", { params: { query: { days } } }));
  return { ...told, payload: payload?.items[0] ?? null };
}

/** Kept under what is managed, so that whatever makes that stale makes these so too. */
export const panel = {
  connections: queryOptions({ queryKey: ["managed", "panel", "connections"], queryFn: () => ask((s): Whole<Connection> => s.connections()), refetchInterval: 60_000 }),
  // Nothing tells the page of a change, so it is asked again whenever somebody comes to it.
  settings: queryOptions({ queryKey: ["managed", "panel", "settings"], queryFn: () => read(api.GET("/v1/management/settings")), refetchOnMount: "always", refetchOnWindowFocus: "always" }),
  layers: queryOptions({ queryKey: ["managed", "panel", "layers"], queryFn: () => read(api.GET("/v1/management/doctrine-layers")) }),
  steps: queryOptions({ queryKey: ["managed", "panel", "steps"], queryFn: () => ask((s): Whole<Step> => s.steps()) }),
  passes: (narrowed: Narrowed) => listed("passes", narrowed, (cursor) => passes(narrowed, cursor)),
  acts: (narrowed: Narrowed) => listed("acts", narrowed, (cursor) => ask((s) => s.acts(narrowed, cursor))),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (cursor) => changed(narrowed, cursor)),
  usage: (of: Span, grouping: Split) => queryOptions({
    queryKey: ["managed", "panel", "usage", of, grouping],
    queryFn: () => read(api.GET("/v1/management/usage", { params: { query: { grouping, ...(typeof of === "string" ? { month: of } : { days: of }) } } })),
    /* Of other days nothing is shown as if it were of these. */ ...(typeof of === "string" && { placeholderData: keepPreviousData }),
  }),
  counts: (days: Length) => queryOptions({ queryKey: ["managed", "panel", "counts", days], queryFn: () => counts(days) }),
};
