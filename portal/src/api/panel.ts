// What the control panel reads and asks for that Nora's API does not serve yet, typed as its pages use it (docs/design/web/control-panel.md). Like ./proposed.ts it is a
// proposal, answered from the sample alone: with Nora herself asked, each says that no route serves it. When a route merges, its read or operation here takes the
// generated types, and where they differ from this file they are right.
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import type { Language } from "../i18n";
import { Unavailable, Unserved } from "./client";
import { answered, demo, sampled } from "./demo";
import type { Person, Read, Whole } from "./proposed";


/* ───── settings: management/settings and doctrine-layers of feat/settings-operations, for manage settings ───── */

/** One value of one type. */
export type Value = string | number | boolean;
/** What a setting is called, what it does in a sentence, what its choices are called and in what it is counted, in the words of its declaration. A choice without a word is shown as it is. */
export type Declared = { name: string; about: string; choices: Record<string, string>; unit: string | null };
/** One declared choice of how she behaves. The form on the page is drawn from this alone, so one that is new needs nothing here. */
export type Setting = {
  /** Its name in the declaration, such as `llm.reasoning_effort`. */
  id: string;
  /** Under which question it stands: how she thinks, what she may do, when she speaks unasked, what she keeps. */
  area: "thinks" | "does" | "speaks" | "keeps";
  /** In each language the portal has. */
  words: Record<Language, Declared>;
  kind: "text" | "number" | "flag";
  /** Every value it takes, in the order they are offered in, or null where any that fits will do. */
  choices: string[] | null;
  /** The least and the most a number may be, both allowed, and null where there is no bound. */
  least: number | null; most: number | null;
  /** Whether a number has to be a whole one. */
  whole: boolean;
  /** What is set, or the default where nothing is. Null: it has none and must be set. */
  value: Value | null;
  /** Whether nothing is set, so that the default holds. */
  standard: boolean;
  /** The default. Null: there is none, and it can't be set back. */
  default: Value | null;
  /** When a change of it counts. */
  applies: "at_once" | "next_start";
  /** What runs now, where that is another until the next start. */
  runs: Value | null;
  /** Whether it is known what runs: not until a Nora that records it has started, and never of one that other processes read too. */
  runs_known: boolean;
  /** The processes beside her own whose work goes by it, each from its own start. */
  readers: ("position_collector" | "public_door")[];
  /** What is stored and does not hold, because this release does not allow it. `value` holds instead, and a change names this one as `seen`. */
  ignored: Value | null;
  /** What there is more of the further up its value is: a higher number, on, or a choice further down the list. Of a text without choices any other value may. The page says so before. */
  more: "costs" | "reaches" | "keeps" | null;
  /** Whether the host's file holds it, so that it is here to read and is changed there. */
  at_host: boolean;
  /** When what is set was set, and by whom. Null while the default or the host's file holds, and nobody is named where it was done at the host. */
  changed_at: string | null; changed_by: Person | null;
};
/** Which version of one layer of her doctrine runs, and nothing of what it says. */
export type DoctrineLayer = { id: "character" | "law" | "practice"; version: string; /** When she loaded her doctrine last. */ since: string };

/** Sets one. `seen` is what the page showed as stored, null where nothing was. Another there now refuses it. Its answer may be `pending`: she has noted it and may still refuse it. */
export type SetSetting = { kind: "set_setting"; subject: string; value: Value; seen: Value | null };
/** Sets one back to its default. */
export type UnsetSetting = { kind: "unset_setting"; subject: string; seen: Value };
/** What comes back of either. `reason`: `no_such_setting`; `stale_revision`, changed since, with what is set now in `current`; `not_allowed`, a value it does not take;
    `clash`, with it the settings break a rule, told in `rule` by language where anybody has words for it; `no_credential`, a start with it would lack one; `in_file`, the host's file still gives `names` another value; `at_host`, that file holds them all;
    `not_carried_out`, Nora did not take it in time and never will. `names` are the settings it is about. */
export type SettingChanged = { reason?: string | null; names?: string[]; rule?: Record<Language, string> | null; current?: Value | null };

/* ───── connections: management/connections and its operations of feat/connections at 60ec3ca846, for manage credentials ───── */

/** How one stands, as docs/design/system/connections.md names it. `partly` and `not_working` are told by *setups* alone, which is asked where a Nora has no read of the connections yet. The last two are the page's own, by `used` (panel/connected.ts): her settings use one that she has no key for, and nothing uses one yet that she has a key for. */
export type Standing = "not_set_up" | "waiting" | "connecting" | "connected" | "needs_you" | "paused" | "unknown" | "partly" | "not_working" | "no_key" | "unused";
/** What can be done with one now. */
export type Offer = "connect" | "replace" | "pause" | "resume" | "disconnect";
/** PROPOSED: what a service must still allow, which only a person at the service can: `invite`, she is in no server or group yet; `messages`, she may not read what is written; `members`, she may not see who is there. */
export type Lack = { what: "invite" | "messages" | "members"; /** Where that is done, at the service's own address. */ url: string | null };
/** One outside service that she uses or could use, of those the release knows. Of what she is known by there it is told that there is something, since when and by whom, and never a part of it. */
export type Connection = {
  /** The service: `telegram`, or `models.` and a provider by its name in the settings. */
  id: string;
  /** What she uses it for. PROPOSED: `posts`, for docs/design/social/threads.md. */
  kind: "chat" | "models" | "search" | "maps" | "positions" | "posts";
  /** What the service is called. Of a chat platform the page has its own word. */
  name: string;
  /** How it is made: something is pasted, a phone scans a code, somebody signs in at the provider, or it is done at the host. */
  way: "paste" | "scan" | "sign_in" | "host";
  /** What is pasted, by the names it is kept under, such as `token` or `key`. Empty for every other way. */
  asks: string[];
  /** The account by the name the service gives it: a handle, or a phone by its last four digits. Null where it has none or it is not known. */
  account: string | null;
  /** Whether it is known which account it was, also after it was disconnected, so that only that one is taken back here. */
  bound: boolean;
  state: Standing;
  /** Since when it stands so. */
  since: string | null;
  /** When somebody but Nora last wrote in a group there, never in private. Null for none, and for what is no chat. */
  last_written_at: string | null;
  /** That there is a credential, since when and by whom. Null while there is none; both are null where the host's file holds it. */
  credential: { since: string | null; by: Person | null } | null;
  /** Whether her settings have her use it now. One that is not used can be given a key first and then be chosen. A key of a model provider that nothing uses is only known not to have been turned away. */
  used: boolean;
  /** Whether the host's file holds the credential. It works, and is changed there. */
  at_host: boolean;
  /** What the one who asks may do with it now. Nothing for what this Nora can't do yet, so no control stands without an effect. The first account of a chat platform is offered only to whoever holds every management action. */
  offers: Offer[];
  /** The operation that is making it now, whoever asked for it. */
  trying: string | null;
  /** Another value for each change, which an operation names back. */
  revision: string;
  lacks?: Lack[];
};

/** Gives what the service asks for, for the first time or in place of what is there, which works on until the new one worked. `values` are the credentials by the names in `asks`, each one word: they are in no answer, no record and no log. */
export type GiveCredential = { kind: "give_credential"; subject: string; values: Record<string, string>; revision: string };
/** PROPOSED: has the platform's code shown for a phone to scan, as `relink` does for WhatsApp, which this takes the place of. `key` is the public half of a key pair that the browser made. */
export type LinkAccount = { kind: "link_account"; subject: string; key: string; revision: string };
/** PROPOSED: begins a sign-in at the provider. The answer has the address to go to, and the provider sends the browser back to `/panel/connections/{subject}`. */
export type SignInThere = { kind: "sign_in_there"; subject: string; revision: string };
/** Says that `account`, as the page showed it, is meant. Only then a first account counts. `trying` is the operation that brought it. */
export type AcceptAccount = { kind: "accept_account"; subject: string; trying: string; account: string };
/** Leaves what is under way. What was given for it is removed, and what worked before was never interrupted. */
export type LeaveConnecting = { kind: "leave_connecting"; subject: string; trying: string };
/** Stops one that keeps its account and its credential, or goes on with it. */
export type PauseConnection = { kind: "pause_connection" | "resume_connection"; subject: string; revision: string };
/** Ends one and removes what she is known by there. Which account it was stays known. */
export type Disconnect = { kind: "disconnect"; subject: string; revision: string };
export const REFUSALS = ["turned_away", "other_account", "no_answer", "waiting", "lapsed", "left", "failed", "stale_revision", "not_allowed", "at_host", "not_connected", "not_offered", "no_such_attempt"] as const;
/** How what was asked of a connection stands: the answer to each of these, and what `GET management/operations/{id}` tells of it. She does all of them a moment later, so each begins as `pending`. */
export type Connecting = {
  id: string; subject: string;
  /** `complete`: it is in use, or done. `rejected`: what was given is removed, and what worked before works on. */
  outcome: "complete" | "pending" | "rejected";
  /** While it goes on. `asked`: she has it. `trying`: the service is asked. `answered`: it said whose account it is, and somebody has to say that this one is meant. PROPOSED, for a scan and a sign-in: `away`, somebody is to sign in at `url`; `showing`, a code to scan is in `sealed`; `joining`, it was scanned. */
  state: "asked" | "trying" | "answered" | "away" | "showing" | "joining" | null;
  /** `turned_away`: the service does not take it. `other_account`: it belongs to another account than before. `waiting`: another one is being tried. `lapsed`: nobody went on for ten minutes. `not_allowed`: a first account takes every management action. */
  reason: (typeof REFUSALS)[number] | null;
  /** Whose it is, once the service said so. Of a service that names nobody it stays null, and nothing is asked. */
  account: string | null;
  /** The code for the browser that asked alone, as `RelinkItem` has it. */
  sealed?: string | null;
  /** Where to sign in, at the provider's own address. */
  url?: string | null;
};

/* ───── groups, servers and rooms: what *management* `resources` tells besides and its operations, of feat/registry-operations at f6dc57f082, for manage rooms ───── */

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
  /** Somebody took it away. It is `retired` too, and can be brought back. */
  removed?: boolean | null;
  /** The tool servers there are to choose from. Of the instance alone. */
  tool_servers?: { id: string; name: string }[] | null;
};
/** Adds a group of people. The first one is the primary, and whoever makes it may talk with her there and in private. */
export type AddUnit = { kind: "add_unit"; name: string };
/** Adds a room or a server by the id its platform gives it. It waits for a sign from inside; a channel of a server that is here does not. One that was taken away from this unit comes back by it. */
export type AddRoom = { kind: "add_room" | "add_space"; platform: string; native_id: string; unit: string; name?: string; confirmed?: boolean };
/** Changes how one is set: only what is named. Null sets a name or a purpose back to none, and a room's setting back to its server's. `home_room` makes it the one she acts from for its unit, which the one before stops being. */
export type ResourceSettings = { name?: string | null; purpose?: string | null; ambient?: boolean | null; location_disclosure?: boolean | null; tools?: string[] | null; home_room?: boolean; proactive?: boolean; voice?: boolean; takes_new_channels?: boolean };
export type ChangeResource = { kind: "change_resource"; subject: string; revision: string; set: ResourceSettings };
/** Puts a room, or a server with its rooms, into another unit. What was said stays with the unit that had it. */
export type MoveResource = { kind: "move_resource"; subject: string; unit: string; revision: string; confirmed?: boolean };
/** Takes one away: nothing more is recorded or answered there, its history stays, and it is never found again by itself. */
export type RemoveResource = { kind: "remove_resource"; subject: string; revision: string; confirmed?: boolean };
/** Brings back one that was taken away, closed, in the unit that had it and waiting as if it were new. */
export type RestoreResource = { kind: "restore_resource"; subject: string; revision: string; confirmed?: boolean };
/** What a change does besides. It is told before the change is made, as `unconfirmed`, and the very same is then asked again by the same id with `confirmed`. */
export type Effects = {
  /** Those who are new to the unit and come in with it. Null: nobody can tell how many, which is never nobody. */
  new_people: number | null;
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

/* ───── set-up: GET management/set-up-steps, for whoever may do any of them ───── */

export const STEPS = ["passkey", "model", "group", "account", "own_account", "room", "answer"] as const;
/** One step from nothing to her first answer. It is done when what it is for is there, whoever did it and wherever. */
export type Step = { id: (typeof STEPS)[number]; state: "done" | "open" | "aside" };
/** Puts one aside, so that it asks for nobody any more, or takes it up again. */
export type PutAside = { kind: "put_aside_step" | "take_up_step"; subject: Step["id"] };

/** Somebody without a chat account says that they are about to write to Nora in private (docs/design/identity/linking.md, The first account). For some minutes she answers `!!!link` with a code. */
export type AwaitAccount = { kind: "await_account" };
/** Until when she answers strangers, and where she can be written to: her account on each platform, and a link that opens it where there is one. */
export type Awaited = { until: string; reach: { platform: string; account: string; url: string | null }[] };
/** Brings the code. Without `confirmed` it changes nothing and is `rejected` as `account_unconfirmed` with whose account it came from; with it the account is theirs. */
export type ClaimAccount = { kind: "claim_account"; code: string; confirmed: boolean };
/** `reason`: `no_such_code`, wrong, old or used; `not_waiting`, the time is over or too many were wrong; `account_taken`, it is somebody's, and joining it is a link; `account_restricted`; `account_unconfirmed`. */
export type Claimed = { reason?: string | null; account?: { platform: string; name: string | null; digits: string | null } };

/** The set-up link is `/set-up#<secret>`. The secret goes in the body of these steps alone. Each answers 401 alike for one that is wrong, used, old or not wanted any more, and 503 where that can't be read.
    POST sign-in/set-up: whether it still opens something. Asking uses nothing up. */
export type SetUpAsked = { secret: string };
/** What the instance is called. */
export type SetUpOpen = { name: string };
/** POST sign-in/set-up-passkey: what the device needs to make a passkey for somebody called so. `options` is WebAuthn's creation options in its JSON form, as `new-proof` gives them. */
export type SetUpPasskeyAsked = { secret: string; name: string };
export type SetUpPasskey = { ceremony: string; options: Record<string, unknown> };
/** POST sign-in/set-up-session: the passkey that was made. In one step it registers them, gives every management action, uses the link up and opens their session. 409 where somebody else was first. */
export type SetUpSessionAsked = { secret: string; ceremony: string; credential: unknown };

/* ───── what she did and what it took ───── */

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
/** PROPOSED: GET management/passes/{id}, all that the record tells of one: the same, and each thing it did in its order. Never a word, an argument or a result. */
export type PassWhole = PassItem & {
  /** Each call of a model: for which job, which one answered, how long, how it ended and what it took. */
  calls: { at: string; job: string; model: string; served_model: string | null; seconds: number; outcome: "ok" | "failed" | "timeout"; input_tokens: number | null; cached_tokens: number | null; output_tokens: number | null }[];
  /** Each use of a tool, by its name and when. */
  uses: { at: string; tool: string }[];
  /** Each thing it sent: when, by which platform, and whether it arrived. */
  sendings: { at: string; platform: string | null; verdict: "arrived" | "not_arrived" | "uncertain" }[];
  /** What its calls cost, as `usage` tells it. */
  costs: Cost[]; calls_without_price: number;
};
/** The same as the list of what she did has it. */
export type Pass = { id: string; what: "pass"; at: string; kind: PassItem["kind"]; group: Group; outcome: Outcome; of: PassItem };
export const toPass = (of: PassItem): Pass => ({ id: of.id, what: "pass", at: of.began_at, kind: of.kind, group: { id: of.unit, name: of.unit_name }, outcome: of.outcome, of });
/** One act that stands by itself. */
export type Act = { id: string; what: "act"; at: string; kind: "act"; group: Group; outcome: Outcome; act: "document_made" | "document_revised" | "picture_made" | "followed" | "liked" };
export type Deed = Pass | Act;
/** GET management/configuration-changes, of feat/settings-operations for settings alone. PROPOSED: the rest of it, and an address for one, /{id}. One change of a setting, a connection, a price or a resource, or of who looks after her. `by` is null where a process made it. The list and the one are the same. */
export type Changed = {
  id: string; what: "change"; at: string; kind: "change"; group: Group | null; outcome: Outcome; by: Person | null; process: "release" | "roster" | "service" | null;
  change: "setting" | "feature" | "credential_given" | "credential_replaced" | "connected" | "paused" | "resumed" | "disconnected" | "room_added" | "room_changed" | "room_moved" | "room_removed" | "group_added" | "group_changed" | "price" | "manager_given" | "manager_taken" | "version";
  /** What was changed, by its id and by its name then, and from what to what where that is no secret. Null is not set, or not told. */
  subject: string; name: string | null; before: Value | null; after: Value | null;
  /** Which part of it, such as `tools` of a room. */
  field: string | null;
  /** Why it failed, by the operation's own word. */
  reason: string | null;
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
/** PROPOSED: GET management/prices, what a million tokens of each model cost that was used or priced. Decimal numbers as text. */
export type Price = {
  /** The model by the name that `usage` tells it under. */
  id: string;
  /** What holds now, or null where it has no price. */
  price: Rates | null;
  /** Whether that is the maker's list price or was set here. */
  source: "listed" | "set" | null;
  /** The maker's list price of this release, which holds again once what was set is taken back. */
  listed: Rates | null;
  /** Who set it and since when it counts. Null where nothing is set. */
  changed: { at: string; by: Person | null; valid_from: string | null } | null;
  /** Another value for each change, which every operation names back. */
  revision: string;
};
export type Rates = { currency: string; input: string; cached: string; output: string };
/** Sets one's own price of a model, zero for a flat plan. `valid_from` null is for every call that was recorded, and else from then on. */
export type SetPrice = { kind: "set_price"; subject: string; price: Rates; valid_from: string | null; revision: string };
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

/** Every operation of the panel that the contract does not name yet, each asked for on `POST management/operations` with fresh proof. */
export type Asked = SetSetting | UnsetSetting | GiveCredential | LinkAccount | SignInThere | AcceptAccount | LeaveConnecting | PauseConnection | Disconnect
  | AddUnit | AddRoom | ChangeResource | MoveResource | RemoveResource | RestoreResource | PutAside | AwaitAccount | ClaimAccount | SetPrice | UnsetPrice;

type Sample = typeof import("./sample/panel");
/** Those of its reads that no route of the first release will serve. */
const LATER = ["connections", "settings", "layers", "steps", "acts", "changed"];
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
  settings: queryOptions({ queryKey: ["managed", "panel", "settings"], queryFn: () => ask("settings", (s): Whole<Setting> => s.settings()), refetchOnMount: "always", refetchOnWindowFocus: "always" }),
  layers: queryOptions({ queryKey: ["managed", "panel", "layers"], queryFn: () => ask("layers", (s): Whole<DoctrineLayer> => s.layers()) }),
  steps: queryOptions({ queryKey: ["managed", "panel", "steps"], queryFn: () => ask("steps", (s): Whole<Step> => s.steps()) }),
  passes: (narrowed: Narrowed) => listed("passes", narrowed, (s, cursor) => { const page = s.passes(narrowed, cursor); return { ...page, items: page.items.map(toPass) }; }),
  acts: (narrowed: Narrowed) => listed("acts", narrowed, (s, cursor) => s.acts(narrowed, cursor)),
  changed: (narrowed: Narrowed) => listed("changed", narrowed, (s, cursor) => s.changed(narrowed, cursor)),
  usage: (of: Span, grouping: Split) => queryOptions({ queryKey: ["managed", "panel", "usage", of, grouping], queryFn: () => ask("usage", (s): Whole<UsageItem> => s.usage(of, grouping)), /* Of other days nothing is shown as if it were of these. */ ...(typeof of === "string" && { placeholderData: keepPreviousData }) }),
  counts: (days: Length) => queryOptions({ queryKey: ["managed", "panel", "counts", days], queryFn: () => ask("counts", (s): PassCounts => s.counts(days)) }),
};
