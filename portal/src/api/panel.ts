// What the control panel reads and asks for (docs/design/web/control-panel.md): what Nora serves, by her contract, and what no route serves yet. The latter is typed as its pages use it and
// is, like ./proposed.ts, a proposal answered from the sample alone: with Nora herself asked, each says that no route serves it. When a route merges, its read or operation here takes the
// generated types, and where they differ from this file they are right.
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import { calendarDay, dateOfDay } from "../time";
import { api, read, Unavailable, Unserved, type Schemas } from "./client";
import { answered, demo } from "./demo";
import type { Person, Read, Whole } from "./proposed";


/* ───── settings, for manage settings ───── */

/** One declared choice of how she behaves. The form on the page is drawn from this alone, so one that is new needs nothing here. */
export type Setting = Schemas["SettingItem"];
/** One value of one type. */
export type Value = NonNullable<Setting["value"]>;
/** What a setting is called, what it does in a sentence, what its choices are called and in what it is counted, in the words of its declaration. A choice without a word is shown as it is. */
export type Declared = Schemas["SettingWords"];
/** Which version of one layer of her doctrine runs, and nothing of what it says. */
export type DoctrineLayer = Schemas["DoctrineLayerItem"];

/** Sets one. `seen` is what the page showed as stored, null where nothing was. Another there now refuses it. Its answer may be `pending`: she has noted it and may still refuse it. */
export type SetSetting = Omit<Schemas["setting_operations.set_setting"], "id">;
/** Sets one back to its default. */
export type UnsetSetting = Omit<Schemas["setting_operations.unset_setting"], "id">;
/** What comes back of either: why nothing was changed, the settings that is about, the rule they break and what is set now. */
export type SettingChanged = Partial<Pick<Schemas["SettingOperationItem"], "reason" | "names" | "rule" | "current">>;

/* ───── connections, for manage credentials ───── */

/** One outside service as Nora tells it. Of what she is known by there it is told that there is something, since when and by whom, and never a part of it. */
type Served = Schemas["OutsideConnection"];
/** How one stands. `partly` and `not_working` are told by *setups* alone, which is asked where a Nora has no read of the connections yet. The last two are the page's own, by `used` (panel/connected.ts): her settings use one that she has no key for, and nothing uses one yet that she has a key for, of which it is only known that it was not turned away. */
export type Standing = Served["state"] | "partly" | "not_working" | "no_key" | "unused";
/** What can be done with one now. */
export type Offer = Served["offers"][number];
/** PROPOSED: what a service must still allow, which only a person at the service can: `invite`, she is in no server or group yet; `messages`, she may not read what is written; `members`, she may not see who is there. */
export type Lack = { what: "invite" | "messages" | "members"; /** Where that is done, at the service's own address. */ url: string | null };
/** One of them as its pages take it. PROPOSED: `posts`, for docs/design/social/threads.md, and `lacks`. */
export type Connection = Omit<Served, "kind" | "state"> & { kind: Served["kind"] | "posts"; state: Standing; lacks?: Lack[] };

/** Gives what the service asks for, for the first time or in place of what is there, which works on until the new one worked. `values` are the credentials by the names in `asks`: they are in no answer, no record and no log. */
export type GiveCredential = Omit<Schemas["connection_operations.give_credential"], "id">;
/** How short and how long one of them may be, as the contract has it. */
export const VALUE = { least: 8, most: 3_000 };
/** PROPOSED: has the platform's code shown for a phone to scan, as `relink` does for WhatsApp, which this takes the place of. `key` is the public half of a key pair that the browser made. */
export type LinkAccount = { kind: "link_account"; subject: string; key: string; revision: string };
/** PROPOSED: begins a sign-in at the provider. The answer has the address to go to, and the provider sends the browser back to `/panel/connections/{subject}`. */
export type SignInThere = { kind: "sign_in_there"; subject: string; revision: string };
/** Says that `account`, as the page showed it, is meant. Only then a first account counts. `trying` is the operation that brought it. */
export type AcceptAccount = Omit<Schemas["connection_operations.accept_account"], "id">;
/** Leaves what is under way. What was given for it is removed, and what worked before was never interrupted. */
export type LeaveConnecting = Omit<Schemas["connection_operations.leave_connecting"], "id">;
/** Stops one that keeps its account and its credential, or goes on with it. */
export type PauseConnection = Omit<Schemas["connection_operations.pause_connection"] | Schemas["connection_operations.resume_connection"], "id">;
/** Ends one and removes what she is known by there. Which account it was stays known. */
export type Disconnect = Omit<Schemas["connection_operations.disconnect"], "id">;
/** How what was asked of a connection stands: the answer to each of these, and what `GET management/operations/{id}` tells of it. She does all of them a moment later, so each begins as `pending`. PROPOSED, for a scan and a sign-in: `away`, somebody is to sign in at `url`; `showing`, a code to scan is in `sealed`; `joining`, it was scanned. */
export type Connecting = Pick<Schemas["ConnectionChange"], "id" | "subject"> & {
  outcome: Extract<Schemas["ConnectionChange"]["outcome"], "complete" | "pending" | "rejected">;
  state: Schemas["ConnectionChange"]["state"] | "away" | "showing" | "joining";
  reason: Schemas["ConnectionChange"]["reason"];
  /** Whose it is, once the service said so. Of a service that names nobody it stays null, and nothing is asked. */
  account: Schemas["ConnectionChange"]["account"];
  /** The code for the browser that asked alone, as `RelinkItem` has it. */
  sealed?: string | null;
  /** Where to sign in, at the provider's own address. */
  url?: string | null;
};

/* ───── groups, servers and rooms: what *management* `resources` tells besides and its operations, of feat/registry-operations at 1429cf4355, for manage rooms ───── */

/** More of one resource, told only to whoever may manage rooms on it and only where Nora can change it: while the host's file holds the rooms there is none of it. What is empty is left out. It is apart here because the contract does not name it yet. */
export type Registered = {
  /** Another value for each change of it, which every operation names back. Missing: it can't be changed here. The instance has none. */
  revision?: string | null;
  /** What Nora calls it, where somebody chose that, and of a unit its name. People are shown what the platform calls it. */
  label?: string | null;
  /** Of a server: whether a channel that appears becomes a room by itself, and what its rooms have unless they have their own. */
  server?: { takes_new_channels: boolean; ambient: boolean; location_disclosure: boolean; tools: string[] } | null;
  /** Of a room of a server: which of its settings are its own. The rest follow the server's. */
  own?: ("ambient" | "location_disclosure" | "tools")[] | null;
  /** Since when it waits for a sign from inside, and by whom it was added. `member_list`: whether its platform's member list can give the sign, or only somebody's word in the room. */
  waiting?: { since: string; by: Person; member_list: boolean } | null;
  /** Of a group: whether words said inside a room put it there (docs/design/identity/administration.md). Missing: she takes none, so nobody is told to say them. */
  words_inside?: boolean | null;
  /** Somebody took it away. It is `retired` too, and can be brought back. */
  removed?: boolean | null;
  /** The tool servers there are to choose from. Of the instance alone. */
  tool_servers?: { id: string; name: string }[] | null;
};
/** Adds a group of people. The first one is the primary, and whoever makes it may talk with her there and in private. */
export type AddUnit = { kind: "add_unit"; name: string };
/** Adds a room or a server by the id its platform gives it. It waits for a sign from inside; a channel of a server that is here does not. One that was taken away from this unit comes back by it. */
export type AddRoom = { kind: "add_room" | "add_space"; platform: string; native_id: string; unit: string; name?: string; confirmed?: string };
/** Changes how one is set: only what is named. Null sets a name or a purpose back to none, and a room's setting back to its server's. `home_room` makes it the one she acts from for its unit, which the one before stops being. */
export type ResourceSettings = { name?: string | null; purpose?: string | null; ambient?: boolean | null; location_disclosure?: boolean | null; tools?: string[] | null; home_room?: boolean; proactive?: boolean; voice?: boolean; takes_new_channels?: boolean };
export type ChangeResource = { kind: "change_resource"; subject: string; revision: string; set: ResourceSettings };
/** Puts a room, or a server with its rooms, into another unit. What was said stays with the unit that had it. */
export type MoveResource = { kind: "move_resource"; subject: string; unit: string; revision: string; confirmed?: string };
/** Takes one away: nothing more is recorded or answered there, its history stays, and it is never found again by itself. */
export type RemoveResource = { kind: "remove_resource"; subject: string; revision: string; confirmed?: string };
/** Brings back one that was taken away, closed, in the unit that had it and waiting as if it were new. */
export type RestoreResource = { kind: "restore_resource"; subject: string; revision: string; confirmed?: string };
/** What is given on a unit for all that is in it. */
export type Shared = "speak" | "view" | "manage_members" | "manage_grants" | "manage_rooms" | "delegate";
/** What a change does besides. It is told before the change is made, as `unconfirmed`, and the very same is then asked again by the same id with their `digest` as `confirmed`. Where they became others meanwhile she asks back again. */
export type Effects = {
  digest: string;
  /** Those who are new to the unit and come in with it. Null: nobody can tell how many, which is never nobody. */
  new_people: number | null;
  /** Whether others can come in by it whom nobody lets in. Null: nobody can tell. */
  others_can_join: boolean | null;
  /** Of a move: what somebody may do there from then on by the unit it goes to, and what somebody no longer may. */
  gained: Shared[]; lost: Shared[];
  /** What anyone at all may do there now, and no longer. */
  anyone_loses: ("speak" | "view")[];
  /** How many lose what a member list gave them there. */
  listed_people_lose: number;
  /** Those that were still to be given there. */
  reminders: number;
  /** Whether the unit it leaves has no room afterwards that she acts from. */
  home_room: boolean;
  /** The rooms of the server that go with it. */
  room_count: number;
  /** Whether what was said there stays with the unit it leaves. */
  history_stays: boolean;
};
export const NOT_CHANGED = ["at_host", "not_allowed", "no_second_factor", "stale_revision", "operation_conflict", "already_registered", "no_such_place", "no_such_unit", "other_unit", "name_taken", "names_a_network", "no_name", "not_empty", "primary", "not_removed", "with_its_server", "loses_denial", "opens_history", "waiting", "not_a_setting", "not_possible"] as const;
/** What comes back of each. `subject` is what was changed or made. */
export type ResourceChanged = { outcome?: "denied"; reason?: (typeof NOT_CHANGED)[number] | "unconfirmed" | null; subject?: string; revision?: string | null; effects?: Effects | null };

/* ───── set-up, for whoever may do any of it ───── */

/** One step from nothing to her first answer: whether what it is for is there, what isn't possible until then, and whether nothing but the files on her own machine does it. */
export type Step = Schemas["SetUpStepItem"];
/** Says that a step can wait, for everybody, or asks for it again. */
export type PutAside = Omit<Schemas["set_up_step_operations.put_aside_step"] | Schemas["set_up_step_operations.take_up_step"], "id">;

/** Somebody without a chat account says that they are about to write to Nora in private (docs/design/identity/linking.md, The first account). For some minutes she answers `!!!link` with a code. */
export type AwaitAccount = { kind: "await_account" };
/** Until when she answers strangers, null once that is over, and where she can be written to: her account on each platform, where it is known. */
export type Awaited = { until: string | null; reach: { platform: string; account: string | null }[] | null };
/** Brings the code. Without `confirmed` it changes nothing, is not recorded and is `rejected` as `account_unconfirmed` with whose account it came from; with it the account is theirs. */
export type ClaimAccount = { kind: "claim_account"; code: string; confirmed: boolean };
/** `reason`: `no_such_code`, wrong, old or used; `not_waiting`, the time is over or too many were wrong; `account_taken`, it is somebody's, and joining it is a link; `account_restricted`; `account_held`, they have one already; `not_allowed`, they manage nothing; `linking_not_set_up`; `account_unproven`, it may be one that she knows by its other address; `account_unconfirmed`. */
export type Claimed = { reason?: string | null; account?: { platform: string; name: string | null; digits: string | null } | null };

/* ───── what she did and what it took ───── */

export type Outcome = PassItem["outcome"];
export type Tokens = { input: number | null; cached: number | null; output: number | null };
type Group = { id: string; name: string | null };
/** One pass. It tells nobody's words and nobody's name, and one of a private room has no row. */
export type PassItem = Schemas["PassItem"];
/** PROPOSED: GET management/passes/{id}, all that the record tells of one: the same, and each thing it did in its order. Never a word, an argument or a result. */
export type PassWhole = PassItem & {
  /** Each call of a model: for which job, which one answered, how long, how it ended and what it took. */
  calls: { at: string; job: string; model: string; served_model: string | null; seconds: number; outcome: "ok" | "failed" | "timeout"; input_tokens: number | null; cached_tokens: number | null; output_tokens: number | null }[];
  /** Each use of a tool, by its name and when. */
  uses: { at: string; tool: string }[];
  /** Each thing it did besides, `outside_tool` by a server that is not her own. */
  acts: { at: string; act: "document" | "social" | "vote" | "music" | "voice" | "computer" | "helper" | "outside_tool"; state: "done" | "failed" | "uncertain" }[];
  /** How much it wrote down that is still held, and nothing of what: what she took to be so, and what she means to do. */
  kept: { claims: number; intentions: number };
  /** Each thing it sent, and whether it arrived. `platform` is told only of what went to the room she was in. */
  sendings: { at: string; platform: string | null; verdict: "arrived" | "not_arrived" | "uncertain" }[];
  /** What its calls cost, as `usage` tells it. With any call of the two counts it is not whole. */
  costs: Cost[]; calls_without_tokens: number; calls_without_price: number;
};
/** The same as the list of what she did has it. */
export type Pass = { id: string; what: "pass"; at: string; kind: PassItem["kind"]; group: Group; outcome: Outcome; of: PassItem };
export const toPass = (of: PassItem): Pass => ({ id: of.id, what: "pass", at: of.began_at, kind: of.kind, group: { id: of.unit, name: of.unit_name }, outcome: of.outcome, of });
/** PROPOSED: one act that stands by itself. */
export type Act = { id: string; what: "act"; at: string; kind: "act"; group: Group; outcome: Outcome; act: "document_made" | "document_revised" | "picture_made" | "followed" | "liked" };
export type Deed = Pass | Act;
/** One change of how she is set up. Nora tells those of settings. PROPOSED: the rest of it, and an address for one, /{id}: a change of a connection, a price or a resource, or of who looks after her. The list and the one are the same. */
export type ConfigurationChange = Omit<Schemas["ConfigurationChangeItem"], "change" | "before" | "after"> & {
  /** Of a price what was set, null where nothing was; of the rest a value. */
  before: Value | SetRates | null; after: Value | SetRates | null;
  change: Schemas["ConfigurationChangeItem"]["change"] | "feature" | "credential_given" | "credential_replaced" | "connected" | "paused" | "resumed" | "disconnected" | "room_added" | "room_changed" | "room_moved" | "room_removed" | "group_added" | "group_changed" | "price" | "manager_given" | "manager_taken" | "version";
} & Partial<{
  group: Group | null; outcome: Outcome;
  /** What made it, where that was nobody. */
  process: "release" | "roster" | "service" | null;
  /** What was changed, by its name then. */
  name: string | null;
  /** Which part of it, such as `tools` of a room. */
  field: string | null;
  /** Why it failed, by the operation's own word. */
  reason: string | null;
}>;
/** The same as the list of what she did has it. A setting belongs to no group, and one that was refused changed nothing and has no row. */
export type Changed = Required<ConfigurationChange> & { what: "change"; kind: "change" };
export const toChanged = (of: ConfigurationChange): Changed => ({ what: "change", kind: "change", group: null, outcome: "done", process: null, name: null, field: null, reason: null, ...of });
/** By what the lists are narrowed, by the names Nora takes. A page of one that is narrowed may be empty and the list go on all the same. `by` is asked of changes alone. */
export type Narrowed = { unit?: string; kind?: NonNullable<Deed["kind"]>; outcome?: Outcome; date?: string; by?: string };
type Page<T> = { items: T[]; complete: boolean; next_cursor: string | null };

export const SPLITS = ["job", "model", "unit", "day"] as const;
export type Split = (typeof SPLITS)[number];
/** What the calls of one day, unit, job or model took. Its `value` is null for the one sum of what belongs to no unit, which is told once the month is over. */
export type UsageItem = Schemas["UsageItem"];
/** What calls cost in one currency and from one kind of price: the makers' public list prices, or what was set for this instance. One currency may so stand twice. */
export type Cost = Schemas["Cost"];
/** Of when usage is asked: a month, or the last days, today among them, of which `day` tells as many before as well. A day without calls has no row. What belongs to no unit is never told by days, so by them no answer is complete, and nothing has failed by that. */
export type Span = string | Length;
/** PROPOSED: GET management/prices, what a million tokens of each model cost that was used or priced. Decimal numbers as text. */
export type Price = {
  /** The model by the name that `usage` tells it under. */
  id: string;
  /** What holds now, or null where it has no price. */
  price: Rates | null;
  /** Whether that is its maker's list price, and not one that was set here. Null where it has none. */
  list_price: boolean | null;
  /** The maker's list price of this release, which holds again once what was set is taken back. */
  listed: Rates | null;
  /** What was set here, the latest first. One can count from later than now, and `since` null is for every call on record. Who set it and when is null where nobody wrote it down. */
  own: { price: Rates; since: string | null; set_at: string | null; set_by: Person | null }[];
  /** The name that what is set stands under. Where it is another one, a model answered by two names, and a change of one is one of both. */
  set_as: string;
  /** Another value for each change, which every operation names back. */
  revision: string;
};
export type Rates = { currency: string; input: string; cached: string; output: string };
/** As a change tells it, with from when it counts. */
export type SetRates = Rates & { since: string | null };
/** Sets one's own price of a model, zero for a flat plan. `from_now`: what is on record keeps its price, and what was set for later is taken back. `every_call`: it takes the place of all that was set. */
export type SetPrice = { kind: "set_price"; subject: string; price: Rates; applies: "from_now" | "every_call"; revision: string };
/** Takes back all that was set for it, for calls of the past as well, so that the list price holds. */
export type UnsetPrice = { kind: "unset_price"; subject: string; revision: string };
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

/** Every operation of the panel that the contract does not name yet, each asked for on `POST management/operations` with fresh proof. */
export type Asked = SetSetting | UnsetSetting | GiveCredential | LinkAccount | SignInThere | AcceptAccount | LeaveConnecting | PauseConnection | Disconnect
  | AddUnit | AddRoom | ChangeResource | MoveResource | RemoveResource | RestoreResource | PutAside | AwaitAccount | ClaimAccount | SetPrice | UnsetPrice;

type Sample = typeof import("./sample/panel");
/** What answers in place of Nora. A build that asks her leaves it out whole, which it does by this alone: what another file says of it is known only once the files are gathered. */
const sample = import.meta.env.VITE_NORA_DATA === "api" ? null : () => import("./sample/panel");
async function ask<T>(give: (sample: Sample) => T | null): Promise<Read<T>> {
  if (!sample || demo.first.get()) throw new Unserved();
  if (demo.offline.get()) throw new Unavailable();
  const got = await answered(async (): Promise<Read<T>> => {
    const payload = give(await sample());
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
/** Nora narrows this list by nothing, so what was not asked for is left out here. */
async function changed({ unit, outcome, date, by }: Narrowed, cursor: string | null): Promise<{ payload: Page<Changed> | null }> {
  const { payload } = await read(api.GET("/v1/management/configuration-changes", { params: { query: after(cursor) } })), day = (at: string) => dateOfDay(calendarDay(Date.parse(at)));
  if (!payload) return { payload: null };
  // Newest first, so once one is older than the day that is asked for there is no more of it.
  const over = !!date && payload.items.some((c) => day(c.at) < date), all = payload.items.map(toChanged);
  return { payload: { items: all.filter((c) => (!unit || c.group?.id === unit) && (!outcome || c.outcome === outcome) && (!date || day(c.at) === date) && (!by || c.by?.id === by)), complete: payload.complete, next_cursor: over ? null : (payload.next_cursor ?? null) } };
}
async function counts(days: Length) {
  const { payload, ...told } = await read(api.GET("/v1/management/pass-counts", { params: { query: { days } } }));
  return { ...told, payload: payload?.items[0] ?? null };
}

/** Kept under what is managed, so that whatever makes that stale makes these so too. */
export const panel = {
  connections: queryOptions({ queryKey: ["managed", "panel", "connections"], queryFn: () => read(api.GET("/v1/management/connections")) as Promise<Read<Whole<Connection>>>, refetchInterval: 60_000 }),
  // Nothing tells the page of a change, so it is asked again whenever somebody comes to it.
  settings: queryOptions({ queryKey: ["managed", "panel", "settings"], queryFn: () => read(api.GET("/v1/management/settings")), refetchOnMount: "always", refetchOnWindowFocus: "always" }),
  layers: queryOptions({ queryKey: ["managed", "panel", "layers"], queryFn: () => read(api.GET("/v1/management/doctrine-layers")) }),
  steps: queryOptions({ queryKey: ["managed", "panel", "steps"], queryFn: () => read(api.GET("/v1/management/set-up-steps")) }),
  passes: (narrowed: Narrowed) => listed("passes", narrowed, (cursor) => passes(narrowed, cursor)),
  pass: (id: string) => queryOptions({ queryKey: ["managed", "panel", "pass", id], queryFn: () => ask((s): PassWhole | null => s.pass(id)) }),
  change: (id: string) => queryOptions({ queryKey: ["managed", "panel", "change", id], queryFn: () => ask((s): Changed | null => s.change(id)) }),
  acts: (narrowed: Narrowed) => listed("acts", narrowed, (cursor) => ask((s) => s.acts(narrowed, cursor))),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (cursor) => changed(narrowed, cursor)),
  usage: (of: Span, grouping: Split) => queryOptions({
    queryKey: ["managed", "panel", "usage", of, grouping],
    queryFn: () => read(api.GET("/v1/management/usage", { params: { query: { grouping, ...(typeof of === "string" ? { month: of } : { days: of }) } } })),
    /* Of other days nothing is shown as if it were of these. */ ...(typeof of === "string" && { placeholderData: keepPreviousData }),
  }),
  prices: queryOptions({ queryKey: ["managed", "panel", "prices"], queryFn: () => ask((s): Whole<Price> => s.prices()), refetchOnMount: "always", refetchOnWindowFocus: "always" }),
  counts: (days: Length) => queryOptions({ queryKey: ["managed", "panel", "counts", days], queryFn: () => counts(days) }),
};
