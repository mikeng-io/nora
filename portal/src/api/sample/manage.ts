// The sample's unit as somebody who looks after it reads and changes it.
import type { Schemas } from "../client";
import type { Action, Change, Holder, Place, RoomSettings, Statement } from "../managed";
import { demo } from "../demo";
import { ago, nothing, ok, page, people, rooms } from "./common";
import { registered } from "./registry";
import { announce, sampleState } from "./state";

const { you, theo, mei, ravi } = people;
type Person = Schemas["PersonRef"];
const someone = (name: string): Person => ({ id: `person-${name.toLowerCase()}`, name });
const [ada, bo, jonas, lin, tobias] = ["Ada", "Bo", "Jonas", "Lin", "Tobias"].map(someone) as [Person, Person, Person, Person, Person];

const INSTANCE = "instance", BOOKS = "place-books", UNIT = "place-friends", CRAG = "place-crag", KYOTO = "room-kyoto";
/** Over groups, servers and rooms; the contract does not name it yet. */
const ROOMS = "manage_rooms" as Place["actions"][number];
const place = (p: Partial<Place> & Pick<Place, "id" | "kind" | "name">): Place =>
  ({ parent: UNIT, actions: ["delegate", "manage_grants", "manage_members", ROOMS], origin: "declared", retired: false, platform: null, primary: null, listing: null, settings: null, ...p });
const does = (tools: string[], more: Partial<RoomSettings> = {}): RoomSettings => ({ ambient: true, tools, purpose: null, location_disclosure: false, home_room: false, proactive: false, voice: false, ...more });
const channel = (name: string, more: Partial<Place> = {}): Place =>
  place({ id: `room-crag-${name}`, kind: "room", name: `#${name}`, parent: CRAG, platform: "discord", origin: "discovered", settings: does(["Weather", "Places"], { ambient: name === "general", voice: name === "general" }), ...more });
const places: Place[] = [
  place({ id: INSTANCE, kind: "instance", name: "Nora", parent: null, actions: ["delegate", "manage_grants", "manage_members", "manage_settings", "manage_credentials", ROOMS], tool_servers: ["Documents", "Music", "Places", "Transport", "Weather"].map((name) => ({ id: name, name })) }),
  place({ id: UNIT, kind: "unit", name: "Friends", parent: INSTANCE, primary: true }),
  place({ id: rooms.hikers.id, kind: "room", name: rooms.hikers.name, platform: "signal", settings: does(["Weather", "Places", "Transport", "Music"], { purpose: "Walks, weather and who brings what.", location_disclosure: true, home_room: true, proactive: true }) }),
  place({ id: rooms.flat.id, kind: "room", name: rooms.flat.name, platform: "whatsapp", settings: does(["Places", "Transport"], { location_disclosure: true }) }),
  place({ id: CRAG, kind: "space", name: "Crag club", platform: "discord", listing: "complete" }),
  channel("general"), channel("topos"), channel("lifts"), channel("summer-trip", { retired: true }),
  place({ id: KYOTO, kind: "room", name: "Kyoto in March", platform: "telegram", settings: does(["Places"], { ambient: false }) }),
  // One that somebody added by its id and that nobody said anything in yet, and one that was taken away.
  place({ id: "room-sunday", kind: "room", name: "Sunday table", platform: "telegram", actions: [ROOMS], waiting: { since: ago(20), by: theo, member_list: false } }),
  place({ id: "room-old-flat", kind: "room", name: "Old flat", platform: "whatsapp", actions: [ROOMS], retired: true, removed: true }),
  place({ id: BOOKS, kind: "unit", name: "Book circle", parent: INSTANCE, primary: false }),
  place({ id: "room-books", kind: "room", name: "Next chapter", parent: BOOKS, platform: "telegram", settings: does(["Documents"], { home_room: true, proactive: true }) }),
];

const TALK: Action[] = ["view", "speak"], AUTHORED: Statement["sources"][number] = { kind: "authored", resource: null };
const state = (subject: Person | "anyone", actions: Action[], at: string, days: number, { effect = "allow", sources = [AUTHORED], in_force = true }: Partial<Statement> = {}): Statement[] =>
  actions.map((action) => ({ subject, resource: at, action, effect, sources, since: ago(24 * days), in_force, revision: "" }));
const list = (resource: string): Partial<Statement> => ({ sources: [{ kind: "member_list", resource }] }), deny: Partial<Statement> = { effect: "deny" };

let statements: Statement[] = [
  ...state(you, ["manage_members", "manage_grants", "manage_settings", "manage_credentials", ROOMS as Action, "delegate"], INSTANCE, 96), ...state(theo, ["manage_settings"], INSTANCE, 20),
  ...state(you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, 96),
  ...state(theo, [...TALK, "direct", "manage_members"], UNIT, 90),
  ...state(mei, TALK, rooms.hikers.id, 61, list(rooms.hikers.id)), ...state(mei, ["direct"], UNIT, 61), ...state(mei, TALK, CRAG, 40), ...state(mei, TALK, KYOTO, 11),
  ...state(ravi, TALK, rooms.hikers.id, 58, list(rooms.hikers.id)), ...state(ravi, ["direct"], UNIT, 58), ...state(ravi, TALK, "room-crag-lifts", 9),
  ...state(ada, ["view"], CRAG, 21), ...state(ada, TALK, "room-crag-topos", 20),
  ...state(jonas, TALK, "room-crag-lifts", 9),
  ...state(lin, TALK, rooms.flat.id, 44, list(rooms.flat.id)),
  ...state(tobias, TALK, CRAG, 33), ...state(tobias, TALK, "room-crag-general", 6, deny),
  ...state(bo, TALK, rooms.flat.id, 30, list(rooms.flat.id)), ...state(bo, [...TALK, "direct"], UNIT, 2, deny),
  ...state("anyone", ["speak"], "room-crag-general", 33),
  ...state(you, [...TALK, "manage_members", "manage_grants", "delegate"], BOOKS, 40), ...state(mei, TALK, BOOKS, 38), ...state(lin, TALK, "room-books", 12),
];

/** What was given and taken back so far, oldest first. Of what was there from the beginning nobody wrote down who did it. */
let acts = 0;
const did = (kind: Change["kind"], subject: Person | "anyone", actions: Action[], resource: string, days: number, more: Partial<Change> = {}): Change[] =>
  actions.map((action) => ({ kind, subject, resource, action, effect: "allow", source: AUTHORED, changed_at: ago(24 * days), changed_by: null, act: null, ...more }));
let changed: Change[] = [
  ...did("given", you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, 96), ...did("given", theo, [...TALK, "direct", "manage_members"], UNIT, 90),
  ...did("given", lin, TALK, rooms.flat.id, 44, { source: { kind: "member_list", resource: rooms.flat.id } }),
  ...did("given", mei, TALK, rooms.hikers.id, 61, { source: { kind: "member_list", resource: rooms.hikers.id } }), ...did("given", mei, ["direct"], UNIT, 61),
  ...did("given", mei, TALK, CRAG, 40), ...did("given", mei, ["manage_members"], UNIT, 38), ...did("taken_back", mei, ["manage_members"], UNIT, 24),
  ...did("given", mei, TALK, KYOTO, 11), ...did("given", mei, TALK, rooms.flat.id, 8), ...did("taken_back", mei, TALK, rooms.flat.id, 5),
  ...did("given", bo, TALK, rooms.flat.id, 30, { source: { kind: "member_list", resource: rooms.flat.id } }), ...did("given", bo, [...TALK, "direct"], UNIT, 2, { effect: "deny" }),
  ...did("given", tobias, TALK, CRAG, 33), ...did("given", tobias, TALK, "room-crag-general", 6, { effect: "deny" }),
  ...did("given", jonas, TALK, "room-crag-lifts", 9), ...did("given", ravi, TALK, "room-crag-lifts", 9), ...did("given", ada, ["view"], CRAG, 21), ...did("given", ada, TALK, "room-crag-topos", 20),
  ...did("given", "anyone", ["speak"], "room-crag-general", 33),
];

const on = (platform: string, label: string | null = null, phone_ends: string | null = null) => ({ platform, label, phone_ends });
/** Who is on the member list of each room as it was last read. A Telegram group shows none. */
const LISTS: Record<string, string[]> = {
  [rooms.hikers.id]: [you, theo, mei, ravi].map((p) => p.id), [rooms.flat.id]: [you, theo, lin, bo].map((p) => p.id),
  [CRAG]: [you, theo, mei, ada, jonas, tobias].map((p) => p.id).concat("person-new"),
};
const onLists = (person: string): Schemas["MemberListItem"][] => [...Object.entries(LISTS).map(([resource, all]) => ({ resource, state: all.includes(person) ? "there" as const : "not_there" as const })), { resource: KYOTO, state: "unknown" }];

/** Everybody Nora knows in the unit. The last has no name yet and is suspended. */
const known: Schemas["PersonItem"][] = ([
  [you, on("discord", "ines on the wall"), on("signal", "Ines")], [theo, on("discord", "theo_k"), on("signal", "Theo K."), on("whatsapp", null, "4127")],
  [mei, on("discord", "mei climbs"), on("signal", "Mei"), on("telegram")], [ravi, on("discord", "ravi"), on("signal", null, "0386")],
  [ada, on("discord", "ada.l")], [jonas, on("discord", "jonas")], [lin, on("whatsapp", null, "7750")], [tobias, on("discord", "Tobi")], [bo, on("whatsapp", "Bo")],
  [{ id: "person-new", name: null }, on("discord")],
] as [Person, ...Schemas["PersonAccountItem"][]][]).map(([person, ...accounts]) => ({ ...person, suspended: person.name === null, ready: [you, theo, mei].some((p) => p.id === person.id), accounts, member_lists: onLists(person.id) }));

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
/** How long one proof is good for, and how long a statement is written before it is in force, in ms. */
const GOOD = 5 * 60_000, SETTLES = 1_400;
let provenAt = -Infinity;

/** Whether anything on a place or around it allows this, for them or for anyone, and nothing there denies it. */
function allowed(among: Statement[], who: string, action: Action, at: string): boolean {
  const around = (id: string): string[] => { const up = places.find((p) => p.id === id)?.parent; return up ? [id, ...around(up)] : [id]; };
  const all = among.filter((s) => s.action === action && around(at).includes(s.resource) && ["anyone", who].includes(idOf(s.subject)));
  return all.length > 0 && all.every((s) => s.effect === "allow");
}

/** What stands and who is there, whoever asks. */
export const standing = {
  /** Everything there is, for whatever changes it (./registry.ts). */
  all: places,
  /** Every statement that stands on some places. */
  among: (...at: string[]) => statements.filter((s) => at.includes(s.resource)),
  /** Ends what anyone, or with `listed` what a member list, lets people do on some places. */
  ends: (at: string[], listed: boolean) => { const gone = statements.filter((s) => at.includes(s.resource) && s.effect === "allow" && (s.subject === "anyone" || (listed && s.sources.every((from) => from.kind === "member_list")))); statements = statements.filter((s) => !gone.includes(s)); return gone; },
  /** Leaves the instance alone, with what its first person holds there. */
  empty: () => { places.splice(0, places.length, ...places.filter((p) => p.id === INSTANCE)); statements = statements.filter((s) => s.resource === INSTANCE && idOf(s.subject) === you.id); changed = []; },
  people: (within: string) => (within === BOOKS ? known.filter((p) => [you, mei, lin].some((m) => m.id === p.id)) : known),
  /** Somebody who looks after one group alone finds nothing of what is around it. */
  places: () => (demo.oneGroup.get() ? places.filter((p) => p.id !== INSTANCE && p.id !== BOOKS && p.parent !== BOOKS).map((p) => (p.id === UNIT ? { ...p, parent: null, primary: null } : p)) : places),
  on: (resource: string) => statements.filter((s) => s.resource === resource),
};
/** Whether the one who asks may read what stands of an action on a place, and what changed of it, as docs/design/identity/access.md has it. */
function tells(place: Place | undefined, action: Action) {
  const holds = (...any: Place["actions"]) => !!place?.actions.some((a) => any.includes(a));
  if (action === "speak" || action === "view") return holds("manage_grants", "delegate");
  return action === "direct" ? holds("manage_grants") && !!(place?.primary || place?.kind === "instance") : holds("delegate");
}
function shown(at: string): Statement[] {
  const place = standing.places().find((p) => p.id === at), all = standing.on(at).filter(({ action }) => tells(place, action));
  return all.map((s) => ({ ...s, revision: revisionOf(all.filter((o) => idOf(o.subject) === idOf(s.subject))) }));
}
/** Names all that stands for one of them on a place, so that whatever changes there has another name. */
const revisionOf = (own: Statement[]) => own.length ? `r${[...own.map((s) => `${s.action} ${s.effect} ${s.sources.map((from) => from.kind).sort().join("+")}`).sort().join()].reduce((sum, c) => (sum * 31 + c.charCodeAt(0)) >>> 0, 7).toString(36)}` : "nothing";
const below = (id: string): string[] => [id, ...standing.places().filter((p) => p.parent === id).flatMap((p) => below(p.id))];

type Asked = { cursor: string | null; limit: number };
/** One page of a list, or null where the one to go on from is not in it any more. */
function some<T>(all: T[], id: (item: T) => string, { cursor, limit }: Asked, order: string) {
  const at = all.findIndex((item) => id(item) === cursor), from = at + 1, now = all.slice(from, from + limit);
  if (cursor !== null && at < 0) return null;
  return all.length ? ok({ ...page(now, order), next_cursor: from + limit < all.length ? id(now.at(-1)!) : null }) : nothing();
}
type Ref = Schemas["PersonRef"] | "anyone";
const idOf = (who: Ref) => (who === "anyone" ? who : who.id), sorts = (who: Ref) => (who === "anyone" ? "" : (who.name ?? "\uffff").toLowerCase());
/** Those with some letters in their name, anyone first, then by name, and whoever has none last. */
const byName = <T>(all: T[], who: (item: T) => Ref, named: string) => all.filter((item) => !named || (who(item) !== "anyone" && sorts(who(item)).includes(named.toLowerCase())))
  .sort((x, y) => { const [a, b] = [who(x), who(y)], [m, n] = [sorts(a), sorts(b)]; return m < n ? -1 : m > n ? 1 : idOf(a) < idOf(b) ? -1 : 1; });

/** How the sample's Nora is set up. WhatsApp was signed out, so that this is to be seen too. */
export function setupList() {
  if (!standing.places().some((p) => (p.primary || p.kind === "instance") && p.actions.length)) return nothing();
  const way = (id: Schemas["ConnectionItem"]["id"], state: Schemas["ConnectionItem"]["state"], since: number | null, last: number | null): Schemas["ConnectionItem"] => ({ id, state, since: since === null ? null : ago(since), last_message_at: last === null ? null : ago(last) });
  const on = ["documents", "cards", "web", "helpers", "files", "map", "routes", "music", "notices"] as const, off = ["computer", "faces", "playing", "social"] as const;
  const anew = sampleState.anew, item: Schemas["SetupItem"] = {
    id: "setup", version: "8.1.0", started_at: sampleState.started ? new Date(sampleState.started).toISOString() : ago(31),
    connections: anew ? [] : [way("signal", "connected", 24 * 6, 0.2), sampleState.linkedAgain ? way("whatsapp", "connected", 0, 5.4) : way("whatsapp", "needs_you", 5, 5.4), way("discord", "connected", 31, 1.5), way("instagram", "connected", 24 * 2.4, 9), way("telegram", "connected", 24 * 12, 24 * 2), way("life360", "connected", 24 * 3, null)],
    models: anew ? [] : [{ job: "talking", name: "talker-large" }, { job: "remembering", name: "thinker-small" }, { job: "looking", name: "looker-1" }, { job: "listening", name: "hearer-2" }, { job: "speaking", name: "speaker-hd" }],
    parts: [...on.map((id) => ({ id, on: true })), ...off.map((id) => ({ id, on: false }))], plugins: anew ? [] : ["hiking-weather"],
    features: [anew ? { id: "gallery", on: false, changed_by: null, changed_at: null } : { id: "gallery", on: sampleState.gallery.on, changed_by: { id: people[sampleState.gallery.by].id, name: people[sampleState.gallery.by].name }, changed_at: sampleState.gallery.since ?? ago(24 * 2) }],
  };
  return ok(page([item], "id"));
}

export function resourceList() {
  // While the host's file holds the rooms nothing of what changes them is told, and nobody has the action for it.
  const all = !demo.manages.get() ? [] : demo.first.get() ? standing.places().filter((p) => !p.waiting && !p.removed).map(({ tool_servers: _, ...p }) => ({ ...p, actions: p.actions.filter((a) => a !== ROOMS) })) : registered(standing.places());
  return all.length ? ok(page(all, "id")) : nothing();
}
/** What stands on a place, which may be nothing; of one that is not theirs to read, nothing is found. */
export function statementList(resource: string) {
  return standing.places().some((p) => p.id === resource && p.actions.some((a) => a !== "manage_members")) ? ok(page(shown(resource).map(({ resource: _, ...s }) => s), "subject,action,effect")) : nothing();
}
/** Those who hold something within a place, some at a time. */
export function holderList(within: string, { named = "", action = [], ...asked }: Asked & { named?: string; action?: string[] }) {
  const all = new Map<string, Holder>();
  for (const { subject, ...rest } of below(within).flatMap(shown)) {
    if (action.length && !action.includes(rest.action)) continue;
    if (!all.has(idOf(subject))) all.set(idOf(subject), { subject, statements: [] });
    all.get(idOf(subject))!.statements.push(rest);
  }
  return some(byName([...all.values()], (h) => h.subject, named), (h) => idOf(h.subject), asked, "anyone,name,id");
}
/** Everybody Nora knows within a place, some at a time. Whether somebody has a proof is told to whoever may choose who looks after it, and to each of themselves. */
export function peopleList(within: string, { named = "", ...asked }: Asked & { named?: string }) {
  if (!standing.places().some((p) => p.id === within)) return nothing();
  const proofs = standing.places().some((p) => below(within).includes(p.id) && p.actions.includes("delegate"));
  return some(byName(standing.people(within).map((p) => ({ ...p, ready: proofs || p.id === you.id ? p.ready : null })), (p) => p, named), (p) => p.id, asked, "name,id");
}
/** What was given to somebody and taken back within a place, newest first. */
export function changeList(within: string, { person, ...asked }: Asked & { person: string }) {
  const reach = standing.places().filter((p) => below(within).includes(p.id));
  const all = changed.map((c, i) => ({ c, i })).filter(({ c }) => idOf(c.subject) === person && reach.some((p) => p.id === c.resource && tells(p, c.action))).reverse();
  const found = some(all, ({ i }) => String(i), asked, "changed_at desc");
  return found?.payload ? { ...found, payload: { ...found.payload, items: (found.payload.items as typeof all).map(({ c }) => c) } } : found;
}

const KEEPS: Action[] = ["manage_members", "manage_grants", "manage_settings", "manage_credentials", ROOMS as Action, "delegate"];
type StatementOp = Schemas["management_operations.grant"] | Schemas["management_operations.retract"];
type Said = Pick<Schemas["ManagementOperationItem"], "outcome"> & Partial<Pick<Schemas["ManagementOperationItem"], "reason" | "still" | "revision" | "proofs">>;
/** What became of each change, by its id: the same id again is the same change. */
const ended = new Map<string, Said>();

/** Writes a statement or takes back what somebody wrote of it, or says why not, in the order in which Nora looks. */
function carryOut(op: StatementOp): Said {
  const at = places.find((p) => p.id === op.resource), keeps = op.actions.some((a) => KEEPS.includes(a)), who = op.subject === "anyone" ? op.subject : known.find((k) => k.id === op.subject);
  const now = () => revisionOf(shown(op.resource).filter((s) => idOf(s.subject) === op.subject)), stands = now(), refused = (reason: Said["reason"], outcome: Said["outcome"] = "rejected"): Said => ({ outcome, reason });
  if (!at || at.retired || !at.actions.includes(keeps ? "delegate" : "manage_grants")) return refused("not_allowed", "denied");
  if (!who) return refused("no_such_subject");
  if (stands !== op.revision) return { ...refused("stale_revision"), revision: stands };
  const gives = (op.kind === "grant") === (op.effect === "allow"), own = op.subject === you.id;
  if (keeps && gives && own) return refused("own_management", "denied");
  if (keeps && gives && !(who as Schemas["PersonItem"]).ready) return refused("subject_without_second_factor");
  // Before somebody looks after anything for the first time, they are asked what is theirs. Nora does not write such a request down.
  if (keeps && op.kind === "grant" && gives && !statements.some((s) => idOf(s.subject) === op.subject && s.effect === "allow" && KEEPS.includes(s.action))) {
    if (!op.their_proofs?.length) return { ...refused("subject_proofs_unconfirmed"), proofs: [{ id: "passkey:theirs", kind: "passkey", added_at: ago(24 * 40) }, { id: "passkey:lent", kind: "passkey", added_at: ago(24 * 3) }] };
  }
  const is = (s: Statement) => idOf(s.subject) === op.subject && s.resource === op.resource && s.effect === op.effect && op.actions.includes(s.action);
  // Only what somebody gave can be taken back; a member list keeps its own hold.
  const without = statements.flatMap((s) => {
    const sources = is(s) ? s.sources.filter((from) => from.kind !== "authored") : s.sources;
    return sources.length ? [{ ...s, sources }] : [];
  });
  const held = statements.filter(is).map((s) => s.action), fresh = op.kind === "grant" ? state(who, op.actions.filter((a) => !held.includes(a)), op.resource, 0, { effect: op.effect, in_force: false }) : [];
  const after = op.kind === "retract" ? without : [...without.filter((s) => !is(s)), ...statements.filter(is).map((s) => ({ ...s, sources: [...s.sources.filter((from) => from.kind !== "authored"), AUTHORED] })), ...fresh];
  if (keeps && !gives) {
    if (!known.some((k) => allowed(after, k.id, "delegate", UNIT))) return refused("last_administrator");
    if (own && op.kind === "retract" && !op.confirmed && !KEEPS.some((a) => allowed(after, you.id, a, op.resource))) return refused("own_last_management_action");
  }
  statements = after;
  changed = [...changed, ...did(op.kind === "retract" ? "taken_back" : "given", who, op.actions, op.resource, 0, { effect: op.effect, changed_by: you, act: `act-${++acts}` })];
  if (fresh.length) void pause(SETTLES).then(() => {
    statements = statements.map((s) => (fresh.includes(s) ? { ...s, in_force: true } : s));
    announce("manage");
  });
  return { outcome: "complete", still: op.kind === "retract" && op.effect === "allow" ? op.actions.filter((a) => allowed(statements, op.subject, a, op.resource)) : null, revision: keeps && own ? null : now() };
}

export const access = {
  /** One change of what somebody may do. Without proof from a moment ago nothing is looked at. Read back, a change does not say what still stands. */
  async change(op: StatementOp): Promise<Said | "unproven"> {
    await pause(260);
    if (Date.now() - provenAt > GOOD) return "unproven";
    const before = ended.get(op.id);
    if (before) return { ...before, still: null, revision: null };
    const said = carryOut(op);
    ended.set(op.id, said);
    if (said.outcome === "complete") announce("manage");
    return said;
  },
  /** Who is there was proved again. */
  async prove() {
    await pause(700);
    provenAt = Date.now();
  },
};
